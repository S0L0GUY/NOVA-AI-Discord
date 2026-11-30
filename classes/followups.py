"""Things NOVA wants to ask people about later ("how did the test go?")."""

import json
import re
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Optional

from classes.sleep import DAYS

# When only a day is given, she asks around this time.
DEFAULT_TIME = time(17, 0)
# Follow-ups that are this late (e.g. she was asleep for days) are dropped.
TOO_LATE = timedelta(days=2)


class FollowUps:
    """Saved follow-ups, each with who, what, when and where to ask."""

    def __init__(self, path: Path):
        """Load saved follow-ups from `path` (a JSON file), if it exists."""
        self.path = Path(path)
        self.items: list[dict] = []
        try:
            self.items = list(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as error:
            print(f"Couldn't read {self.path.name}, starting with no follow-ups: {error}")

    def add(
        self,
        username: str,
        about: str,
        due: datetime,
        channel_id: Optional[int],
        dm_with: Optional[str],
        user_id: Optional[int],
        now: datetime,
    ) -> str:
        """Save a follow-up. Returns a short result for NOVA."""
        username = username.strip().lstrip("@")
        about = about.strip()
        if not username or not about:
            return "Not saved: give a username and what to ask about."
        for item in self.items:
            if item["username"].lower() == username.lower() and item["about"].lower() == about.lower():
                return "You already planned to ask them about that."
        self.items.append(
            {
                "username": username,
                "about": about,
                "due": due.isoformat(timespec="minutes"),
                "channel_id": channel_id,
                "dm_with": dm_with,
                "user_id": user_id,
                "created": now.isoformat(timespec="seconds"),
            }
        )
        self._save()
        return f"Okay, you'll ask @{username} about it around {due:%A %H:%M}."

    def pop_due(self, now: datetime) -> Optional[dict]:
        """Remove and return the oldest follow-up that's due, dropping ones far too late."""
        due_items = []
        for item in list(self.items):
            try:
                due = datetime.fromisoformat(item["due"])
            except (KeyError, ValueError):
                self.items.remove(item)
                continue
            if now - due > TOO_LATE:
                self.items.remove(item)
            elif due <= now:
                due_items.append((due, item))
        if not due_items:
            self._save()
            return None
        due_items.sort(key=lambda pair: pair[0])
        item = due_items[0][1]
        self.items.remove(item)
        self._save()
        return item

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.items, indent=4, ensure_ascii=False), encoding="utf-8")


def parse_when(text: str, now: datetime) -> datetime:
    """Turn "tomorrow", "friday", "in 3 days", "2026-12-04 18:00" etc. into a time.

    Raises:
        ValueError: with a hint, if it can't be understood or is in the past.
    """
    value, clock = _split_clock(text.strip().lower())
    result = _relative(value, clock, now)
    if result is None:
        result = _named_day(value, clock, now) or _exact_date(value, clock)
        if clock is not None:
            result = datetime.combine(result.date(), clock)
    if result <= now:
        raise ValueError("that time has already passed; pick a time in the future")
    return result


def _split_clock(value: str) -> tuple[str, Optional[time]]:
    """Separate a trailing "18:00" (or "at 18:00") from the rest."""
    match = re.search(r"(\d{1,2}):(\d{2})$", value)
    if not match:
        return value, None
    clock = time(int(match.group(1)) % 24, int(match.group(2)) % 60)
    return value[: match.start()].strip().removesuffix(" at").strip(), clock


def _relative(value: str, clock: Optional[time], now: datetime) -> Optional[datetime]:
    """Read "in 3 days", "in an hour" etc., or return None."""
    relative = re.fullmatch(r"in (\d+|an?|one) (minute|hour|day|week)s?", value)
    if not relative:
        return None
    amount = 1 if relative.group(1) in ("a", "an", "one") else int(relative.group(1))
    unit = relative.group(2)
    result = now + timedelta(**{unit + "s": amount})
    if unit in ("day", "week"):
        result = datetime.combine(result.date(), clock or DEFAULT_TIME)
    return result


def _named_day(value: str, clock: Optional[time], now: datetime) -> Optional[datetime]:
    """Read "today", "tonight", "tomorrow", "friday", a bare "18:00", etc., or return None."""
    if value in ("today", "later", "later today"):
        if clock is not None:
            return datetime.combine(now.date(), clock)
        later = datetime.combine(now.date(), DEFAULT_TIME)
        return later if later > now + timedelta(hours=1) else now + timedelta(hours=3)
    simple = {
        "tonight": datetime.combine(now.date(), time(20, 0)),
        "tomorrow": datetime.combine(now.date() + timedelta(days=1), DEFAULT_TIME),
    }
    day_name = value.removeprefix("next ").removeprefix("on ")
    if day_name in DAYS:
        ahead = (DAYS.index(day_name) - now.weekday()) % 7 or 7
        simple[value] = datetime.combine(now.date() + timedelta(days=ahead), DEFAULT_TIME)
    if value in simple:
        return simple[value]
    if value == "" and clock is not None:
        result = datetime.combine(now.date(), clock)
        return result if result > now else result + timedelta(days=1)
    return None


def _exact_date(value: str, clock: Optional[time]) -> datetime:
    """Read "2026-12-04" or "2026-12-04T18:00"."""
    try:
        parsed = datetime.fromisoformat(value.replace(" ", "T") if "T" not in value else value)
    except ValueError:
        raise ValueError('when should be like "tomorrow", "friday", "in 3 days", "tonight" or "2026-12-04 18:00"') from None
    if len(value) <= 10 and clock is None:  # Just a date.
        parsed = datetime.combine(parsed.date(), DEFAULT_TIME)
    return parsed
