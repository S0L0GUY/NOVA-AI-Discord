"""NOVA's mood and energy through the day, and her Discord status."""

import random
from datetime import datetime, timedelta
from typing import Optional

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
        """Start in a chill mood. `rng` makes the randomness repeatable in tests."""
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
        """Someone woke her up at night."""
        self._set_special("grumpy", now, minutes=45)

    def on_chat(self, now: datetime, addressed: bool) -> None:
        """Someone sent a message she can see."""
        self.last_chat = now
        if not addressed:
            return
        self._chats = [t for t in self._chats if now - t < timedelta(minutes=30)] + [now]
        if len(self._chats) >= 5 and self._special != "grumpy":
            self._set_special("hyped", now, minutes=60)

    def current(self, now: datetime, hours_to_bedtime: Optional[float], sleepy: bool) -> tuple[str, int]:
        """Her mood name and energy (0-100) right now.

        hours_to_bedtime: how long until bedtime, if it's within a few hours.
        sleepy: it's past her bedtime or she was woken up.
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
        """Describe her mood and energy for the prompt."""
        mood, energy = self.current(now, hours_to_bedtime, sleepy)
        return (
            f"Your mood: {mood}, energy {energy}/100 ({MOOD_HINTS[mood]}). Let it show a "
            "little in how you write, but don't announce it."
        )

    def typing_speed(self, now: datetime, hours_to_bedtime: Optional[float], sleepy: bool) -> float:
        """Return how much faster (>1) or slower (<1) than normal she types."""
        return TYPING_SPEED.get(self.current(now, hours_to_bedtime, sleepy)[0], 1.0)

    def afk_factor(self, now: datetime, hours_to_bedtime: Optional[float], sleepy: bool) -> float:
        """Return how much more (>1) or less (<1) likely she is to be away from her phone."""
        return AFK_CHANCE.get(self.current(now, hours_to_bedtime, sleepy)[0], 1.0)

    def _energy(self, now: datetime, hours_to_bedtime: Optional[float], sleepy: bool) -> int:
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
        self._special = mood
        self._special_until = now + timedelta(minutes=minutes)


class StatusRotation:
    """Picks a Discord status for what she's "doing", changing every so often."""

    def __init__(self, rng: Optional[random.Random] = None):
        """Start with no status. `rng` makes the randomness repeatable in tests."""
        self.rng = rng or random.Random()
        self.text: Optional[str] = None
        self._until: Optional[datetime] = None

    def due(self, now: datetime) -> bool:
        """Whether it's time to pick a new status."""
        return self._until is None or now >= self._until

    def pick(
        self,
        now: datetime,
        options: tuple[tuple[str, int, int], ...],
        minutes_min: float,
        minutes_max: float,
    ) -> Optional[str]:
        """Choose a new status that fits the hour (not the same as the last one)."""
        fitting = [text for text, start, end in options if _in_hours(now.hour, start, end)]
        fresh = [text for text in fitting if text != self.text] or fitting
        self.text = self.rng.choice(fresh) if fresh else None
        low, high = sorted((minutes_min, minutes_max))
        self._until = now + timedelta(minutes=self.rng.uniform(low, high))
        return self.text

    def clear(self) -> None:
        """Forget the current status so a new one is picked next time."""
        self.text = None
        self._until = None


def _in_hours(hour: int, start: int, end: int) -> bool:
    """Whether `hour` is in [start, end), wrapping past midnight if start > end."""
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end
