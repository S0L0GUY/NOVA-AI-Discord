"""NOVA in voice chats: she listens, takes turns with everyone, and talks back.

VoiceChats keeps track of the calls she's in. A VoiceCall connects one Discord
voice channel to one Gemini Live conversation:

    Discord -> VoiceListener -> TurnTaker -> Gemini Live -> Speech -> Discord

Gemini Live answers almost everything it hears, even when it's told not to. So
NOVA decides whether to speak by calling the respond tool. Without it, nobody
hears what she says.

Voice uses the same Gemini Live API as text chats, but keeps one session open for
the whole call.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, Optional

import discord
from discord.ext import voice_recv
from google import genai
from google.genai import errors, types

from classes.agent_helpers import clock
from classes.gemini_backend import DEFAULT_MODEL, api_key, call_tool, declare_tool
from classes.sleep import SleepState
from classes.voice_attention import has_words, says_name
from classes.voice_audio import HEARD_RATE, SoundInbox, Speech, VoiceListener
from classes.voice_turns import End, Sound, Speaker, Start, Step, TurnTaker
from constants import COMMAND_PREFIX

if TYPE_CHECKING:
    from classes.ai_agent import NovaAgent
    from classes.config import Config

log = logging.getLogger(__name__)

STEP_SECONDS = 0.04  # How often sound is passed on.
CONNECT_TIMEOUT_SECONDS = 15
# Gemini closes a silent conversation after 2 minutes, so NOVA hangs up first
# and picks it up again when someone talks. It also means silence costs nothing.
IDLE_SECONDS = 60
# When Gemini says it's about to hang up, wait this long for an answer that may still come.
RENEW_SECONDS = 3
# How long she has to start saying bye after deciding to leave.
BYE_SECONDS = 2
# Give up on a call if Discord's voice connection stays down for this long.
LOST_SECONDS = 60
RETRY_DELAYS_SECONDS = (1, 3, 8, 20)
_MAX_SOUND_BYTES = HEARD_RATE * 2  # The most sound to send in one message (1 second).
_MIME_TYPE = f"audio/pcm;rate={HEARD_RATE}"

NOTICE = (
    "🎙️ NOVA joined **{channel}**. Heads up: she's a bot, and while she's here everything said in this voice "
    "chat is sent to Google's Gemini AI so she can answer. Mute yourself if you don't want that, or type "
    "`{prefix}leave` to make her go."
)

# Gemini thinks she said everything it came up with, so it's told when that's not so.
_UNHEARD = "[You didn't call respond last time, so nobody heard what you said. That's fine if it wasn't for you.]"

_BREAK_ICE = (
    "[Nobody has said anything for a few minutes. In the call: {names}. Break the ice: bring up something new, "
    "not what you were all just talking about. Pick something specific they'd want to answer, like a hot take, a "
    "would-you-rather, a random thought, or something from your memories you haven't brought up yet. One or two "
    "short sentences. Don't mention that it's quiet. They can hear you, so just say it.]"
)

_TOO_QUIET = "[Nobody has said anything for ages, so you're leaving the call. Say a quick casual bye, a few words.]"

# When someone said her name and she didn't react at all.
_NUDGE = (
    "[Someone just said your name, and you haven't answered. If they were talking to you, call respond and answer them "
    "now. If they were only talking about you, stay quiet: don't call anything and say nothing.]"
)
# Someone who talks this soon after her is probably still talking with her.
CHATTING_SECONDS = 30
# When someone is surely talking to her, she only waits this much of pause_seconds before answering.
QUICK_PAUSE = 0.6
# How many words of an answer are enough to tell that it isn't her thoughts.
ENOUGH_WORDS = 4
# When she forgets to call respond, these are her thoughts, not an answer.
_THOUGHTS = re.compile(
    r"\(quiet|\b(?:stay|keep|remain|be)\w* (?:quiet|silent)|\brespon(?:d|se)\b|\bthe user\b|\b(?:talking to|for) me\b", re.I
)
NUDGE_SECONDS = 0.4  # How long to wait for an answer that may still come, before that.

_BACK = "[You're back at your phone and can hear everyone again. Say you're back, a few words.]"

# Before she leaves because nobody talks: how long to wait for the words in a sound she
# just heard, and how long that may keep her if the sounds go on (like a noisy mic).
WORDS_SECONDS = 5
NOISY_SECONDS = 60

# How long she waits for a pause in the conversation before she makes one to say bye,
# and how long saying bye may take in all.
BYE_PATIENCE_SECONDS = 15
BYE_TIMEOUT_SECONDS = 45


class VoiceError(Exception):
    """Why NOVA can't join, in words for the person who asked."""


def _label(member: Any) -> str:
    """Return the name NOVA hears for someone: how they show up in the server.

    Args:
        member (Any): The member.

    Returns:
        str: Their display name on one line, without square brackets (those mark notes to her).
    """
    name = " ".join(member.display_name.replace("[", "(").replace("]", ")").split())
    return name[:40] or member.name


def _can_hear(member: Any) -> bool:
    """Check whether someone in a call can hear it.

    Args:
        member (Any): The member.

    Returns:
        bool: False if they're deafened.
    """
    state = getattr(member, "voice", None)
    return state is None or not (state.self_deaf or state.deaf)


@dataclass
class Goodbye:
    """Something she has to say before she goes."""

    note: str  # What to tell her.
    hurry_at: float  # From then on she stops listening, so there's a pause to say it in.
    started: bool = False
    heard: bool = False  # People can hear her say it.
    done: asyncio.Event = field(default_factory=asyncio.Event)


class VoiceCall:  # pylint: disable=too-many-instance-attributes  # Everything about one call.
    """One voice channel NOVA is in."""

    def __init__(
        self,
        agent: NovaAgent,
        client: voice_recv.VoiceRecvClient,
        text_channel: Any,
        on_end: Callable[[], None],
        gemini: Any = None,
    ):
        """Set up a call in a voice channel she's already connected to.

        Args:
            agent (NovaAgent): NOVA, for her personality, memories and settings.
            client (voice_recv.VoiceRecvClient): The connection to the voice channel.
            text_channel (Any): Where she was asked to join (follow-ups she plans go there).
            on_end (Callable[[], None]): Called when the call is over.
            gemini (Any): A Gemini client, or None to make one.
        """
        self.agent = agent
        self.client = client
        self.text_channel = text_channel
        self._on_end = on_end
        self._gemini: Any = gemini or genai.Client(
            api_key=api_key(), vertexai=False, http_options=types.HttpOptions(api_version="v1beta")
        )
        self.inbox = SoundInbox()
        self.turns = TurnTaker(agent.config.get().voice_pause_seconds)
        self._loop = asyncio.get_running_loop()
        self._task: Optional[asyncio.Task] = None
        self._ending = False
        self.sent_away = False  # Someone made her leave, or nobody talked, so she shouldn't come back by herself.

        # The conversation with Gemini, open only while people are talking.
        self._connection = AsyncExitStack()
        self._session: Any = None
        self._receiver: Optional[asyncio.Task] = None
        self._resume_handle: Optional[str] = None  # Continues the conversation after a break.
        self._renew = False  # Gemini is about to hang up, so reconnect at the next quiet moment.
        self._failures = 0
        self._use_backup = False  # Her voice model doesn't answer, so use the one she chats with.
        self._retry_at = 0.0
        self._last_active = self._opened_at = time.monotonic()
        self._connected_at = self._last_active  # When Discord was last known to be connected.

        # For breaking the ice when nobody talks.
        self._quiet_since = self._last_active
        self._ice_wait = random.uniform(1, 1.5)  # Times break_ice_minutes, so it doesn't feel scheduled.
        self._ice_at: Optional[float] = None  # When she last tried.
        self._ice_ignored = 0  # How often she tried since she last talked with someone.

        # For leaving when nobody talks.
        self._words_at = self._last_active  # When someone last said actual words. Noises don't count.
        self._going: Optional[asyncio.Task] = None  # Saying bye because of it.

        self._speech: Optional[Speech] = None  # What she's saying.
        self._answering = False  # Gemini is in the middle of an answer.
        self._interrupted = False  # Ignore the rest of an answer somebody talked over.
        self._speaking_up = True  # People can hear her. Always so for her "hi".
        self._listening = False  # Someone is talking, so it's not her turn.
        self._held: list[bytes] = []  # What she says without having called respond.
        self._heard: list[str] = []  # What people said this turn, in words. Never saved or logged.
        self._answered = False  # People have heard her since they last talked.
        self._owed = False  # Someone said her name, and she hasn't said anything since.
        self._turn_done_at = 0.0  # When Gemini was last done with its turn.
        self._joined_in_at: Optional[float] = None  # When she last joined in without being talked to.
        self._turn_at = 0.0  # When people started talking.
        self._turn_from: Optional[int] = None  # Who talked last, or None if she started by herself.
        self._spoke_at = float("-inf")  # When people last heard her.
        self._chatting_with: Optional[int] = None  # Who she said that to, or None for everyone.
        self._calling: set[asyncio.Task] = set()  # Tools that are running.
        self._noise_at: Optional[float] = None  # When she last reacted to a noise.
        self._bye: Optional[Goodbye] = None  # What she wants to say before going away or to sleep.
        self._awaiting = False  # It's her turn, and Gemini isn't done with it yet.
        self._was_away = False
        self._leave_at: Optional[float] = None  # When she may go, once she has stopped talking.
        self._said: list[str] = []
        self._tools: dict[str, Callable] = {}
        self._names: dict[int, str] = {}
        self._notes: list[str] = []  # Things to tell her when the next person talks.
        self._told_time = ""  # The last time she was given, like "Wednesday 3:05 PM".
        self._alone_since: Optional[float] = None
        self._moving: Optional[asyncio.Task] = None

    @property
    def channel(self) -> Any:
        """The voice channel she's in.

        Returns:
            Any: The channel (it changes if someone moves her).
        """
        return self.client.channel

    @property
    def ending(self) -> bool:
        """Whether she's leaving, or has left.

        Returns:
            bool: True once the call is over.
        """
        return self._ending

    def people(self) -> list[Any]:
        """Return the people in the call, without bots.

        Returns:
            list[Any]: The members.
        """
        return [member for member in self.channel.members if not member.bot]

    # ----- Starting and ending --------------------------------------------

    def start(self) -> None:
        """Start listening, and say hi."""
        self._listen()
        names = ", ".join(_label(member) for member in self.people())
        self._task = asyncio.create_task(self._run(f"[You just joined the call with {names}. Say a quick hi, a few words.]"))

    def end(self) -> None:
        """Leave the call as soon as possible."""
        self._ending = True

    async def wait_ended(self) -> None:
        """Leave the call and wait until that's done."""
        self.end()
        if self._task is not None:
            await asyncio.wait([self._task], timeout=10)

    def _listen(self) -> None:
        """Receive everyone's voice; starts again by itself if Discord's stream breaks."""

        def stopped(error: Optional[Exception]) -> None:
            """Restart after a problem (called on another thread).

            Args:
                error (Optional[Exception]): What went wrong, if anything.
            """
            if error is not None:
                log.warning("Listening in voice stopped: %r", error)
            self._loop.call_soon_threadsafe(self._loop.call_later, 1.0, self._listen_again)

        self.client.listen(VoiceListener(self.inbox.put), after=stopped)

    def _listen_again(self) -> None:
        """Start listening again, unless the call is over."""
        if self._ending or self.client.is_listening():
            return
        if self.client.is_connected():
            log.info("Listening in voice again.")
            self._listen()
        else:
            self._loop.call_later(2.0, self._listen_again)

    async def _run(self, greeting: str) -> None:
        """Keep the conversation going until the call ends.

        Args:
            greeting (str): What to tell her when she joins.
        """
        try:
            await self._greet(greeting)
            while not self._should_leave(time.monotonic()):
                started = time.monotonic()
                await self._pass_on(started)
                await asyncio.sleep(max(0.005, STEP_SECONDS - (time.monotonic() - started)))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.exception("NOVA's voice call broke: %r", error)
        finally:
            self._ending = True
            if self._bye is not None:
                self._bye.done.set()  # Don't keep whoever is waiting for it.
            await self._hang_up()
            try:
                await self._gemini.aio.aclose()
            except Exception as error:
                log.debug("Couldn't close the Gemini client: %r", error)
            self.client.stop()
            try:
                await self.client.disconnect(force=True)
            finally:
                self._on_end()
                log.info("NOVA left the voice chat %s.", self.channel)

    def _should_leave(self, now: float) -> bool:
        """Check whether the call is over.

        Args:
            now (float): The time in seconds.

        Returns:
            bool: True if she should go now.
        """
        if self._ending or self.agent.sleep.state == SleepState.ASLEEP:
            return True
        if self._leave_at is not None and now >= self._leave_at and not self.talking:
            return True
        if self.client.is_connected():
            self._connected_at = now
        elif now - self._connected_at > LOST_SECONDS:
            log.warning("NOVA lost the voice chat %s.", self.channel)
            return True
        if self.people():
            self._alone_since = None
            return False
        if self._alone_since is None:
            self._alone_since = now
        return now - self._alone_since >= self.agent.config.get().voice_leave_after_minutes * 60

    # ----- Saying bye before she goes -------------------------------------

    def listeners(self) -> list[Any]:
        """Return the people in the call who can hear her.

        Returns:
            list[Any]: The members.
        """
        return [member for member in self.people() if _can_hear(member)]

    async def say_goodbye(self, note: str) -> bool:
        """Have her say she's going at the next pause, and wait until she has said it.

        Args:
            note (str): What to tell her.

        Returns:
            bool: Whether people heard it.
        """
        if self._ending or self._leave_at is not None or self._bye is not None or not self.listeners():
            return False
        self._bye = bye = Goodbye(note, time.monotonic() + BYE_PATIENCE_SECONDS)
        try:
            async with asyncio.timeout(BYE_TIMEOUT_SECONDS):
                await bye.done.wait()
        except TimeoutError:
            log.warning("NOVA didn't get to say bye in %s.", self.channel)
        finally:
            self._bye = None
        return bye.heard

    async def _saying_bye(self, now: float) -> bool:
        """Say bye if she's about to go and it's quiet, and notice when she has said it.

        Args:
            now (float): The time in seconds.

        Returns:
            bool: True while she's saying it, when nothing else should happen.
        """
        bye = self._bye
        if bye is None:
            return False
        if bye.started:
            if bye.heard and not self.talking and not self._awaiting:
                bye.done.set()
            return True
        if self._listening or self.talking or (self._awaiting and now < bye.hurry_at):
            return False
        bye.started = True
        self.turns = TurnTaker(self.agent.config.get().voice_pause_seconds)  # Nobody talks over her bye.
        await self._say_unasked(bye.note)
        return True

    async def _say_unasked(self, note: str) -> None:
        """Have her say something out loud without anyone talking to her.

        Args:
            note (str): What to tell her.
        """
        self._hold_back()
        self._speaking_up = True  # Like her "hi", this is always heard.
        await self._greet(note)

    def _is_listening(self, now: float) -> bool:
        """Check whether she's paying attention to what people say.

        Args:
            now (float): The time in seconds.

        Returns:
            bool: False while she's away from her phone or saying bye. What people say then isn't sent to Gemini.
        """
        return not self.agent.away and (self._bye is None or not (self._bye.started or now >= self._bye.hurry_at))

    async def _check_away(self) -> None:
        """Notice when she comes back to her phone, and have her say so."""
        if self.agent.away:
            self._was_away = True
        elif self._was_away:
            self._was_away = False
            if self.listeners() and self.agent.sleep.state == SleepState.AWAKE:
                await self._say_unasked(_BACK)

    def _leave_if_silent(self, now: float) -> bool:
        """Have her say bye and leave if nobody has said a word for too long.

        Args:
            now (float): The time in seconds.

        Returns:
            bool: True if she's going.
        """
        if self._going is not None:
            return True
        if self.agent.away:
            self._words_at = now  # She can't hear anyone, so start over when she's back.
            return False
        minutes = self.agent.config.get().voice_leave_after_quiet_minutes
        too_long = now - self._words_at - minutes * 60
        if minutes <= 0 or too_long < 0:
            return False
        if self.talking or self._bye is not None or self._leave_at is not None or not self.people():
            return False  # She's busy or already going. (_should_leave handles being alone.)
        if now - self._last_active < WORDS_SECONDS and too_long < NOISY_SECONDS:
            return False  # That may have been someone talking after all.

        async def go() -> None:
            """Say bye if anyone can hear it, then leave."""
            await self.say_goodbye(_TOO_QUIET)
            self.sent_away = True  # Or she'd drop in on the same silence again.
            self.end()

        log.info("Nobody has talked in %s for too long; NOVA is leaving.", self.channel)
        self._going = asyncio.create_task(go())
        return True

    # ----- People coming and going ----------------------------------------

    def on_move(self, member: Any, joined: bool) -> None:
        """Remember to tell her that someone joined or left the call.

        Args:
            member (Any): Who.
            joined (bool): True if they joined, False if they left.
        """
        if joined:
            self._words_at = time.monotonic()  # Give them a chance to say something.
        else:
            self.turns.forget(member.id)
        self._notes.append(f"[{_label(member)} (@{member.name}) {'joined' if joined else 'left'} the call.]")
        del self._notes[:-20]

    def moved(self) -> None:
        """Tell the people in a channel she was dragged into that she's listening, or leave."""

        async def tell() -> None:
            """Post the notice, and leave if that's not possible."""
            if not await _tell_people(self.agent.config.get(), self.channel):
                self.end()

        self._moving = asyncio.create_task(tell())

    # ----- From Discord to Gemini -----------------------------------------

    @property
    def talking(self) -> bool:
        """Whether NOVA is talking, or about to.

        Returns:
            bool: True while she has something to say that people get to hear.
        """
        return (self._answering and self._speaking_up) or (self._speech is not None and not self._speech.ended)

    async def _greet(self, greeting: str) -> None:
        """Have her say something without anyone talking first.

        Args:
            greeting (str): What to tell her.
        """
        if not await self._connected(time.monotonic()):
            return
        try:
            await self._send(activity_start=types.ActivityStart())
            await self._send_notes()
            await self._send(text=greeting)
            self._turn_from = None
            await self._send(activity_end=types.ActivityEnd())
            self._awaiting = True
        except Exception as error:
            await self._connection_failed(error)

    async def _send_notes(self) -> None:
        """Tell her what she should know before she answers, like the time and who joined."""
        # Her prompt only has the time the call connected, and calls can go on for hours.
        now = clock(datetime.now())
        if now != self._told_time:
            await self._send(text=f"[It's {now}.]")
            self._told_time = now
        for note in self._notes:
            await self._send(text=note)
        self._notes.clear()

    async def _break_ice(self, now: float, heard: bool) -> None:
        """Have her bring up something new if nobody has talked for a while. Once per silence.

        Args:
            now (float): The time in seconds.
            heard (bool): Whether someone is talking.
        """
        if heard or self.talking or self.agent.away:
            self._quiet_since = now
            return
        minutes = self.agent.config.get().voice_break_ice_minutes
        # Only words end a silence. Noises don't, or she'd keep talking to nobody.
        tried = self._ice_at is not None and self._words_at <= self._ice_at
        wait = minutes * 60 * self._ice_wait * 2 ** min(self._ice_ignored, 3)  # Longer if nobody talks with her.
        if tried or minutes <= 0 or now - self._quiet_since < wait:
            return
        listeners = self.listeners()
        if not listeners or self.agent.sleep.state != SleepState.AWAKE or self._leave_at is not None:
            return
        self._ice_at = now
        self._ice_ignored += 1
        self._ice_wait = random.uniform(1, 1.5)
        log.info("It's been quiet in %s; NOVA is breaking the ice.", self.channel)
        await self._say_unasked(_BREAK_ICE.format(names=", ".join(_label(member) for member in listeners)))

    async def _pass_on(self, now: float) -> None:
        """Send whatever people said since last time.

        Args:
            now (float): The time in seconds.
        """
        listening = self._is_listening(now)
        while (sound := self.inbox.take()) is not None:
            if not listening:
                continue
            member, pcm = sound
            self._names[member.id] = _label(member)
            self.turns.hear(member.id, pcm, now)
        if now < self._retry_at:
            return  # Gemini isn't reachable; try again in a bit.
        if self._receiver is not None and self._receiver.done():
            await self._connection_failed(None if self._receiver.cancelled() else self._receiver.exception())
            return

        if await self._saying_bye(now):
            return
        await self._check_away()
        if self._session is None and self.turns.waiting and not await self._connected(now):
            return  # What they said is kept until she's connected.
        if self.talking:
            self._spoke_at = now
        # While she's working on an answer, a small noise shouldn't make her drop it.
        answering = self.talking or (self._awaiting and (self._owed or self._speaking_up))
        pause = self.agent.config.get().voice_pause_seconds
        self.turns.pause_seconds = pause * QUICK_PAUSE if self._is_for_her() else pause
        steps = self.turns.step(now, answering)
        await self._rest_if_quiet(now, bool(steps))
        if not self._leave_if_silent(now):
            await self._break_ice(now, bool(steps))
        if not steps:
            await self._nudge(now)
            return
        if not await self._connected(now):
            return
        try:
            for step in steps:
                await self._send_step(step)
        except Exception as error:
            await self._connection_failed(error)

    async def _nudge(self, now: float) -> None:
        """Ask her once more if someone said her name and she didn't say anything.

        Args:
            now (float): The time in seconds.
        """
        if not self._owed or self._listening or self.talking or self._awaiting or self._calling:
            return
        if now - self._turn_done_at < NUDGE_SECONDS or self.turns.open:
            return
        self._owed = False  # Only once.
        if self.agent.away or self._bye is not None or self._leave_at is not None:
            return
        log.info("Someone said NOVA's name in voice and she didn't answer; asking her again.")
        self._hold_back()
        who = self._turn_from
        await self._greet(_NUDGE)
        self._turn_from = who  # It's still an answer to them.

    async def _rest_if_quiet(self, now: float, heard: bool) -> None:
        """Hang up on Gemini when nobody has talked for a while, or when it's about to hang up itself.

        Args:
            now (float): The time in seconds.
            heard (bool): Whether someone is talking.
        """
        if heard or self.talking:
            self._last_active = now
        elif self._session is not None and now - self._last_active > (RENEW_SECONDS if self._renew else IDLE_SECONDS):
            await self._hang_up()

    async def _send_step(self, step: Step) -> None:
        """Pass one step from the TurnTaker on to Gemini.

        Args:
            step (Step): What to send.
        """
        if isinstance(step, Start):
            self._stop_speaking()
            self._hold_back()
            self._listening = True
            self._turn_at = time.monotonic()
            await self._send(activity_start=types.ActivityStart())
            await self._send_notes()
        elif isinstance(step, Speaker):
            await self._send(text=f"[From {self._names.get(step.user_id, 'Someone')}'s mic:]")
        elif isinstance(step, Sound):
            for start in range(0, len(step.pcm), _MAX_SOUND_BYTES):
                piece = step.pcm[start : start + _MAX_SOUND_BYTES]
                await self._send(audio=types.Blob(data=piece, mime_type=_MIME_TYPE))
        elif isinstance(step, End):
            names = [self._names.get(user_id, "Someone") for user_id in step.speakers]
            if len(names) > 1:
                # Gemini doesn't promise to keep text and sound in order, so say it again.
                await self._send(text=f"[Who you heard just now, in order: {', '.join(names)}]")
            self._listening = False
            self._turn_from = step.speakers[-1] if step.speakers else None
            await self._send(activity_end=types.ActivityEnd())
            self._awaiting = True
            self._interrupted = False
            self._heard_from(step.speakers)

    # ----- Does she want to speak? ----------------------------------------

    def _hold_back(self) -> None:
        """Keep what she says to herself until she calls respond, because someone started talking."""
        if self._speaking_up and self._said:
            self._log_said("cut off")
        self._held.clear()
        self._said.clear()
        self._heard.clear()
        self._answered = False
        self._speaking_up = not self.agent.config.get().voice_decides_when_to_speak

    def _speak_up(self) -> None:
        """Let people hear her answer, with anything she already said of it."""
        self._speaking_up = True
        self._ice_ignored = 0
        if _UNHEARD in self._notes:
            self._notes.remove(_UNHEARD)
            log.info("NOVA said that out loud after all.")
        held = b"".join(self._held)
        self._held.clear()
        if held:
            self._speak(held)
            if not self._answering and self._speech is not None:
                self._speech.complete()  # Gemini had already sent everything.

    def _check_forgotten(self) -> None:
        """Let people hear her answer if she forgot to call respond.

        If they're surely talking to her, that's as soon as she starts, so nobody has to wait for the end of it.
        """
        if self._speaking_up or not self._held or (self._answering and self._listening):
            return
        # With one person, whatever they say is for her, but a noise isn't.
        words = has_words("".join(self._heard))
        alone = len(self.people()) <= 1 and words
        if not (alone or self._owed):
            # She came up with something to say, so let it be heard, unless she's been joining in too much.
            said = "".join(self._said)
            if not words or _THOUGHTS.search(said):
                return
            chatting = self._chatting(self._turn_from)
            if self._answering and not (chatting and len(said.split()) >= ENOUGH_WORDS):
                return  # Wait for the rest.
            if not chatting and not self._may_join_in():
                return
        log.debug("NOVA forgot to call respond, but had an answer.")
        self._speak_up()

    def _is_for_her(self) -> bool:
        """Check whether what's being said now is surely for her, so she can answer quickly.

        Returns:
            bool: True if someone said her name, is still talking with her, or is alone with her.
        """
        return self._owed or len(self.people()) <= 1 or self._chatting(self.turns.speaker)

    def _chatting(self, speaker: Optional[int]) -> bool:
        """Check whether what someone says is probably part of a conversation with her.

        Args:
            speaker (Optional[int]): Who's talking, or talked last.

        Returns:
            bool: True if it's from the person she just talked to, or she just said something to everyone.
        """
        recent = self._turn_at - self._spoke_at < CHATTING_SECONDS
        return recent and self._chatting_with in (None, speaker)

    def _may_join_in(self) -> bool:
        """Check whether she may join in on other people's conversation now, and if so, count it.

        Returns:
            bool: False if she did that a moment ago.
        """
        now = time.monotonic()
        wait = self.agent.config.get().voice_join_in_wait_seconds
        if self._joined_in_at is not None and now - self._joined_in_at < wait:
            return False
        self._joined_in_at = now
        return True

    def _notice_name(self) -> None:
        """Remember that someone said her name, until people have heard her answer."""
        me = self.channel.guild.me
        others = [_label(member) for member in self.channel.members if member.id != me.id]
        if not self._answered and says_name("".join(self._heard), ["nova", me.name, me.display_name], others):
            self._owed = True

    async def _send(self, **realtime_input: Any) -> None:
        """Send one thing to Gemini.

        Args:
            **realtime_input (Any): One argument for ``send_realtime_input``.
        """
        async with asyncio.timeout(CONNECT_TIMEOUT_SECONDS):
            await self._session.send_realtime_input(**realtime_input)

    def _heard_from(self, user_ids: list[int]) -> None:
        """Update her sleep, mood and people notes after people talked.

        Args:
            user_ids (list[int]): Who talked.
        """
        now = datetime.now()
        self.agent.sleep.on_message(now, pinged=False)  # Keeps her up while people are talking.
        self.agent.mood.on_chat(now, addressed=False)
        if not self.agent.config.get().people_enabled:
            return
        for member in self.people():
            if member.id in user_ids:
                self.agent.remember_user(member)
                self.agent.people.seen(member.name, now)

    # ----- The connection to Gemini ---------------------------------------

    async def _connected(self, now: float) -> bool:
        """Connect to Gemini if she isn't already, picking up where they left off.

        Args:
            now (float): The time in seconds.

        Returns:
            bool: Whether she's connected.
        """
        if self._session is not None:
            return True
        config = self.agent.config.get()
        self._tools = {tool.__name__: tool for tool in self._make_tools()}
        settings = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=self.agent.voice_prompt(self.channel, self.people()),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=config.voice_name))
            ),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            # What people say in words, to notice her name.
            input_audio_transcription=types.AudioTranscriptionConfig(
                custom_vocabulary=["Nova", *(_label(member) for member in self.channel.members)]
            ),
            # TurnTaker decides when people start and stop talking.
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
            ),
            # Lets a call go on for longer than 15 minutes.
            context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
            session_resumption=types.SessionResumptionConfig(handle=self._resume_handle),
            tools=[types.Tool(function_declarations=[declare_tool(tool) for tool in self._tools.values()])],
        )
        backup = config.gemini_model or DEFAULT_MODEL
        model = backup if self._use_backup else config.voice_model or backup
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_SECONDS):
                self._session = await self._connection.enter_async_context(
                    self._gemini.aio.live.connect(model=model, config=settings)
                )
        except Exception as error:
            if isinstance(error, errors.APIError) and model != backup and not self._resume_handle:
                # Gemini said no to a new conversation, for example because this model isn't free for her key.
                log.warning("Can't use %s for voice, so this call uses %s: %r", model, backup, error)
                self._use_backup = True
                return await self._connected(now)
            await self._connection_failed(error)
            return False
        self._renew = False
        self._last_active = self._opened_at = now
        self._receiver = asyncio.create_task(self._receive(self._session))
        log.info("Voice connected to %s.", model)
        return True

    async def _connection_failed(self, error: Optional[BaseException]) -> None:
        """Drop a broken connection and try again shortly, or leave if it keeps failing.

        Args:
            error (Optional[BaseException]): What went wrong.
        """
        log.warning("Voice lost its connection to Gemini: %r", error)
        if self._session is not None and time.monotonic() - self._opened_at > 60:
            self._failures = 0  # It was working, so this is a new problem.
        await self._hang_up()
        self._stop_speaking()
        self._listening = False
        expired = self._resume_handle is not None and "session not found" in str(error).lower()
        if self._bye is not None:
            self._bye.started = self._bye.heard = False  # Say it again once she's connected.
        self._hold_back()
        self._interrupted = False
        self.turns.start_over()
        if expired:  # Only the old conversation is gone, so start a new one right away.
            self._resume_handle = None
            return
        if self._failures >= len(RETRY_DELAYS_SECONDS):
            log.error("NOVA can't reach Gemini for voice, so she's leaving the call.")
            text = "sry my connection keeps dying, gonna hop off 😭 (Gemini isn't answering, see the log)"
            await _post(self.agent.config.get(), self.channel, text)
            self.end()
            return
        self._retry_at = time.monotonic() + RETRY_DELAYS_SECONDS[self._failures]
        if self._failures:
            self._resume_handle = None  # Maybe the old conversation can't be continued.
            if self.agent.config.get().voice_model and not self._use_backup:
                self._use_backup = True
                log.warning("The model under voice in config.yaml isn't answering, so this call uses the normal one.")
        self._failures += 1

    async def _hang_up(self) -> None:
        """Close the conversation with Gemini. The next one continues where it stopped."""
        for task in self._calling:
            task.cancel()
        if self._receiver is not None:
            self._receiver.cancel()
            await asyncio.wait([self._receiver])
            self._receiver = None
        self._session = None
        self._answering = self._awaiting = False
        connection, self._connection = self._connection, AsyncExitStack()
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_SECONDS):
                await connection.aclose()
        except Exception as error:
            log.debug("Closing the voice connection failed: %r", error)

    # ----- From Gemini to Discord -----------------------------------------

    async def _receive(self, session: Any) -> None:
        """Handle everything Gemini sends, until the connection closes.

        Args:
            session (Any): The conversation.
        """
        while True:
            async for message in session.receive():  # Ends after each of her turns.
                await self._handle(session, message)

    async def _handle(self, session: Any, message: types.LiveServerMessage) -> None:
        """Handle one message from Gemini.

        Args:
            session (Any): The conversation.
            message (types.LiveServerMessage): The message.
        """
        update = message.session_resumption_update
        if update and update.resumable and update.new_handle:
            self._resume_handle = update.new_handle
        if message.go_away:
            self._renew = True
        if message.server_content:
            heard = message.server_content.input_transcription
            if heard and heard.text:
                self._heard.append(heard.text)
                if has_words("".join(self._heard)):
                    self._words_at = time.monotonic()
                self._notice_name()
                self._check_forgotten()  # The words can come in after her answer.
            self._handle_content(message.server_content)
        if message.tool_call and message.tool_call.function_calls:
            # On the side, so she keeps hearing people while a tool runs.
            task = asyncio.create_task(self._call_tools(session, message.tool_call.function_calls))
            self._calling.add(task)
            task.add_done_callback(self._calling.discard)

    async def _call_tools(self, session: Any, calls: list[types.FunctionCall]) -> None:
        """Run the tools she asked for and send back the results.

        Args:
            session (Any): The conversation.
            calls (list[types.FunctionCall]): What to run.
        """
        results = [await call_tool(self._tools, call) for call in calls]
        try:
            await session.send_tool_response(function_responses=results)
        except Exception as error:  # The connection broke; _pass_on notices that too.
            log.debug("Couldn't send tool results: %r", error)

    def _handle_content(self, content: types.LiveServerContent) -> None:
        """Play what she says, and notice when she's done or was interrupted.

        Args:
            content (types.LiveServerContent): What Gemini sent.
        """
        if content.interrupted:
            self._stop_speaking()
            self._interrupted = self._answering = False
            self._log_said("cut off")
        elif not self._interrupted:
            if content.output_transcription and content.output_transcription.text:
                self._said.append(content.output_transcription.text)
                self._check_forgotten()
            for part in (content.model_turn.parts or []) if content.model_turn else []:
                if part.inline_data and part.inline_data.data:
                    self._failures = 0  # It works.
                    self._answering = True
                    self._say(part.inline_data.data)
        if content.generation_complete or content.turn_complete:
            self._answering = False
            if self._speech is not None:
                self._speech.complete()
        if content.turn_complete:
            self._interrupted = self._awaiting = False
            self._turn_done_at = time.monotonic()
            self._failures = 0
            self._check_forgotten()
            self._log_said()

    def _say(self, pcm: bytes) -> None:
        """Say something, or keep it back while she hasn't called respond.

        Args:
            pcm (bytes): 24 kHz mono sound.
        """
        if self._speaking_up:
            self._speak(pcm)
        else:
            self._held.append(pcm)
            self._check_forgotten()

    def _speak(self, pcm: bytes) -> None:
        """Say something in the call, after anything she's still saying.

        Args:
            pcm (bytes): 24 kHz mono sound.
        """
        if not self._answered and self._turn_from is not None:
            log.info("NOVA started answering %.1fs after they stopped talking.", time.monotonic() - self.turns.last_heard)
        self._answered, self._owed = True, False
        self._chatting_with, self._spoke_at = self._turn_from, time.monotonic()
        if self._bye is not None and self._bye.started:
            self._bye.heard = True
        if self._speech is not None and self._speech.add(pcm):
            return
        self.client.stop_playing()  # The last speech has ended, but its thread may still be closing.
        self._speech = Speech(self.agent.config.get().voice_microphone)
        self._speech.add(pcm)
        try:
            self.client.play(self._speech)
        except discord.ClientException as error:  # Discord is reconnecting.
            log.debug("Couldn't talk in voice: %r", error)
            self._speech = None

    def _stop_speaking(self) -> None:
        """Stop talking, because someone else is."""
        if self._speech is not None:
            self._speech.cut_off()
            self._speech = None
        if self._answering:
            self._interrupted = True
            self._answering = False

    def _log_said(self, how: str = "") -> None:
        """Log what she said out loud, or that she stayed quiet. What other people say is never logged.

        Args:
            how (str): Something to add, like "cut off".
        """
        text = "".join(self._said).strip()
        self._said.clear()
        if self._speaking_up:
            if text:
                log.info("NOVA said in voice%s: %s", f" ({how})" if how else "", text)
        elif text and not how:
            log.info("NOVA kept this to herself in voice: %s", text)
            if _UNHEARD not in self._notes:
                self._notes.append(_UNHEARD)

    # ----- Tools ----------------------------------------------------------

    def _make_tools(self) -> list[Callable]:
        """Return the tools she can use while talking.

        Returns:
            list[Callable]: The tool functions.
        """
        config = self.agent.config.get()
        # Follow-ups she plans go to the text channel she was asked in, or to DMs if she can't post there.
        can_ask = isinstance(self.text_channel, discord.TextChannel) and config.may_message_in(self.text_channel)
        return [
            self.respond,
            *([self.react_to_noise] if config.voice_react_to_noise else []),
            self.leave_call,
            *self.agent.voice_tools(self.channel, self.text_channel.id if can_ask else None),
        ]

    def respond(self, joining_in: bool = False) -> str:
        """Speak in the call. People only hear what you say after calling this, so call it first each time you want to answer.

        Don't call it when they're talking to each other and you have nothing to add.

        Args:
            joining_in (bool): False if they're talking to you: they said your name, asked you something, or are
                answering what you just said. True if they're talking to each other and you want to join in.

        Returns:
            str: What happens next.
        """
        if self._listening:
            return "Someone started talking again. Listen first."
        for_her = self._owed or len(self.people()) <= 1 or self._chatting(self._turn_from)
        if joining_in and not for_her and not self._may_join_in():
            return "You joined in a moment ago, so let them talk this time. Say nothing."
        self._speak_up()
        return "They can hear you now. Say it."

    def react_to_noise(self) -> str:
        """Speak in the call about a noise you just heard, when nobody said any words. Call it first, then talk.

        Use it for noises a friend would say something about, like a dog barking, a crash, a loud sneeze or music.
        Say one short thing that fits the noise, or ask what it was if you can't tell. Don't use it for breathing,
        typing, clicks, static or a steady hum.

        Returns:
            str: What happens next.
        """
        if self._listening:
            return "Someone started talking again. Listen first."
        now = time.monotonic()
        wait = self.agent.config.get().voice_noise_wait_seconds
        if self._noise_at is not None and now - self._noise_at < wait:
            return "You reacted to a noise just now, so let this one go. Say nothing."
        self._noise_at = now
        log.info("NOVA is reacting to a noise.")
        self._speak_up()
        return "They can hear you now. Say it."

    def leave_call(self) -> str:
        """Leave the voice call. Use it when someone asks you to leave, or you're going to sleep. Say bye first.

        Returns:
            str: What happens next.
        """
        if self._listening:
            return "Someone started talking again. Listen first."
        self._speak_up()
        self.sent_away = True
        self._leave_at = time.monotonic() + BYE_SECONDS
        return "You'll leave as soon as you stop talking."


async def _post(config: Config, channel: Any, text: str) -> bool:
    """Post a message, if she's allowed to (by Discord and by never_message_in).

    Args:
        config (Config): The current settings.
        channel (Any): Where.
        text (str): The message.

    Returns:
        bool: Whether it was posted.
    """
    if not config.may_message_in(channel):
        log.info("NOVA doesn't post in %s (never_message_in in config.yaml).", channel)
        return False
    try:
        await channel.send(text)
        return True
    except discord.HTTPException as error:
        log.info("Couldn't post in %s: %r", channel, error)
        return False


async def _tell_people(config: Config, channel: Any, where: Any = None) -> bool:
    """Tell the people in a voice chat that NOVA is a bot and where their voice goes.

    Args:
        config (Config): The current settings.
        channel (Any): The voice channel.
        where (Any): Where to post it, or None for the voice channel's own chat.

    Returns:
        bool: Whether it was posted.
    """
    return await _post(config, where or channel, NOTICE.format(channel=channel.name, prefix=COMMAND_PREFIX))


def _count_people(channel: Any) -> int:
    """Count the people in a voice channel, without bots.

    Args:
        channel (Any): The voice channel.

    Returns:
        int: How many there are.
    """
    return sum(not member.bot for member in channel.members)


class VoiceChats:
    """The voice chats NOVA is in, at most one per server (Discord's limit for bots)."""

    def __init__(self, agent: NovaAgent):
        """Start in no voice chats.

        Args:
            agent (NovaAgent): NOVA.
        """
        self.agent = agent
        self.calls: dict[int, VoiceCall] = {}
        self._joining = asyncio.Lock()
        self._last_look = time.monotonic()  # When she last looked for a voice chat to drop in on.
        self._stay_out: set[int] = set()  # Channels she was sent away from or that were too quiet, until everyone has left them.

    async def join_for(self, member: Any, text_channel: Any) -> str:
        """Join the voice channel someone is in, or else the one with the most people.

        Args:
            member (Any): Who asked, in a text channel.
            text_channel (Any): Where they asked.

        Returns:
            str: The name of the voice channel.

        Raises:
            VoiceError: If she can't, with the reason.
        """
        state = getattr(member, "voice", None)
        if state is None or state.channel is None:
            channel = self._pick_channel(text_channel.guild, asked=True)
            if channel is None:
                raise VoiceError("nobody is in a voice channel you can join. Tell them to get in one first")
            await self._join_channel(channel, text_channel)
            return channel.name
        return await self.join(member, text_channel)

    async def join(self, member: Any, text_channel: Any) -> str:
        """Join the voice channel someone is in.

        Args:
            member (Any): Who asked.
            text_channel (Any): Where they asked.

        Returns:
            str: The name of the voice channel.

        Raises:
            VoiceError: If she can't, with the reason.
        """
        state = getattr(member, "voice", None)
        channel = state.channel if state else None
        if channel is None:
            raise VoiceError("get in a voice channel first, then ask me again")
        if not isinstance(channel, discord.VoiceChannel):
            raise VoiceError("i can only join normal voice channels, not stages")
        await self._join_channel(channel, text_channel)
        return channel.name

    def has_company(self) -> bool:
        """Check whether she's in a call with someone who can hear her.

        Returns:
            bool: True if she is.
        """
        return any(call.listeners() for call in self.calls.values() if not call.ending)

    async def say_goodbye(self, note: str) -> bool:
        """Have her say she's going in every call she's in, and wait until she has.

        Args:
            note (str): What to tell her.

        Returns:
            bool: True if anyone heard it.
        """
        return any(await asyncio.gather(*(call.say_goodbye(note) for call in list(self.calls.values()))))

    async def drop_in(self, guilds: Any) -> None:
        """Join a voice chat in each server without being asked, if it's time to look for one again.

        Args:
            guilds (Any): The servers she's in.
        """
        config = self.agent.config.get()
        now = time.monotonic()
        if config.voice_drop_in_minutes <= 0 or now - self._last_look < config.voice_drop_in_minutes * 60:
            return
        self._last_look = now
        if not config.voice_enabled:
            return
        for guild in guilds:
            if self.agent.sleep.state != SleepState.AWAKE or self.agent.away:
                return
            channel = None if guild.id in self.calls else self._pick_channel(guild)
            if channel is None:
                continue
            try:
                await self._join_channel(channel, channel, only_if_free=True)
            except VoiceError as error:
                log.info("NOVA couldn't drop in on %s: %s", channel, error)

    def _pick_channel(self, guild: Any, asked: bool = False) -> Any:
        """Pick the voice channel with the most people that she can drop in on.

        Args:
            guild (Any): The server.
            asked (bool): Someone asked for her, so she may go back to a channel she's staying out of.

        Returns:
            Any: The channel, or None if there isn't one.
        """
        best, most = None, 0
        config = self.agent.config.get()
        for channel in guild.voice_channels:
            if not config.may_message_in(channel):
                continue  # She couldn't tell people there that she's listening.
            count = _count_people(channel)
            if count <= most or channel == guild.afk_channel:
                continue
            if channel.id in self._stay_out and not asked:
                continue
            allowed = channel.permissions_for(guild.me)
            full = channel.user_limit and len(channel.members) >= channel.user_limit and not allowed.move_members
            if allowed.view_channel and allowed.connect and allowed.speak and not full:
                best, most = channel, count
        return best

    async def _join_channel(self, channel: Any, text_channel: Any, only_if_free: bool = False) -> None:
        """Join a voice channel, after telling the people in it that she's listening.

        Args:
            channel (Any): The voice channel.
            text_channel (Any): Where she was asked to join, or the voice channel itself.
            only_if_free (bool): Do nothing if she's already in a call in that server.

        Raises:
            VoiceError: If she can't, with the reason.
        """
        config = self.agent.config.get()
        if not config.voice_enabled:
            raise VoiceError("voice is turned off in config.yaml (voice: enabled)")
        if not api_key():
            raise VoiceError("voice needs a GEMINI_API_KEY in .env")
        allowed = channel.permissions_for(channel.guild.me)
        if not (allowed.connect and allowed.speak):
            raise VoiceError(f"i'm not allowed to connect and speak in {channel.name}")

        async with self._joining:
            current = self.calls.get(channel.guild.id)
            if current is not None:
                if only_if_free:
                    return
                if current.channel.id == channel.id:
                    raise VoiceError("im already in there with you")
                await current.wait_ended()
            # Nobody should be listened to without knowing, so no notice means no joining.
            if not await _tell_people(config, channel) and not await _tell_people(config, channel, text_channel):
                raise VoiceError("i can't post in the voice channel's chat, so i can't tell people im listening")
            await self._connect(channel, text_channel)

    async def _connect(self, channel: Any, text_channel: Any) -> None:
        """Connect to a voice channel and start the call.

        Args:
            channel (Any): The voice channel.
            text_channel (Any): Where she was asked to join.

        Raises:
            VoiceError: If Discord doesn't let her in.
        """
        try:
            client = await channel.connect(cls=voice_recv.VoiceRecvClient, timeout=30)
        except (discord.DiscordException, asyncio.TimeoutError, RuntimeError, OSError) as error:
            log.warning("Couldn't join voice channel %s: %r", channel, error, exc_info=True)
            raise VoiceError("i couldn't connect to the voice channel, check the log") from error
        now = datetime.now()
        self.agent.come_back()  # Someone asked for her, so she picks up her phone.
        if self.agent.sleep.on_message(now, pinged=True) == "woken":
            self.agent.mood.on_woken(now)
            self.agent.dreams.stop()
            self.agent.update_presence()
        guild_id = channel.guild.id

        def ended() -> None:
            """Forget the call."""
            ended_call = self.calls.pop(guild_id, None)
            if ended_call is not None and ended_call.sent_away:
                self._stay_out.add(ended_call.channel.id)

        try:
            call = VoiceCall(self.agent, client, text_channel, on_end=ended)
            self.calls[guild_id] = call
            call.start()
        except Exception as error:
            self.calls.pop(guild_id, None)
            await client.disconnect(force=True)
            log.exception("Couldn't start listening in %s", channel)
            raise VoiceError("i joined but couldn't start listening, check the log") from error
        log.info("NOVA joined the voice chat %s.", channel)

    async def leave(self, guild: Any) -> bool:
        """Leave the voice chat in a server.

        Args:
            guild (Any): The server.

        Returns:
            bool: False if she wasn't in one.
        """
        call = self.calls.get(guild.id) if guild else None
        if call is None:
            return False
        call.sent_away = True
        await call.wait_ended()
        return True

    async def close(self) -> None:
        """Leave every voice chat, because the bot is stopping."""
        await asyncio.gather(*(call.wait_ended() for call in list(self.calls.values())))

    def on_voice_state(self, member: Any, before: Any, after: Any) -> None:
        """Notice people joining and leaving her calls, or someone disconnecting her.

        Args:
            member (Any): Who moved, or changed something like their mute.
            before (Any): Where they were.
            after (Any): Where they are now.
        """
        if before.channel == after.channel:
            return
        if after.channel is not None and not member.bot and _count_people(after.channel) <= 1:
            self._stay_out.discard(after.channel.id)  # It was empty, so these are new people.
        call = self.calls.get(member.guild.id)
        if call is None:
            return
        if member.id == member.guild.me.id:
            if after.channel is None:
                # If she wasn't already leaving, someone disconnected her.
                call.sent_away = call.sent_away or not call.ending
                call.end()
            elif before.channel is not None:
                call.moved()
            return
        if member.bot:
            return
        if after.channel is not None and after.channel.id == call.channel.id:
            call.on_move(member, joined=True)
        elif before.channel is not None and before.channel.id == call.channel.id:
            call.on_move(member, joined=False)
