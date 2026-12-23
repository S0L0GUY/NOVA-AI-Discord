"""NOVA's mood and energy through the day, and her Discord status."""

import random
from datetime import datetime, timedelta
from typing import NamedTuple, Optional

# Moods she drifts between on a normal day, with how likely each is.
EVERYDAY_MOODS = {"chill": 4, "happy": 3, "bored": 2}

# How each mood changes the way she texts.
MOOD_HINTS = {
    "chill": "relaxed and easygoing",
    "happy": "in a good mood, a bit more playful than usual",
    "bored": "kind of bored, happy for something to do",
    "tired": "tired: shorter messages, less energy, maybe a yawn",
    "grumpy": "a little grumpy because someone woke you up; short but not mean",
    "hyped": "hyped and chatty because the chat's been fun",
}
# Multiplies how fast she types.
TYPING_SPEED = {"tired": 0.75, "grumpy": 0.9, "hyped": 1.15}
# Multiplies the chance she's away from her phone for a bit.
AFK_CHANCE = {"bored": 1.5, "tired": 1.3, "hyped": 0.4, "grumpy": 0.5}

# Energy (0-100) by hour of the day, before bedtime and randomness.
_ENERGY_BY_HOUR = [
    20,
    15,
    10,
    10,
    10,
    15,
    30,
    40,
    50,
    60,
    70,
    75,
    75,
    70,
    65,
    70,
    75,
    75,
    70,
    65,
    60,
    55,
    45,
    35,
]


class Mood:
    """Tracks NOVA's mood. Call the on_* methods as things happen."""

    def __init__(self, rng: Optional[random.Random] = None):
        """Start in a chill mood.

        Args:
            rng (Optional[random.Random]): Random number generator; pass a seeded one
                to make the randomness repeatable in tests.
        """
        self.rng = rng or random.Random()
        self._everyday = "chill"
        self._everyday_until: Optional[datetime] = None
        self._special: Optional[str] = None  # "grumpy" or "hyped", for a while.
        self._special_until: Optional[datetime] = None
        self._chats: list[datetime] = []  # When people talked to her.
        self._jitter = 0.0
        self._jitter_until: Optional[datetime] = None
        self.last_chat: Optional[datetime] = None

    def on_woken(self, now: datetime) -> None:
        """Note that someone woke her up at night, which makes her grumpy for a while.

        Args:
            now (datetime): The current local time.
        """
        self._set_special("grumpy", now, minutes=45)

    def on_chat(self, now: datetime, addressed: bool) -> None:
        """Note that someone sent a message she can see.

        Lots of messages aimed at her in a short time make her hyped.

        Args:
            now (datetime): The current local time.
            addressed (bool): Whether the message was aimed at her.
        """
        self.last_chat = now
        if not addressed:
            return
        self._chats = [t for t in self._chats if now - t < timedelta(minutes=30)] + [now]
        if len(self._chats) >= 5 and self._special != "grumpy":
            self._set_special("hyped", now, minutes=60)

    def current(self, now: datetime, hours_to_bedtime: Optional[float], sleepy: bool) -> tuple[str, int]:
        """Return her mood and energy right now.

        Args:
            now (datetime): The current local time.
            hours_to_bedtime (Optional[float]): Hours until bedtime, if it's within a few hours.
            sleepy (bool): Whether it's past her bedtime or she was woken up.

        Returns:
            tuple[str, int]: The mood name (e.g. "chill") and energy from 0 to 100.
        """
        energy = self._energy(now, hours_to_bedtime, sleepy)
        if self._special and self._special_until and now < self._special_until:
            return self._special, energy
        self._special = None
        if energy < 35:
            return "tired", energy
        if self._everyday_until is None or now >= self._everyday_until:
            weights = dict(EVERYDAY_MOODS)
            if self.last_chat is None or now - self.last_chat > timedelta(hours=3):
                weights["bored"] += 3  # Nobody's been around.
            self._everyday = self.rng.choices(list(weights), list(weights.values()))[0]
            self._everyday_until = now + timedelta(hours=self.rng.uniform(1, 3))
        return self._everyday, energy

    def prompt_line(self, now: datetime, hours_to_bedtime: Optional[float], sleepy: bool) -> str:
        """Describe her mood and energy for the prompt.

        Args:
            now (datetime): The current local time.
            hours_to_bedtime (Optional[float]): Hours until bedtime, if it's within a few hours.
            sleepy (bool): Whether it's past her bedtime or she was woken up.

        Returns:
            str: One line for the prompt.
        """
        mood, energy = self.current(now, hours_to_bedtime, sleepy)
        # Energy as a word, not a number: small models copy numbers into their messages.
        level = "very low" if energy < 25 else "low" if energy < 45 else "normal" if energy < 70 else "high"
        return (
            f"Your mood (private, never say it or describe it): {mood}, {level} energy "
            f"({MOOD_HINTS[mood]}). Only let it show in your tone."
        )

    def typing_speed(self, now: datetime, hours_to_bedtime: Optional[float], sleepy: bool) -> float:
        """Return how much faster (>1) or slower (<1) than normal she types.

        Args:
            now (datetime): The current local time.
            hours_to_bedtime (Optional[float]): Hours until bedtime, if it's within a few hours.
            sleepy (bool): Whether it's past her bedtime or she was woken up.

        Returns:
            float: The typing speed factor for her current mood.
        """
        return TYPING_SPEED.get(self.current(now, hours_to_bedtime, sleepy)[0], 1.0)

    def afk_factor(self, now: datetime, hours_to_bedtime: Optional[float], sleepy: bool) -> float:
        """Return how much more (>1) or less (<1) likely she is to be away from her phone.

        Args:
            now (datetime): The current local time.
            hours_to_bedtime (Optional[float]): Hours until bedtime, if it's within a few hours.
            sleepy (bool): Whether it's past her bedtime or she was woken up.

        Returns:
            float: The factor for her current mood.
        """
        return AFK_CHANCE.get(self.current(now, hours_to_bedtime, sleepy)[0], 1.0)

    def _energy(self, now: datetime, hours_to_bedtime: Optional[float], sleepy: bool) -> int:
        """Work out her energy from the time of day, bedtime and sleepiness.

        A random jitter, changed every hour, keeps it from being too predictable.

        Args:
            now (datetime): The current local time.
            hours_to_bedtime (Optional[float]): Hours until bedtime, if it's within a few hours.
            sleepy (bool): Whether it's past her bedtime or she was woken up.

        Returns:
            int: Energy from 0 to 100.
        """
        if self._jitter_until is None or now >= self._jitter_until:
            self._jitter = self.rng.uniform(-10, 10)
            self._jitter_until = now + timedelta(hours=1)
        hour = now.hour + now.minute / 60
        low, high = _ENERGY_BY_HOUR[int(hour) % 24], _ENERGY_BY_HOUR[(int(hour) + 1) % 24]
        energy = low + (high - low) * (hour % 1) + self._jitter
        if hours_to_bedtime is not None and hours_to_bedtime < 2:
            energy -= 25 * (2 - hours_to_bedtime) / 2  # Winding down before bed.
        if sleepy:
            energy = min(energy, 20)
        return int(max(0, min(100, energy)))

    def _set_special(self, mood: str, now: datetime, minutes: float) -> None:
        """Put her in a special mood ("grumpy" or "hyped") for a while.

        Args:
            mood (str): The mood.
            now (datetime): The current local time.
            minutes (float): How long it lasts.
        """
        self._special = mood
        self._special_until = now + timedelta(minutes=minutes)


# How each kind of status reads. "custom" shows just the text.
STATUS_KINDS = {
    "custom": "",
    "playing": "playing ",
    "listening": "listening to ",
    "watching": "watching ",
    "competing": "competing in ",
}
# The colored dot next to her name.
STATUS_DOTS = ("online", "idle", "dnd")
# Discord's limit for a status.
MAX_STATUS_LENGTH = 128


class Status(NamedTuple):
    """One Discord status, and the hours it can show (wrapping past midnight, e.g. 22 to 2)."""

    text: str
    start: int = 0
    end: int = 24
    kind: str = "custom"
    dot: str = "online"

    @property
    def label(self) -> str:
        """Return the status the way people see it.

        Returns:
            str: e.g. "playing Minecraft", or just the text of a custom status.
        """
        return STATUS_KINDS[self.kind] + self.text


class StatusRotation:
    """Picks a Discord status for what she's "doing", changing every so often."""

    def __init__(self, rng: Optional[random.Random] = None):
        """Start with no status.

        Args:
            rng (Optional[random.Random]): Random number generator; pass a seeded one
                to make the randomness repeatable in tests.
        """
        self.rng = rng or random.Random()
        self.current: Optional[Status] = None
        self._until: Optional[datetime] = None

    @property
    def text(self) -> Optional[str]:
        """Return her current status the way people see it.

        Returns:
            Optional[str]: e.g. "playing Minecraft", or None if she has no status.
        """
        return self.current.label if self.current else None

    def due(self, now: datetime) -> bool:
        """Check whether it's time to pick a new status.

        Args:
            now (datetime): The current local time.

        Returns:
            bool: True if there's no status yet or the current one has run its time.
        """
        return self._until is None or now >= self._until

    def pick(
        self,
        now: datetime,
        options: tuple[Status, ...],
        minutes_min: float,
        minutes_max: float,
    ) -> Optional[str]:
        """Choose a new status that fits the hour (not the same as the last one).

        Args:
            now (datetime): The current local time.
            options (tuple[Status, ...]): The statuses to choose from.
            minutes_min (float): Shortest time to keep the new status.
            minutes_max (float): Longest time to keep the new status.

        Returns:
            Optional[str]: The new status, or None if none fits the hour.
        """
        fitting = [status for status in options if _in_hours(now.hour, status.start, status.end)]
        fresh = [status for status in fitting if status.label != self.text] or fitting
        self.set(self.rng.choice(fresh) if fresh else None, now, minutes_min, minutes_max)
        return self.text

    def set(self, status: Optional[Status], now: datetime, minutes_min: float, minutes_max: float) -> None:
        """Show a status for a random time, after which a new one is picked.

        Args:
            status (Optional[Status]): The status, or None for no status.
            now (datetime): The current local time.
            minutes_min (float): Shortest time to keep it.
            minutes_max (float): Longest time to keep it.
        """
        self.current = status
        low, high = sorted((minutes_min, minutes_max))
        self._until = now + timedelta(minutes=self.rng.uniform(low, high))

    def clear(self) -> None:
        """Forget the current status so a new one is picked next time."""
        self.current = None
        self._until = None


def _in_hours(hour: int, start: int, end: int) -> bool:
    """Check whether an hour is in [start, end), wrapping past midnight if start > end.

    Args:
        hour (int): The hour, 0 to 23.
        start (int): The first hour of the range.
        end (int): The hour the range ends (not included). Equal to start means all day.

    Returns:
        bool: True if the hour is in the range.
    """
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end
