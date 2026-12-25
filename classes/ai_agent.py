"""The AI side of NOVA: decides whether to reply to a message and uses tools to act."""

import asyncio
import logging
import os
import random
import time
from contextlib import AsyncExitStack
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Optional, cast

import discord

from classes.agent_helpers import (
    ChatChannel,
    can_see_memory,
    clock,
    dm_partner,
    final_answer,
    format_message,
    looks_like_reply,
    memory_line,
    mentions_self,
    my_name_in,
    people_in,
    wants_me_in_voice,
    save_json,
    time_line,
    utc_now,
)
from classes.agent_tools import (
    CallChannelTools,
    ChannelTools,
    ChatTools,
    MemoryTools,
    PlanningTools,
    SleepTools,
    StatusTools,
    VoiceTools,
)
from classes.config import Config, ConfigFile
from classes.dreams import Dreamer
from classes.followups import FollowUps
from classes.gemini_backend import GeminiChat, GeminiClient
from classes.memory import MemoryManager
from classes.mood import Mood, Status, StatusRotation
from classes.people import People
from classes.presence import prompt_lines as channel_member_lines
from classes.sleep import SleepCycle, SleepPlan, SleepState, sleep_window
from constants import (
    FOLLOW_UPS_PATH,
    GIF_NOTE,
    IMAGES_HIDDEN_NOTE,
    IMAGES_VISIBLE_NOTE,
    MAX_ROUNDS,
    PEOPLE_PATH,
    PROJECT_DIR,
    SLEEP_CHANGES_PATH,
    STATUS_PATH,
    TOOL_INSTRUCTIONS,
    VOICE_INSTRUCTIONS,
)

log = logging.getLogger(__name__)

# Finds a channel to post a follow-up in: (channel id, DM user id) -> channel or None.
ChannelResolver = Callable[[Optional[int], Optional[int]], Awaitable[Optional[ChatChannel]]]
# Updates NOVA's Discord presence: (asleep, status).
PresenceSetter = Callable[[bool, Optional[Status]], Awaitable[None]]

# What's printed when her sleep state changes.
_SLEEP_EVENTS = {
    "asleep_on_start": "It's NOVA's sleep time, so she's asleep (pings will wake her).",
    "bedtime": "It's NOVA's bedtime. She'll be reminded until she goes to sleep.",
    "bedtime_moved": "NOVA moved her bedtime later, so she's staying up.",
    "fell_asleep": "NOVA stayed up too long and fell asleep.",
    "dozed_off": "The chat went quiet, so NOVA fell back asleep.",
    "woke_up": "NOVA woke up.",
}

# She's in the middle of a conversation if she and someone else both talked this recently.
CONVERSATION_TIME = timedelta(minutes=10)

# Someone who writes this soon after her is probably still talking with her.
REPLY_TIME = timedelta(minutes=3)


class NovaAgent:  # pylint: disable=too-many-instance-attributes  # All of NOVA's live state lives here.
    """Runs the Gemini Live model with tools for replying and for memory."""

    def __init__(
        self,
        memory: MemoryManager,
        get_history: Callable[[Any], list[dict]],
        config: ConfigFile,
        set_presence: Optional[PresenceSetter] = None,
        get_conversations: Optional[Callable[[], list[dict]]] = None,
        resolve_channel: Optional[ChannelResolver] = None,
    ):
        """Set up the agent.

        Args:
            memory (MemoryManager): The memory store NOVA reads and writes.
            get_history (Callable[[Any], list[dict]]): Returns the stored messages
                (oldest first) for a channel.
            config (ConfigFile): config.yaml; the model, prompt and
                timings come from it.
            set_presence (Optional[PresenceSetter]): Called with (asleep, status)
                to update her Discord status.
            get_conversations (Optional[Callable[[], list[dict]]]): Returns every stored
                conversation for nightly dreams, as dicts with "key", "label", "dm_with",
                "channel_id", "my_name" and "messages".
            resolve_channel (Optional[ChannelResolver]): Finds the channel to post a
                follow-up in.
        """
        self.memory = memory
        self.get_history = get_history
        self.config = config
        self.set_presence = set_presence
        self.resolve_channel = resolve_channel
        self.rng = random.Random()
        self.sleep = SleepCycle()
        self.sleep_plan = SleepPlan(SLEEP_CHANGES_PATH)
        self.people = People(PEOPLE_PATH)
        self.follow_ups = FollowUps(FOLLOW_UPS_PATH)
        self.mood = Mood(self.rng)
        self.status = StatusRotation(self.rng)
        self.dreams = Dreamer(self, get_conversations)
        self.voice_chats: Any = None  # VoiceChats, if voice is installed (set by bot.py).
        self.chess_games: Any = None  # ChessGames, if the chess package is installed (set by bot.py).

        # The AI connection. The model handles one thing at a time.
        self._exit_stack = AsyncExitStack()
        self._client: Optional[GeminiClient] = None
        self._model_name: Optional[str] = None
        self._model_can_see = False  # Whether the current model accepts images.
        self.model_lock = asyncio.Lock()

        # Per channel: the newest message, the last one handled, the pending
        # "wait, then respond" task, and the latest unanswered message aimed at NOVA.
        self._latest: dict[int, discord.Message] = {}
        self._handled: dict[int, int] = {}
        self._waiting: dict[int, asyncio.Task] = {}
        self._addressed: dict[int, discord.Message] = {}
        # When NOVA will be back if she's "away from her phone", and for how many
        # minutes she's about to go once she's told the people she's talking with.
        self._away_until: Optional[datetime] = None
        self._leaving_for: Optional[float] = None
        self._going_to_bed: Optional[asyncio.Task] = None
        # For breaking the ice in quiet channels: when each silence started and how
        # long to wait for it, the last thing a person said when she last tried,
        # and when she broke a silence (for the daily limit).
        self._silence_wait: dict[int, tuple[str, float]] = {}
        self._silence_tried: dict[int, str] = {}
        self._silence_posts: list[datetime] = []

        # The channel someone last talked to NOVA in (for bedtime reminders),
        # when to say good morning, and minutes counted by tick().
        self._last_channel: Optional[ChatChannel] = None
        self._good_morning_at: Optional[datetime] = None
        self._ticks = 0
        # Discord user IDs of people she's seen chatting, by lowercase username
        # (for real @pings and for DMing follow-ups).
        self.user_ids: dict[str, int] = {}
        # When she last sent follow-ups (for the limit in config.yaml).
        self._follow_up_times: list[datetime] = []
        self._started = datetime.now()
        self._my_name: Optional[str] = None
        # IDs of the Discord messages this copy of NOVA sent.
        self.sent_ids: set[int] = set()

    async def __aenter__(self) -> "NovaAgent":
        """Connect to Gemini Live (or try again later if that fails).

        Returns:
            NovaAgent: This agent.
        """
        try:
            await self.get_model()
        except Exception as error:
            log.warning("Couldn't reach Gemini Live yet (%r). Will try again when needed.", error)
            await self.disconnect()
        return self

    async def __aexit__(self, *exc_info) -> None:
        """Stop everything NOVA's doing and disconnect from the AI.

        Args:
            *exc_info (Any): The exception being raised, if any (ignored).
        """
        for task in self._waiting.values():
            task.cancel()
        if self._going_to_bed is not None:
            self._going_to_bed.cancel()
        self.dreams.stop()
        await self.disconnect()

    # ----- Receiving messages ---------------------------------------------

    def remember_user(self, user: discord.abc.User) -> None:
        """Note someone's user ID, so "@name" in NOVA's messages can ping them.

        Args:
            user (discord.abc.User): The person.
        """
        self.user_ids[user.name.lower()] = user.id

    def notify(self, message: discord.Message, pinged: bool = False, addressed: bool = False) -> None:
        """Tell NOVA a new message arrived. Returns immediately.

        NOVA waits until the channel has been quiet for a moment, then looks
        at everything new at once and decides whether to respond. While she's
        asleep she ignores messages unless she's pinged. She never answers
        (or wakes up for) messages in channels listed in never_message_in.

        Args:
            message (discord.Message): The new message.
            pinged (bool): Whether it mentions or replies to her (this can wake her up).
            addressed (bool): Whether it's aimed at her (a ping or her name), so she
                should definitely answer.
        """
        now = datetime.now()
        config = self.config.get()
        self.remember_user(message.author)
        if config.people_enabled:
            self.people.seen(message.author.name, now)
        if not config.may_message_in(message.channel):
            log.debug("NOVA doesn't post in #%s (never_message_in), so she won't answer.", message.channel)
            return
        woke = self.sleep.on_message(now, pinged)
        if woke == "ignore":
            return
        if woke == "woken":
            log.info("NOVA was woken up by @%s in #%s", message.author.name, message.channel)
            self.mood.on_woken(now)
            self.dreams.stop()  # Stop dreaming so she can answer.
            self.update_presence()
        self.mood.on_chat(now, addressed)

        self._last_channel = cast(ChatChannel, message.channel)
        channel_id = message.channel.id
        if addressed:
            self._addressed[channel_id] = message
        self._latest[channel_id] = message

        invited = addressed and self._can_join_voice(message, config) and wants_me_in_voice(message.content)
        if invited:
            self.come_back()  # People are waiting for her in voice, so she looks at her phone.

        # A new message restarts the pause, like someone still reading.
        waiting = self._waiting.get(channel_id)
        if waiting is not None and not waiting.done():
            waiting.cancel()
        elif not self.away and not invited:
            # Start of a new burst of messages: sometimes she's away from her phone.
            self._maybe_go_afk(config, now)
        self._waiting[channel_id] = asyncio.create_task(self._respond_after_pause(channel_id))

    def _can_join_voice(self, message: discord.Message, config: Config) -> bool:
        """Check whether she could join a voice chat in the server a message is from.

        Args:
            message (discord.Message): The message.
            config (Config): The current settings.

        Returns:
            bool: False in DMs, or if voice is off or not installed.
        """
        return self.voice_chats is not None and config.voice_enabled and getattr(message.channel, "guild", None) is not None

    @property
    def away(self) -> bool:
        """Whether she's away from her phone right now.

        Returns:
            bool: True until she's back.
        """
        return self._away_until is not None and datetime.now() < self._away_until

    def _go_away(self, minutes: float) -> None:
        """Put her phone down for a while.

        Args:
            minutes (float): For how long.
        """
        self._away_until = datetime.now() + timedelta(minutes=minutes)
        log.info("NOVA is away from her phone for %.0f min.", minutes)
        self._write_status(self.config.get())  # So the dashboard's countdown starts right away.

    def come_back(self) -> None:
        """Pick her phone up again, if she was away."""
        if self.away:
            self._away_until = None
            log.info("NOVA is back at her phone early.")
            self._write_status(self.config.get())

    def _maybe_go_afk(self, config: Config, now: datetime) -> None:
        """Sometimes NOVA goes away from her phone for a few minutes, like a person.

        If she's in the middle of a conversation, she says so first (see _leave).

        Args:
            config (Config): The current settings (for the chance and how long).
            now (datetime): The current local time.
        """
        if self.sleep.state != SleepState.AWAKE or config.texting_afk_chance <= 0 or self._leaving_for is not None:
            return
        if self.chess_games is not None and self.chess_games.games:
            return  # She'd still be making moves.
        chance = config.texting_afk_chance
        if config.mood_enabled:
            chance *= self.mood.afk_factor(now, self.hours_to_bedtime(config, now), False)
        if self.rng.random() >= chance:
            return
        low, high = sorted((config.texting_afk_minutes_min, config.texting_afk_minutes_max))
        minutes = self.rng.uniform(low, high)
        if self._conversations() or (self.voice_chats is not None and self.voice_chats.has_company()):
            self._leaving_for = minutes
        else:
            self._go_away(minutes)

    async def _respond_after_pause(self, channel_id: int) -> None:
        """Wait for the chat to settle, then let NOVA respond to the newest message.

        Skips messages she's already handled or that another copy of the bot
        already answered. If someone asked her directly and she didn't answer,
        she's asked once more.

        Args:
            channel_id (int): The channel to respond in.
        """
        pause = self.config.get().reading_pause_seconds
        await asyncio.sleep(pause * self.rng.uniform(0.7, 1.3))
        was_away = False
        while True:
            while self.away:
                was_away = True
                await asyncio.sleep(1)
            # From here on, newer messages start a new task instead of cancelling this one.
            if self._waiting.get(channel_id) is asyncio.current_task():
                self._waiting.pop(channel_id)

            async with self.model_lock:
                if self.away:
                    continue  # She left while this was waiting for its turn.
                minutes, self._leaving_for = self._leaving_for, None
                if minutes is not None and await self._leave(minutes):
                    continue  # Whatever she hasn't answered yet has to wait until she's back.
                await self._respond_to_latest(channel_id, was_away)
                return

    async def _respond_to_latest(self, channel_id: int, was_away: bool) -> None:
        """Let NOVA respond to the newest message in a channel. Call it while holding the model lock.

        Args:
            channel_id (int): The channel to respond in.
            was_away (bool): Whether she was away from her phone when the messages came in.
        """
        message = self._latest[channel_id]
        if self._handled.get(channel_id) == message.id:
            return  # Already responded to everything up to this message.
        self._handled[channel_id] = message.id
        asked_by = self._addressed.pop(channel_id, None)
        channel = cast(ChatChannel, message.channel)
        if self.answered_since(channel, message.id):
            log.warning("NOVA already answered in #%s (another copy of the bot?); skipping.", channel)
            return

        if asked_by is None and not self._wants_to_talk(channel, message):
            log.debug("NOVA is only reading along in #%s.", channel)
            # No message to react to and nothing to send with, but she can still save memories.
            await self._respond_with_retries(channel, None, _READING_ALONG + _MEMORY_REMINDER, allow_send=False)
            return

        situation = _situation(message, asked_by, was_afk=was_away)
        ask = asked_by or message  # Who to join in voice, if that's what they want.
        if (
            self._can_join_voice(ask, self.config.get())
            and wants_me_in_voice(ask.content)
            and channel.guild.id not in self.voice_chats.calls
        ):
            message = ask
            situation = (
                f"(It looks like @{ask.author.name} wants you in the voice chat. If they mean you, call join_voice now, "
                'before you send anything, then say something short like "omw".)\n' + situation
            )
        acted = await self._respond_with_retries(channel, message, situation)

        if asked_by is not None and not acted and self.config.get().always_reply_when_addressed:
            log.info("NOVA didn't answer @%s; asking her again.", asked_by.author.name)
            await self._respond_with_retries(
                channel,
                message,
                f"(@{asked_by.author.name} is talking to you directly and waiting for an "
                "answer. Call send_message now with your reply.)",
                reply_only=True,
            )

    def _wants_to_talk(self, channel: ChatChannel, message: discord.Message) -> bool:
        """Decide whether she may say something about messages that don't ping or name her.

        Gemini answers nearly everything it's allowed to, so this is up to chance, like
        a person who doesn't jump in on every message.

        Args:
            channel (ChatChannel): Where the message is.
            message (discord.Message): The newest message.

        Returns:
            bool: False if she should only read along this time.
        """
        if dm_partner(channel) is not None:
            return True
        config = self.config.get()
        if not message.mentions and message.reference is None and wants_me_in_voice(message.content):
            return True  # They may mean her.
        if not self._talking_with(channel, message):
            return self.rng.random() < config.texting_chime_in_chance
        return "?" in message.content or self.rng.random() < config.texting_keep_talking_chance

    def _talking_with(self, channel: ChatChannel, message: discord.Message) -> bool:
        """Check whether a message is probably part of a conversation with her.

        Args:
            channel (ChatChannel): Where the message is.
            message (discord.Message): The newest message.

        Returns:
            bool: True if she just talked, and this is from who she talked to or the only one who answered.
        """
        if message.mentions or message.reference is not None:
            return False  # It's for someone else; pings and replies to her never get here.
        me, author = f"@{my_name_in(channel)}", f"@{message.author.name}"
        history = self.get_history(channel)
        last = next((i for i in range(len(history) - 1, -1, -1) if history[i]["username"] == me), None)
        if last is None or history[last]["time_sent"] < (utc_now() - REPLY_TIME).isoformat(timespec="seconds"):
            return False
        before = _last_from_people(history[:last], me)
        since = {m["username"] for m in history[last + 1 :]}
        return since == {author} or (before is not None and before["username"] == author)

    # ----- Saying bye before she goes ---------------------------------------

    def _conversations(self) -> list[ChatChannel]:
        """Find the text channels and DMs where she's in the middle of a conversation.

        Returns:
            list[ChatChannel]: The channels where both she and someone else talked in the last few minutes.
        """
        since = (utc_now() - CONVERSATION_TIME).isoformat(timespec="seconds")
        found = []
        for message in self._latest.values():
            channel = cast(ChatChannel, message.channel)
            me = f"@{my_name_in(channel)}"
            talked = {m["username"] for m in self.get_history(channel) if m["time_sent"] >= since}
            if me in talked and len(talked) > 1:
                found.append(channel)
        return found

    async def _leave(self, minutes: float) -> bool:
        """Tell the people she's talking with that she'll be away for a bit, then go.

        Call it while holding the model lock.

        Args:
            minutes (float): How long she'll be away.

        Returns:
            bool: False if she couldn't tell anyone, so she stays.
        """
        minutes = max(1, round(minutes))  # So she's really back when she says she is.
        how_long = "about a minute" if minutes == 1 else f"about {minutes} minutes"
        told = await self._say_bye(
            f"You're about to put your phone down for {how_long}. Before you go, tell the people here that you're "
            f"leaving for a bit and that you'll be back in {how_long}, "
            'casually, like "brb like 5 min, gotta eat" (but with the real time).'
        )
        if self.voice_chats is not None:
            heard = await self.voice_chats.say_goodbye(
                f"[You're about to put your phone down for {how_long}. You'll stay in the call, but you won't hear "
                f"anyone until you're back. Tell them you're going and that you'll be back in {how_long}. One short "
                "sentence. They can hear you, so just say it.]"
            )
            told = told or heard
        if told:
            self._go_away(minutes)
        else:
            log.info("NOVA couldn't tell anyone she's leaving, so she's staying.")
        return told

    async def _say_bye(self, going: str, skip: Optional[int] = None) -> bool:
        """Say in every text conversation she's in that she's going. Call it while holding the model lock.

        Args:
            going (str): Where she's going, for how long, and what to say.
            skip (Optional[int]): A channel ID where she already said it.

        Returns:
            bool: True if she said it anywhere.
        """
        told = False
        for channel in self._conversations():
            if channel.id == skip:
                continue
            latest = self._latest[channel.id]
            asked_by = self._addressed.get(channel.id)
            new = self._handled.get(channel.id) != latest.id
            answer = ""
            if new and asked_by is not None:
                answer = f" @{asked_by.author.name} is talking to you, so answer them in the same message."
            elif new:
                answer = f" If @{latest.author.name}'s last message is for you, answer it in the same message."
            situation = f"({going} Say it with send_message.{answer})" + _VOICE_REMINDER
            if await self._respond_with_retries(channel, latest if new else None, situation, reply_only=True):
                told = True
                self._handled[channel.id] = latest.id
                if self._addressed.get(channel.id) is asked_by:
                    self._addressed.pop(channel.id, None)
        return told

    def start_going_to_bed(self, channel_id: int, actions: list[str]) -> None:
        """Go to sleep once she's done with what she's doing now, and has said goodnight.

        Args:
            channel_id (int): Where she decided to go to sleep.
            actions (list[str]): What she's doing there; with a "message" in it, she already said goodnight there.
        """
        if self._going_to_bed is not None and not self._going_to_bed.done():
            return

        async def go() -> None:
            """Go to bed, logging any error instead of raising it."""
            try:
                await self._go_to_bed(lambda: channel_id if "message" in actions else None)
            except Exception as error:
                log.exception("NOVA had trouble going to sleep: %r", error)

        self._going_to_bed = asyncio.create_task(go())

    async def _go_to_bed(self, said_in: Callable[[], Optional[int]] = lambda: None) -> None:
        """Say goodnight and until when she'll sleep wherever she's talking with people, then fall asleep.

        Args:
            said_in (Callable[[], Optional[int]]): Returns the ID of the channel where she just said goodnight, if any.
        """
        async with self.model_lock:
            if not self.sleepy():
                return  # It's morning already, she moved her bedtime, or she's asleep.
            until = f" until about {self._wake_time()}" if self.sleep.window else ""
            await self._say_bye(
                f"You're going to sleep now, and you'll be asleep{until}. Say a quick goodnight and tell them when "
                "you'll be up. If you already told them both here tonight, do nothing.",
                skip=said_in(),
            )
            if self.voice_chats is not None:
                await self.voice_chats.say_goodbye(
                    f"[You're going to sleep now{until}, and you'll leave the call right after this. Say goodnight and "
                    "tell them when you'll be up. One short sentence. They can hear you, so just say it.]"
                )
            if self.sleep.go_to_sleep():
                log.info("NOVA went to sleep.")
                self.update_presence()

    def _wake_time(self) -> str:
        """Say when she'll wake up from the night under way.

        Returns:
            str: Like "6:00 AM" ("" if it isn't night).
        """
        return clock(self.sleep.window[1]).split(" ", 1)[1] if self.sleep.window else ""

    def answered_since(self, channel: ChatChannel, message_id: int) -> bool:
        """Check whether a message from NOVA that this copy didn't send came after a message.

        That happens when a second copy of the bot is running with the same token.

        Args:
            channel (ChatChannel): The channel to check.
            message_id (int): The Discord ID of the message being responded to.

        Returns:
            bool: True if another copy of NOVA already replied.
        """
        me = f"@{my_name_in(channel)}"
        return any(
            m["username"] == me and (m.get("id") or 0) > message_id and m.get("id") not in self.sent_ids
            for m in self.get_history(channel)
        )

    # ----- Every minute: sleep, status, follow-ups, dreams, quiet channels --

    async def tick(self, channels: list[discord.TextChannel]) -> None:
        """Do NOVA's regular jobs. Call once a minute.

        Handles bedtime, waking up, good mornings, her Discord status,
        follow-ups, dreams, and starting conversations in quiet channels
        (every 5 minutes), then saves her state for the dashboard.

        Args:
            channels (list[discord.TextChannel]): Every server text channel she's in.
        """
        config = self.config.get()
        now = datetime.now()
        if self.sleep.overdue(now, config.sleep_force_after_minutes) and self._sleep_window(config, now) is not None:
            log.info("NOVA stayed up too long, so she's going to sleep now.")
            await self._go_to_bed()
            now = datetime.now()
        self._update_sleep(config, now)
        self._update_status(config, now)

        if self.sleep.reminder_due(now, config.sleep_reminder_minutes) and not self._waiting and not self.away:
            await self._bedtime_reminder(now)
        if self._good_morning_at and now >= self._good_morning_at:
            self._good_morning_at = None
            if self.sleep.state == SleepState.AWAKE:
                await self._say_good_morning(channels)
        if config.follow_ups_enabled and self.sleep.state == SleepState.AWAKE and not self.away:
            await self._send_follow_up(config, now)
        if config.dreams_enabled:
            self.dreams.maybe_start(config, now)

        self._ticks += 1
        if self._ticks % 5 == 0 and self.sleep.state == SleepState.AWAKE and not self.away:
            await self.check_quiet_channels(channels)

        if channels:
            self._my_name = channels[0].guild.me.name
        self._write_status(config)

    def _update_sleep(self, config: Config, now: datetime) -> None:
        """Move NOVA between awake and asleep, and react to the change.

        Args:
            config (Config): The current settings.
            now (datetime): The current local time.
        """
        window = self._sleep_window(config, now)
        event = self.sleep.update(now, window, config.sleep_force_after_minutes, config.sleep_stay_awake_minutes)
        if event is None:
            return
        log.info(_SLEEP_EVENTS[event])
        if event == "woke_up":
            self.status.clear()  # Pick a fresh morning status.
            if self.rng.random() < config.sleep_good_morning_chance:
                snooze = self.rng.uniform(0, max(0.0, config.sleep_snooze_minutes_max))
                self._good_morning_at = now + timedelta(minutes=snooze)
        if event in ("asleep_on_start", "fell_asleep", "dozed_off", "woke_up"):
            self.update_presence()

    def _update_status(self, config: Config, now: datetime) -> None:
        """Change what her Discord status says she's doing every so often.

        Args:
            config (Config): The current settings.
            now (datetime): The current local time.
        """
        if not config.status_enabled:
            if self.status.text is not None:
                self.status.clear()
                self.update_presence()
            return
        if self.sleep.state == SleepState.ASLEEP or not self.status.due(now):
            return
        old = self.status.text
        new = self.status.pick(now, config.status_options, config.status_change_minutes_min, config.status_change_minutes_max)
        if new != old:
            self.update_presence()

    def _write_status(self, config: Config) -> None:
        """Save NOVA's current state for the dashboard (dashboard.py).

        Args:
            config (Config): The current settings.
        """
        now = datetime.now()
        mood: Optional[str] = None
        energy: Optional[int] = None
        if config.mood_enabled:
            mood, energy = self.mood.current(now, self.hours_to_bedtime(config, now), self.sleepy())
        window = self.sleep.window
        asleep = self.sleep.state == SleepState.ASLEEP
        status = {
            "updated": now.isoformat(timespec="seconds"),
            "started": self._started.isoformat(timespec="seconds"),
            "username": self._my_name,
            "state": self.sleep.state.value,
            "bedtime": window[0].isoformat(timespec="minutes") if window else None,
            "wake_up": window[1].isoformat(timespec="minutes") if window else None,
            "mood": mood,
            "energy": energy,
            "discord_status": "💤 sleeping" if asleep else self.status.text,
            "model": self._model_name,
            "connection": f"Gemini Live · {self._client.api_host}" if self._client else None,
            "can_see_images": self._model_can_see,
            "dreaming": self.dreams.running,
            "thinking": self.model_lock.locked(),
            "afk_in": int(self.away),
            "away_until": self._away_until.isoformat(timespec="seconds") if self._away_until and self.away else None,
        }
        try:
            save_json(STATUS_PATH, status)
        except OSError as error:
            log.warning("Couldn't write %s: %s", STATUS_PATH.name, error)

    def _sleep_window(self, config: Config, now: datetime) -> Optional[tuple[datetime, datetime]]:
        """Return the night `now` falls in, using config.yaml plus NOVA's own changes.

        Args:
            config (Config): The current settings.
            now (datetime): The current local time.

        Returns:
            Optional[tuple[datetime, datetime]]: (bedtime, wake-up time), or None if
            it isn't night time or sleep is turned off.
        """
        if not config.sleep_enabled:
            return None
        base = config.sleep_times()
        return sleep_window(lambda day: self.sleep_plan.night_for(day, base), now)

    def hours_to_bedtime(self, config: Config, now: datetime) -> Optional[float]:
        """Return the hours until her next bedtime, if it's within the next 4 hours.

        Args:
            config (Config): The current settings.
            now (datetime): The current local time.

        Returns:
            Optional[float]: Hours until bedtime (0 if it's already night), or None
            if bedtime is further away or sleep is turned off.
        """
        if not config.sleep_enabled:
            return None
        if self.sleep.state != SleepState.AWAKE:
            return 0.0
        for minutes in range(0, 4 * 60 + 1, 15):
            if self._sleep_window(config, now + timedelta(minutes=minutes)) is not None:
                return minutes / 60
        return None

    def sleepy(self) -> bool:
        """Check whether it's past her bedtime or she was woken up.

        Returns:
            bool: True if she's in the bedtime or woken state.
        """
        return self.sleep.state in (SleepState.BEDTIME, SleepState.WOKEN)

    def typing_speed_factor(self) -> float:
        """Return how much faster (>1) or slower (<1) than normal she types, from her mood.

        Returns:
            float: The typing speed factor (1.0 if moods are turned off).
        """
        config = self.config.get()
        if not config.mood_enabled:
            return 1.0
        now = datetime.now()
        return self.mood.typing_speed(now, self.hours_to_bedtime(config, now), self.sleepy())

    def update_presence(self) -> None:
        """Show NOVA as sleeping, or awake with her current status, without waiting for it."""
        set_presence = self.set_presence
        if set_presence is None:
            return
        asleep = self.sleep.state == SleepState.ASLEEP
        status = None if asleep else self.status.current

        async def update() -> None:
            """Set her Discord presence, printing any error instead of raising it."""
            try:
                await set_presence(asleep, status)
            except Exception as error:
                log.warning("Couldn't update NOVA's Discord status: %r", error)

        asyncio.create_task(update())

    # ----- Follow-ups, bedtime, good morning --------------------------------

    async def _send_follow_up(self, config: Config, now: datetime) -> None:
        """Ask someone about something she planned to follow up on, if one is due.

        Args:
            config (Config): The current settings.
            now (datetime): The current local time.
        """
        self._follow_up_times = [t for t in self._follow_up_times if now - t < timedelta(days=1)]
        if len(self._follow_up_times) >= config.follow_ups_max_per_day:
            return
        item = self.follow_ups.pop_due(now)
        if item is None:
            return
        channel = await self._follow_up_channel(item)
        if channel is None:
            log.warning("Couldn't find where to follow up with @%s; dropped it.", item["username"])
            return
        if not config.may_message_in(channel):
            log.info("NOVA doesn't post in #%s, so she dropped her follow-up with @%s.", channel, item["username"])
            return
        if channel.id in self._waiting:
            self.follow_ups.items.append(item)  # Busy chat; try again next minute.
            return

        log.info("NOVA is following up with @%s about: %s", item["username"], item["about"])
        self._follow_up_times.append(now)
        async with self.model_lock:
            await self._respond_with_retries(
                channel,
                None,
                f"(Earlier you planned to check in with @{item['username']} about: "
                f"{item['about']}. If it still makes sense, ask them about it now with "
                "send_message, casually, like a friend who remembered. Mention them with "
                f"@{item['username']} unless you're in a DM with them. If it doesn't fit "
                "anymore (it was already talked about, or it's awkward), do nothing.)",
            )

    async def _follow_up_channel(self, item: dict) -> Optional[ChatChannel]:
        """Find where to ask a follow-up: its channel, or a DM with the person.

        Args:
            item (dict): The follow-up (see FollowUps.add).

        Returns:
            Optional[ChatChannel]: The channel, or None if it can't be found.
        """
        if self.resolve_channel is None:
            return None
        user_id = item.get("user_id")
        if item.get("dm_with") and not user_id:
            user_id = self.user_ids.get(item["dm_with"].lower())
        channel_id = None if item.get("dm_with") and user_id else item.get("channel_id")
        try:
            return await self.resolve_channel(channel_id, user_id)
        except Exception as error:
            log.warning("Couldn't find where to follow up with @%s: %r", item["username"], error)
            return None

    async def _bedtime_reminder(self, now: datetime) -> None:
        """Remind NOVA it's bedtime in the channel she was last talking in.

        If nobody's been talking to her, she just goes to bed. Only the first
        reminder of the night lets her post (to say goodnight).

        Args:
            now (datetime): The current local time.
        """
        self.sleep.mark_reminded(now)
        channel = self._last_channel
        if channel is None or not self.config.get().may_message_in(channel):
            # Nobody's been talking to her (where she may answer), so she just goes to bed.
            await self._go_to_bed()
            return

        first = self.sleep.reminders == 1
        time_now = now.strftime("%H:%M")
        if first:
            situation = (
                f"(It's {time_now}, your bedtime. If people are around you can say a quick "
                f"goodnight and that you'll be up around {self._wake_time()}, then call go_to_sleep. "
                "If you're in the middle of something, you can stay up a little longer.)"
            )
        else:
            situation = (
                f"(It's {time_now} and you should really be asleep by now. Call go_to_sleep "
                "unless you're in the middle of a conversation.)"
            )
        async with self.model_lock:
            # Only the first reminder can post, so she doesn't say goodnight repeatedly.
            await self._respond_with_retries(channel, None, situation, allow_send=first)

    async def _say_good_morning(self, channels: list[discord.TextChannel]) -> None:
        """Say good morning in whichever channel has been most active lately.

        Args:
            channels (list[discord.TextChannel]): Every server text channel she's in.
        """
        channel = self._most_active_channel(channels)
        if channel is None:
            return
        log.info("NOVA is saying good morning in #%s", channel)
        async with self.model_lock:
            await self._respond_with_retries(
                channel,
                None,
                "(You just woke up. Say good morning here, short and natural, the way "
                "you would to friends. You can mention something from your memories or "
                "from the chat if it fits. Don't make it a big announcement.)",
            )

    def _most_active_channel(self, channels: list[discord.TextChannel]) -> Optional[discord.TextChannel]:
        """Return the channel with the most messages from people recently.

        Looks at the last 12 hours, or the last week if it's been quiet.

        Args:
            channels (list[discord.TextChannel]): The channels to compare.

        Returns:
            Optional[discord.TextChannel]: The busiest channel she can post in, or
            None if nobody has talked in any of them.
        """
        now = utc_now()
        channels = [channel for channel in channels if self.config.get().may_message_in(channel)]
        for hours in (12, 24 * 7):
            since = (now - timedelta(hours=hours)).isoformat(timespec="seconds")
            best, best_count = None, 0
            for channel in channels:
                if not channel.permissions_for(channel.guild.me).send_messages:
                    continue
                me = f"@{channel.guild.me.name}"
                count = sum(1 for m in self.get_history(channel) if m["time_sent"] >= since and m["username"] != me)
                if count > best_count:
                    best, best_count = channel, count
            if best is not None:
                return best
        return None

    async def speak_up(self, channel: ChatChannel, situation: str) -> bool:
        """Let NOVA say something that isn't an answer to a message.

        Args:
            channel (ChatChannel): Where to say it.
            situation (str): What's going on, for the last line of her prompt.

        Returns:
            bool: True if she said something.
        """
        async with self.model_lock:
            return await self._respond_with_retries(channel, None, situation + _VOICE_REMINDER)

    # ----- Quiet channels -------------------------------------------------

    async def check_quiet_channels(self, channels: Iterable[discord.TextChannel]) -> None:
        """Break the ice in channels that have gone quiet, by bringing up something new.

        Called every few minutes by tick(). Each silence gets at most one try.

        Args:
            channels (Iterable[discord.TextChannel]): The channels to check.
        """
        config = self.config.get()
        if not config.idle_enabled:
            return

        now = utc_now()
        self._silence_posts = [t for t in self._silence_posts if now - t < timedelta(days=1)]

        for channel in channels:
            if len(self._silence_posts) >= config.idle_max_per_day or self.sleep.state != SleepState.AWAKE:
                return
            silence = self._quiet_for(channel, config, now)
            if silence is None:
                continue

            said = _last_from_people(self.get_history(channel), f"@{channel.guild.me.name}")
            self._silence_tried[channel.id] = said["time_sent"] if said else ""
            minutes = silence.total_seconds() / 60
            quiet_text = f"{minutes / 60:.0f} hours" if minutes >= 90 else f"{minutes:.0f} minutes"
            log.info("#%s has been quiet for %s; NOVA is breaking the ice.", channel, quiet_text)

            async with self.model_lock:
                acted = await self._respond_with_retries(
                    channel,
                    None,
                    f"(Nobody has said anything here for about {quiet_text}. Break the ice: use "
                    "send_message to bring up something new, not what the chat was just about. "
                    "Pick something specific people here would want to answer: a hot take, a "
                    "would-you-rather, a random thought, something from a game or your day, or "
                    "something from your memories you haven't brought up yet. Don't mention that "
                    'the chat is quiet, and don\'t send generic openers like "hey guys" or "what\'s '
                    'up". Only do nothing if the last messages were about something serious or sad, '
                    "where a random topic would be rude.)" + _VOICE_REMINDER,
                )
            if acted:
                self._silence_posts.append(utc_now())

    def _quiet_for(self, channel: discord.TextChannel, config: Config, now: datetime) -> Optional[timedelta]:
        """Return how long a channel has been quiet, if NOVA may break the silence now.

        Each silence gets its own random wait, so it doesn't feel scheduled.

        Args:
            channel (discord.TextChannel): The channel.
            config (Config): The current settings.
            now (datetime): The current UTC time (timezone-naive).

        Returns:
            Optional[timedelta]: How long it's been quiet, or None if she shouldn't
            speak there now.
        """
        history = self.get_history(channel)
        if not self._may_break_silence(channel, config, history, now):
            return None
        last = history[-1]
        said = _last_from_people(history, f"@{channel.guild.me.name}")
        if said is None:
            return None
        try:
            silence = now - datetime.fromisoformat(last["time_sent"])
            since_people = now - datetime.fromisoformat(said["time_sent"])
        except ValueError:
            return None
        if since_people > timedelta(days=config.idle_active_within_days):
            return None  # Dead channel; don't revive it.

        # Pick a random wait for each new silence so it doesn't feel scheduled.
        started, wait_minutes = self._silence_wait.get(channel.id, (None, 0.0))
        if started != last["time_sent"]:
            low, high = sorted((config.idle_quiet_minutes_min, config.idle_quiet_minutes_max))
            wait_minutes = self.rng.uniform(low, high)
            self._silence_wait[channel.id] = (last["time_sent"], wait_minutes)
        return silence if silence >= timedelta(minutes=wait_minutes) else None

    def _may_break_silence(self, channel: discord.TextChannel, config: Config, history: list[dict], now: datetime) -> bool:
        """Check the channel rules for starting a conversation (not the timing).

        Args:
            channel (discord.TextChannel): The channel.
            config (Config): The current settings.
            history (list[dict]): The channel's stored messages, oldest first.
            now (datetime): The current UTC time (timezone-naive).

        Returns:
            bool: True if she's allowed to start a conversation there.
        """
        if config.idle_channels and channel.name not in config.idle_channels:
            return False
        if not config.may_message_in(channel):
            return False
        if channel.id in self._waiting or not channel.permissions_for(channel.guild.me).send_messages:
            return False
        my_name = f"@{channel.guild.me.name}"
        said = _last_from_people(history, my_name)
        # Only try once until a person talks again, so she never talks to herself.
        if said is None or self._silence_tried.get(channel.id) == said["time_sent"]:
            return False
        # If she had the last word before a restart, that may have been her trying already.
        if history[-1]["username"] == my_name and history[-1].get("id") not in self.sent_ids:
            return False
        if config.idle_channels:
            return True
        # Otherwise only channels NOVA has been chatting in recently.
        week_ago = (now - timedelta(days=7)).isoformat(timespec="seconds")
        return any(m["username"] == my_name and m["time_sent"] >= week_ago for m in history)

    # ----- Running the model ----------------------------------------------

    async def _respond_with_retries(
        self,
        channel: ChatChannel,
        message: Optional[discord.Message],
        situation: str,
        allow_send: bool = True,
        reply_only: bool = False,
    ) -> bool:
        """Run the model, retrying if anything goes wrong.

        Args:
            channel (ChatChannel): Where NOVA may speak.
            message (Optional[discord.Message]): The message being responded to, or
                None when NOVA is starting a conversation herself.
            situation (str): Last line of the prompt, telling the model what's going on.
            allow_send (bool): Whether the model may post a message this time.
            reply_only (bool): Only offer send_message, so the model has to reply.

        Returns:
            bool: True if NOVA sent a message or reacted.
        """
        config = self.config.get()
        if not config.may_message_in(channel):  # Everything she posts in text goes through here.
            log.info("NOVA doesn't post in #%s (never_message_in in config.yaml).", channel)
            return False
        max_attempts = max(1, config.max_attempts)
        for attempt in range(1, max_attempts + 1):
            actions: list[str] = []  # Things people can see: messages, reactions, GIFs.
            try:
                return await self._respond_once(channel, message, situation, actions, config, allow_send, reply_only)
            except Exception as error:
                log.warning("AI error in #%s (attempt %d/%d): %r", channel, attempt, max_attempts, error, exc_info=True)
                if actions:
                    # It already said or reacted something; retrying would repeat it.
                    log.info("NOVA already responded, so not retrying.")
                    return True
                if attempt == max_attempts:
                    log.error("Giving up on this message in #%s after %d attempts.", channel, max_attempts)
                    return False
                delays = config.retry_delays_seconds
                delay = delays[min(attempt, len(delays)) - 1]
                log.info("Retrying in %ss...", delay)
                # The connection or model may be what broke, so start fresh.
                await self.disconnect()
                await asyncio.sleep(delay)
        return False

    async def _respond_once(
        self,
        channel: ChatChannel,
        message: Optional[discord.Message],
        situation: str,
        actions: list[str],
        config: Config,
        allow_send: bool,
        reply_only: bool,
    ) -> bool:
        """Run the model once.

        Args:
            channel (ChatChannel): Where NOVA may speak.
            message (Optional[discord.Message]): The message being responded to, or None.
            situation (str): Last line of the prompt, telling the model what's going on.
            actions (list[str]): Filled with what she does ("message", "reaction", "gif").
            config (Config): The current settings.
            allow_send (bool): Whether the model may post a message this time.
            reply_only (bool): Only offer send_message.

        Returns:
            bool: True if NOVA did something people can see.

        Raises:
            TimeoutError: If the model takes longer than generation_timeout_seconds.
        """
        model = await self.get_model(config)
        images_note = IMAGES_VISIBLE_NOTE if self._model_can_see else IMAGES_HIDDEN_NOTE
        gif_note = f"\n{GIF_NOTE}" if gifs_available(config) else ""
        chat = GeminiChat(f"{self.persona(config)}\n\n{TOOL_INSTRUCTIONS}\n\n{images_note}{gif_note}")
        history = self.get_history(channel)[-config.history_length :]
        image_numbers, image_handles = await self._prepare_images(history, config, f"@{my_name_in(channel)}")
        chat.add_user_message(self._build_prompt(channel, config, history, image_numbers, situation), images=image_handles)

        chat_tools = ChatTools(self, channel, message, actions, config, history, can_save=not reply_only)
        tools = [chat_tools.send_message] if reply_only else self._make_tools(chat_tools, config, allow_send)

        # Keep what the model wrote, to show in the console if she stays quiet.
        written: list[str] = []

        def keep_text(response: Any) -> None:
            """Keep any text the model writes, to show in the console if she stays quiet.

            Args:
                response (Any): A message from the model.
            """
            if getattr(response, "role", "") == "assistant":
                text = "".join(getattr(part, "text", "") for part in getattr(response, "content", []))
                if text.strip():
                    written.append(text.strip())

        await self.run_model(model, chat, tools, MAX_ROUNDS, config.generation_timeout_seconds, on_message=keep_text)

        if not actions:
            await self._handle_unsent_text(channel, written, chat_tools if allow_send else None, config)
        return bool(actions)

    async def _handle_unsent_text(
        self, channel: ChatChannel, written: list[str], chat_tools: Optional[ChatTools], config: Config
    ) -> None:
        """Deal with a model that didn't use a tool.

        Posts its plain-text reply if that's turned on and it looks like a real
        reply; otherwise logs that she stayed quiet.

        Args:
            channel (ChatChannel): Where she's talking.
            written (list[str]): Everything the model wrote, in order.
            chat_tools (Optional[ChatTools]): Her chat tools, or None if she may not post.
            config (Config): The current settings.
        """
        if not written:
            log.info("NOVA chose not to say anything in #%s", channel)
            return
        answer = final_answer(written[-1])
        if mentions_self(answer, my_name_in(channel)):
            answer = ""  # Text like "[time] @someone: hey NOVA" is the model imagining the chat.
        can_post = chat_tools is not None and self.sleep.state != SleepState.ASLEEP
        if chat_tools is not None and can_post and config.send_plain_text_replies and looks_like_reply(answer):
            # The model wrote its reply instead of using send_message.
            await chat_tools.send_message(content=answer)
            log.info("NOVA wrote her reply as plain text in #%s; posted it for her.", channel)
            return
        shown = (answer or written[-1])[-300:].replace("\n", " ")
        log.info("NOVA chose not to say anything in #%s (she wrote, without sending: %r)", channel, shown)

    def persona(self, config: Config) -> str:
        """Return her system prompt plus her tastes ("about me") from config.yaml.

        Args:
            config (Config): The current settings.

        Returns:
            str: The personality part of the system prompt.
        """
        about_me = config.about_me.strip()
        return config.system_prompt.strip() + (f"\n\nAbout you:\n{about_me}" if about_me else "")

    async def disconnect(self) -> None:
        """Close the AI connection; the next request reconnects."""
        try:
            await self._exit_stack.aclose()
        except Exception:
            pass  # A broken connection can fail to close; it's discarded anyway.
        self._exit_stack = AsyncExitStack()
        self._client = None

    async def run_model(
        self, model: Any, chat: Any, tools: list[Callable], rounds: int, timeout: float, **kwargs: Any
    ) -> None:
        """Let the model reply and use tools, and stop it properly if NOVA gives up.

        If the reply times out, fails, or is cancelled (e.g. she's woken from a
        dream or the bot is stopping), the connection is closed, so the next reply
        starts with a fresh one.

        Args:
            model (Any): The model, from get_model.
            chat (Any): The chat to continue, a ``GeminiChat``.
            tools (list[Callable]): The tools the model may call.
            rounds (int): The most times to ask the model to respond.
            timeout (float): Seconds before giving up.
            **kwargs (Any): Passed to ``model.act`` (e.g. on_message).

        Raises:
            TimeoutError: If the model takes longer than `timeout`.
        """
        started = time.monotonic()
        log.debug("Asking %s (%d tools, up to %d rounds)", getattr(model, "identifier", "the model"), len(tools), rounds)
        try:
            await asyncio.wait_for(model.act(chat, tools, max_prediction_rounds=rounds, **kwargs), timeout=timeout)
            log.info("The model finished in %.1fs", time.monotonic() - started)
        except BaseException as error:
            log.debug("The model stopped after %.1fs: %r", time.monotonic() - started, error)
            await asyncio.shield(self.disconnect())
            if isinstance(error, asyncio.TimeoutError):
                raise TimeoutError(f"generation took longer than {timeout:.0f}s") from None
            raise

    async def get_model(self, config: Optional[Config] = None) -> Any:
        """Get the model to use right now, picking up model changes in config.yaml.

        Args:
            config (Optional[Config]): The current settings, or None to read them.

        Returns:
            Any: The model (a ``GeminiModel``).

        Raises:
            Exception: If Gemini can't be reached or there's no API key.
        """
        config = config or self.config.get()
        if self._client is None:
            self._client = await self._exit_stack.enter_async_context(GeminiClient())
            log.info("Connected to Gemini Live at %s", self._client.api_host)
        model = await self._client.llm.model(config.gemini_model)

        if model.identifier != self._model_name:
            if self._model_name is None:
                log.info("Using Gemini Live model: %s", model.identifier)
            else:
                log.info("Gemini Live model changed: %s -> %s", self._model_name, model.identifier)
            self._model_name = model.identifier
            await self._check_model(model)
        return model

    async def _check_model(self, model: Any) -> None:
        """Find out whether a newly loaded model can see images and use tools.

        Args:
            model (Any): The model.
        """
        try:
            info = await model.get_info()
            self._model_can_see = bool(getattr(info, "vision", False))
            uses_tools = bool(getattr(info, "trained_for_tool_use", True))
        except Exception:
            self._model_can_see, uses_tools = False, True
        log.info("  Can see images: %s", "yes" if self._model_can_see else "no")
        if not uses_tools:
            log.warning("This model isn't trained for tool use, so it may never reply.")

    async def _prepare_images(self, history: list[dict], config: Config, my_username: str) -> tuple[dict[str, int], list]:
        """Get images posted since NOVA's last message ready for the AI.

        Older images aren't attached again, so she doesn't keep talking about
        a picture she's already responded to.

        Args:
            history (list[dict]): The chat log, oldest first.
            config (Config): The current settings (for max_images).
            my_username (str): NOVA's username with @.

        Returns:
            tuple[dict[str, int], list]: A map from image path to its number in the
            prompt ([image 1] is the oldest one attached), and the image handles to attach.
        """
        client = self._client
        if client is None or not self._model_can_see or config.max_images <= 0:
            return {}, []

        numbers: dict[str, int] = {}
        handles = []
        for path in _new_image_paths(history, my_username, config.max_images):
            try:
                handles.append(await client.prepare_image(path))
            except Exception as error:
                log.warning("Couldn't send image %s to Gemini Live: %r", path.name, error)
                continue
            numbers[path.relative_to(PROJECT_DIR).as_posix()] = len(handles)
        return numbers, handles

    def _build_prompt(
        self,
        channel: ChatChannel,
        config: Config,
        history: list[dict],
        image_numbers: dict[str, int],
        situation: str,
    ) -> str:
        """Put memories, people notes and the recent conversation into one prompt.

        Args:
            channel (ChatChannel): Where she's talking.
            config (Config): The current settings.
            history (list[dict]): The chat log, oldest first.
            image_numbers (dict[str, int]): Attached image paths mapped to their numbers.
            situation (str): Last line of the prompt, telling the model what's going on.

        Returns:
            str: The prompt.
        """
        dm_with = dm_partner(channel)
        my_name = my_name_in(channel)
        local = datetime.now()
        sleep_note = self.sleep.prompt_note()
        people_lines = self._people_lines(config, history, my_name, dm_with, local)
        member_lines = (
            channel_member_lines(channel, config.channel_members_in_prompt) if config.channel_members_enabled else []
        )
        history_lines = [
            format_message(m, my_name, image_numbers, self._model_can_see, number) for number, m in enumerate(history, start=1)
        ]
        return "\n".join(
            [
                *_where(channel, dm_with),
                time_line(local),
                f"Your username: @{my_name}",
                *self._about_you(config, local),
                *self._chess_lines(dm_with),
                "",
                "Your memories:",
                *self._memory_lines(config, dm_with),
                "",
                *(["People in this chat you know:", *people_lines, ""] if people_lines else []),
                *([*member_lines, ""] if member_lines else []),
                "Chat log, oldest first (times in your time zone):",
                *(history_lines or ["(no messages)"]),
                "",
                *([sleep_note, ""] if sleep_note else []),
                situation,
            ]
        )

    # ----- Voice chats ------------------------------------------------------

    def voice_prompt(self, channel: Any, members: list[Any]) -> str:
        """Put everything NOVA should know in a voice chat into one system prompt.

        Args:
            channel (Any): The voice channel.
            members (list[Any]): The people in it.

        Returns:
            str: The prompt.
        """
        config = self.config.get()
        local = datetime.now()
        names = [member.name for member in members]
        notes = self.people.describe(names, None, local, config.people_in_prompt) if config.people_enabled else []
        sleep_note = self.sleep.prompt_note()
        return "\n".join(
            [
                self.persona(config),
                "",
                VOICE_INSTRUCTIONS,
                "",
                f"Server: {channel.guild.name}",
                f"Voice channel: {channel.name}",
                time_line(local),
                *self._about_you(config, local),
                *self._chess_lines(None),
                "",
                "In the call when you joined:",
                *(f"- {member.display_name} (@{member.name})" for member in members),
                "",
                "Your memories:",
                *self._memory_lines(config, None),
                *(["", "People in this call you know:", *notes] if notes else []),
                *(["", sleep_note] if sleep_note else []),
            ]
        )

    def voice_tools(self, channel: Any, text_channel_id: Optional[int]) -> list[Callable]:
        """Build the tools NOVA can use while she's in a voice chat.

        Args:
            channel (Any): The voice channel.
            text_channel_id (Optional[int]): Where to ask follow-ups she plans, or None to DM people.

        Returns:
            list[Callable]: The tool functions.
        """
        config = self.config.get()
        tools: list[Callable] = MemoryTools(self.memory, None, False).tools(can_delete=False)
        planning = PlanningTools(self.people, self.follow_ups, self.user_ids, text_channel_id, None)
        if config.people_enabled:
            tools.append(planning.note_about_person)
        if config.follow_ups_enabled:
            tools.append(planning.add_follow_up)
        channels = CallChannelTools(channel)
        tools.append(channels.read_channel)
        if config.channel_members_enabled:
            tools.append(channels.check_channel)
        return tools

    def _memory_lines(self, config: Config, dm_with: Optional[str]) -> list[str]:
        """Return memories for the prompt: half her most important ones, then her newest.

        Args:
            config (Config): The current settings (for memories_in_prompt).
            dm_with (Optional[str]): The person she's in a DM with, or None in a server.

        Returns:
            list[str]: One line per memory, or a "(no memories yet)" line.
        """
        memories = [
            m for m in self.memory.fetch_memories(order_by="importance DESC, updated_at DESC") if can_see_memory(m, dm_with)
        ]
        limit = max(0, config.memories_in_prompt)
        top, rest = memories[: (limit + 1) // 2], memories[(limit + 1) // 2 :]
        # Without room for the newest, old important memories would crowd out everything she just saved.
        memories = top + sorted(rest, key=lambda m: m["updated_at"], reverse=True)[: limit - len(top)]
        return [memory_line(m) for m in memories] or ["(no memories yet)"]

    def _about_you(self, config: Config, local: datetime) -> list[str]:
        """Describe her mood and Discord status, for the prompt.

        Args:
            config (Config): The current settings.
            local (datetime): The current local time.

        Returns:
            list[str]: Up to two lines (none if moods and statuses are off).
        """
        lines = []
        if config.mood_enabled:
            lines.append(self.mood.prompt_line(local, self.hours_to_bedtime(config, local), self.sleepy()))
        if self.status.text and self.sleep.state != SleepState.ASLEEP:
            lines.append(f"Your Discord status: {self.status.text} (that's what you're doing right now)")
        return lines

    def _chess_lines(self, dm_with: Optional[str]) -> list[str]:
        """Describe the chess games she's playing, for the prompt.

        Args:
            dm_with (Optional[str]): The person she's in a DM with, or None in a server.

        Returns:
            list[str]: The lines (none if she isn't playing).
        """
        return self.chess_games.prompt_lines(dm_with) if self.chess_games is not None else []

    def _people_lines(
        self, config: Config, history: list[dict], my_name: str, dm_with: Optional[str], local: datetime
    ) -> list[str]:
        """Return what she knows about the people in the chat, for the prompt.

        Args:
            config (Config): The current settings.
            history (list[dict]): The chat log, oldest first.
            my_name (str): NOVA's username, without @.
            dm_with (Optional[str]): The person she's in a DM with, or None in a server.
            local (datetime): The current local time.

        Returns:
            list[str]: One line per person, most recent speakers first.
        """
        if not config.people_enabled:
            return []
        people = people_in(reversed(history), my_name)  # Most recent speakers first.
        return self.people.describe(people, dm_with, local, config.people_in_prompt)

    def _make_tools(self, chat_tools: ChatTools, config: Config, allow_send: bool) -> list[Callable]:
        """Build the tools the model can use in a channel.

        Args:
            chat_tools (ChatTools): Her chat tools for this response.
            config (Config): The current settings (which features are on).
            allow_send (bool): Whether she may post a message.

        Returns:
            list[Callable]: The tool functions.
        """
        channel = chat_tools.channel
        dm_with = dm_partner(channel)
        tools: list[Callable] = []
        if allow_send:
            tools.append(chat_tools.send_message)
            if gifs_available(config):
                tools.append(chat_tools.send_gif)
        if chat_tools.message is not None:
            tools.append(chat_tools.react)

        tools += MemoryTools(self.memory, dm_with, config.dm_memories_private).tools(can_delete=False)
        planning = PlanningTools(self.people, self.follow_ups, self.user_ids, channel.id, dm_with)
        if config.people_enabled:
            tools.append(planning.note_about_person)
        if config.follow_ups_enabled:
            tools.append(planning.add_follow_up)
        if config.channel_members_enabled and dm_with is None:
            tools.append(ChannelTools(channel).check_channel)
        if chat_tools.message is not None and self._can_join_voice(chat_tools.message, config):
            tools.append(VoiceTools(self.voice_chats, cast(discord.Message, chat_tools.message)).join_voice)

        sleep_tools = SleepTools(self, config, chat_tools)
        if config.sleep_enabled and config.sleep_can_change_schedule:
            tools += [sleep_tools.check_sleep_schedule, sleep_tools.change_sleep_schedule]
        if self.sleepy():
            tools.append(sleep_tools.go_to_sleep)
        return tools + StatusTools(self, config).tools()


def _last_from_people(history: list[dict], my_username: str) -> Optional[dict]:
    """Return the newest message that isn't NOVA's own.

    Args:
        history (list[dict]): The chat log, oldest first.
        my_username (str): NOVA's username with @.

    Returns:
        Optional[dict]: The message, or None if there isn't one.
    """
    return next((m for m in reversed(history) if m["username"] != my_username), None)


def gifs_available(config: Config) -> bool:
    """Check whether NOVA can send GIFs.

    Args:
        config (Config): The current settings.

    Returns:
        bool: True if GIFs are on and a GIPHY_API_KEY is set.
    """
    return config.gifs_enabled and bool(os.environ.get("GIPHY_API_KEY"))


def _situation(message: discord.Message, asked_by: Optional[discord.Message], was_afk: bool) -> str:
    """Return the last line of the prompt, saying what's going on in the chat.

    Args:
        message (discord.Message): The newest message.
        asked_by (Optional[discord.Message]): The newest message aimed at her, if any.
        was_afk (bool): Whether she was "away from her phone" before seeing the messages.

    Returns:
        str: The situation line.
    """
    if asked_by is not None:
        situation = f"(@{asked_by.author.name} is talking to you. Answer them with send_message.)"
    else:
        situation = (
            f"(The last message is from @{message.author.name}. If you have something "
            "to add, say it with send_message; react for a quick acknowledgement; or "
            "stay quiet if the conversation isn't for you.)"
        )
    if was_afk:
        situation = (
            "(You were away from your phone for a few minutes and just saw these "
            'messages. You can mention it casually if it fits, like "sorry was afk".)\n' + situation
        )
    return situation + _VOICE_REMINDER + _MEMORY_REMINDER


_READING_ALONG = (
    "(You're only reading along right now, and you can't send anything. The chat isn't waiting for you. "
    "Write (quiet) when you're done.)"
)

# Small models drift back to chatbot talk, so her voice is repeated at the very
# end of every prompt, where they pay the most attention.
_VOICE_REMINDER = (
    "\n(If you send something, text like yourself: a friendly 17 year old gamer girl. Short, "
    'kind, lowercase, slang, lazy typos. Never "hope you\'re having a great day", "let me know", '
    "or anything a customer service bot would say. Don't bring up servers, setups or pings unless someone asks.)"
)

# Here for the same reason: without it she answers and forgets to save anything.
_MEMORY_REMINDER = (
    "\n(Whether or not you say something: if there's anything new in the chat you'd want to know later, "
    "save it with save_memory too.)"
)


def _where(channel: ChatChannel, dm_with: Optional[str]) -> list[str]:
    """Return the first lines of the prompt: which server and channel, or which DM.

    Args:
        channel (ChatChannel): Where she's talking.
        dm_with (Optional[str]): The person she's in a DM with, or None in a server.

    Returns:
        list[str]: The lines.
    """
    if dm_with is None:
        guild = getattr(channel, "guild", None)
        return [f"Server: {guild.name if guild else '?'}", f"Channel: #{channel}"]
    return [
        f"Private DM with @{dm_with}",
        "(Only you and them can see this conversation. You can be more personal "
        "here. Don't repeat private things from here in servers.)",
    ]


def _new_image_paths(history: list[dict], my_username: str, limit: int) -> list[Path]:
    """Return image files posted since NOVA's last message.

    Args:
        history (list[dict]): The chat log, oldest first.
        my_username (str): NOVA's username with @.
        limit (int): The most images to return (the newest are kept).

    Returns:
        list[Path]: Existing image files, oldest first.
    """
    since_last_reply = history
    for index in range(len(history) - 1, -1, -1):
        if history[index]["username"] == my_username:
            since_last_reply = history[index + 1 :]
            break

    paths: list[Path] = []
    for stored in reversed(since_last_reply):  # Newest first, so the latest images fit.
        for image in reversed(stored.get("images") or []):
            path = PROJECT_DIR / image.get("path", "")
            if path.is_file() and path not in paths:
                paths.append(path)
    return list(reversed(paths[:limit]))
