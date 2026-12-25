"""Decides whose voice NOVA hears when, in a voice chat with several people.

Gemini Live only listens to one stream of sound, so two people talking at once
would reach it as a jumble with no names. TurnTaker lines people up instead:
everything someone says is passed on in one piece, with their name in front.
Whoever talked over them comes right after. Once everybody has been quiet for a
moment, NOVA gets her turn.
"""

from collections import deque
from dataclasses import dataclass, field
from typing import Union

from classes.voice_audio import HEARD_RATE, loudness

BYTES_PER_SECOND = HEARD_RATE * 2

# Sound quieter than this (of 32767) counts as silence.
QUIET = 120
# How long someone has to talk before it counts, so a cough or a click doesn't.
SPEECH_SECONDS = 0.12
# Longer while NOVA is talking, so "mhm" or a laugh doesn't cut her off.
INTERRUPT_SECONDS = 0.45
# A pause this long means someone is done for now, and the next person is up.
PAUSE_SECONDS = 0.35
# Sound can arrive this late without there being a pause.
LATE_SECONDS = 0.1
# If others are waiting, someone who keeps going is paused after this long.
LONG_TURN_SECONDS = 12
# People who never stop talking are passed on in parts of this length.
MAX_OPEN_SECONDS = 60
# How much to keep of someone waiting for their turn, and from just before they spoke up.
MAX_WAITING_SECONDS = 20
LEAD_IN_SECONDS = 0.3


@dataclass
class Start:
    """People started talking (NOVA should stop if she's speaking)."""


@dataclass
class Speaker:
    """The sound after this is from this person."""

    user_id: int


@dataclass
class Sound:
    """Some 16 kHz mono sound."""

    pcm: bytes


@dataclass
class End:
    """Everyone's quiet, so it's NOVA's turn. Lists who spoke, in order."""

    speakers: list[int]


Step = Union[Start, Speaker, Sound, End]


@dataclass
class _Voice:
    """What one person has said that hasn't been passed on yet."""

    pcm: bytearray = field(default_factory=bytearray)
    talked: float = 0.0  # Seconds of actual talking since they started.
    last_heard: float = 0.0


class TurnTaker:
    """Lines up everyone's voices. Feed it sound, and call step() many times a second."""

    def __init__(self, pause_seconds: float = 0.8):
        """Start with nobody talking.

        Args:
            pause_seconds (float): How long everyone has to be quiet before it's NOVA's turn.
        """
        self.pause_seconds = pause_seconds
        self._voices: dict[int, _Voice] = {}
        self._line: deque[int] = deque()  # Who's waiting for their turn.
        self._talking: int | None = None  # Whose voice is being passed on.
        self._talking_since = 0.0
        self._open = False  # Between a Start and its End.
        self._open_since = 0.0
        self._last_step = 0.0
        self._last_heard = 0.0
        self._last_sound = 0.0
        self._speakers: list[int] = []  # Who has spoken since the Start, in order.

    @property
    def open(self) -> bool:
        """Whether people are talking right now.

        Returns:
            bool: True between a Start and its End.
        """
        return self._open

    @property
    def speaker(self) -> int | None:
        """Who talked last since people started talking.

        Returns:
            int | None: Their ID, or None if nobody is talking.
        """
        return self._speakers[-1] if self._speakers else None

    @property
    def last_heard(self) -> float:
        """When someone was last heard talking.

        Returns:
            float: The time in seconds.
        """
        return self._last_heard

    @property
    def waiting(self) -> bool:
        """Whether someone has said something that hasn't been passed on yet.

        Returns:
            bool: True if they have.
        """
        return bool(self._line) or any(voice.talked >= SPEECH_SECONDS - 0.001 for voice in self._voices.values())

    def hear(self, user_id: int, pcm: bytes, now: float) -> None:
        """Take in some of a person's voice.

        Args:
            user_id (int): Who it is.
            pcm (bytes): 16 kHz mono sound.
            now (float): The time in seconds.
        """
        voice = self._voices.setdefault(user_id, _Voice())
        voice.pcm += pcm
        if loudness(pcm) >= QUIET:
            voice.talked += len(pcm) / BYTES_PER_SECOND
            voice.last_heard = now
        keep = MAX_WAITING_SECONDS if voice.talked else LEAD_IN_SECONDS
        extra = len(voice.pcm) - int(keep * HEARD_RATE) * 2
        if extra > 0:
            del voice.pcm[:extra]

    def forget(self, user_id: int) -> None:
        """Drop someone who left, with anything they said that wasn't passed on yet.

        Args:
            user_id (int): Who left.
        """
        self._voices.pop(user_id, None)
        if user_id in self._line:
            self._line.remove(user_id)
        if self._talking == user_id:
            self._talking = None

    def start_over(self) -> None:
        """Forget the current turn, but keep listening (for when the connection to Gemini broke)."""
        if self._talking is not None:
            self._line.appendleft(self._talking)
        self._talking = None
        self._open = False
        self._speakers = []

    def step(self, now: float, nova_talking: bool = False) -> list[Step]:
        """Work out what to pass on now.

        Args:
            now (float): The time in seconds.
            nova_talking (bool): Whether NOVA is speaking, so people have to mean it to interrupt.

        Returns:
            list[Step]: What to send to Gemini, in order.
        """
        elapsed = min(max(now - self._last_step, 0.0), 0.2)
        self._last_step = now
        self._line_up(now, nova_talking and not self._open)
        steps: list[Step] = []
        self._finish_speaker(now, steps)
        if self._talking is None and self._line:
            self._next_speaker(now, steps)
        if self._talking is not None:
            voice = self._voices[self._talking]
            self._last_heard = max(self._last_heard, voice.last_heard)
            if voice.pcm:
                steps.append(Sound(bytes(voice.pcm)))
                voice.pcm.clear()
                self._last_sound = now
                return steps + self._end_if_due(now)
        if self._open and now - self._last_sound > LATE_SECONDS:
            # Discord sends nothing while people are quiet; keep their pauses natural.
            steps.append(Sound(b"\0" * (int(elapsed * HEARD_RATE) * 2)))
        return steps + self._end_if_due(now)

    def _line_up(self, now: float, interrupting: bool) -> None:
        """Put everyone who really started talking in line, and ignore short noises.

        Args:
            now (float): The time in seconds.
            interrupting (bool): Whether NOVA is speaking.
        """
        needed = INTERRUPT_SECONDS if interrupting else SPEECH_SECONDS
        for user_id, voice in self._voices.items():
            if user_id == self._talking or user_id in self._line or not voice.talked:
                continue
            if voice.talked >= needed - 0.001:
                self._line.append(user_id)
            elif now - voice.last_heard > PAUSE_SECONDS:
                self._voices[user_id] = _Voice()

    def _finish_speaker(self, now: float, steps: list[Step]) -> None:
        """Move on from the current speaker if they paused, or have kept others waiting long enough.

        Args:
            now (float): The time in seconds.
            steps (list[Step]): Where the last of their sound goes.
        """
        if self._talking is None:
            return
        voice = self._voices[self._talking]
        paused = now - voice.last_heard > PAUSE_SECONDS
        too_long = bool(self._line) and now - self._talking_since > LONG_TURN_SECONDS
        if not paused and not too_long:
            return
        if voice.pcm:
            steps.append(Sound(bytes(voice.pcm)))
        self._last_heard = max(self._last_heard, voice.last_heard)
        self._voices[self._talking] = _Voice()
        self._talking = None

    def _next_speaker(self, now: float, steps: list[Step]) -> None:
        """Give the next person in line their turn.

        Args:
            now (float): The time in seconds.
            steps (list[Step]): Where the start and their name go.
        """
        user_id = self._line.popleft()
        if not self._open:
            self._open, self._open_since = True, now
            self._speakers = []
            steps.append(Start())
        self._talking, self._talking_since = user_id, now
        if not self._speakers or self._speakers[-1] != user_id:
            self._speakers.append(user_id)
            steps.append(Speaker(user_id))

    def _end_if_due(self, now: float) -> list[Step]:
        """Hand the turn to NOVA if everyone has been quiet for long enough.

        Args:
            now (float): The time in seconds.

        Returns:
            list[Step]: An End, or nothing.
        """
        if not self._open:
            return []
        someone_busy = bool(self._line) or any(voice.talked for voice in self._voices.values())
        quiet = not someone_busy and now - self._last_heard >= self.pause_seconds
        if not quiet and now - self._open_since < MAX_OPEN_SECONDS:
            return []
        speakers = self._speakers
        if self._talking is not None:  # Still going, so they get a new Start straight away.
            self._line.appendleft(self._talking)
            self._talking = None
        self._open, self._speakers = False, []
        return [End(speakers)]
