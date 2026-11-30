"""NOVA's sleep schedule: when she should be asleep, and whether she is."""

import json
from datetime import date, datetime, time, timedelta
from enum import Enum
from pathlib import Path
from typing import Callable, Optional, Union

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

WEEKNIGHTS = ("sunday", "monday", "tuesday", "wednesday", "thursday")
WEEKENDS = ("friday", "saturday")

# {day: (bedtime, wake-up time)} for the night that starts on that day.
Schedule = dict[str, tuple[time, time]]
# Looks up the (bedtime, wake-up time) for the night starting on a date, or None.
NightLookup = Callable[[date], Optional[tuple[time, time]]]


def parse_clock(value) -> time:
    """Read a 24-hour time like "06:00" or "23:30".

    YAML turns unquoted times like 06:00 into minutes (360), so that's accepted too.
    """
    if isinstance(value, int):
        hours, minutes = divmod(value, 60)
    else:
        try:
            hours, minutes = (int(part) for part in str(value).strip().split(":"))
        except ValueError:
            raise ValueError(f'time should look like "23:30", got {value!r}') from None
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise ValueError(f"time should be between 00:00 and 23:59, got {value!r}")
    return time(hours, minutes)


def night_times(day: date, night: tuple[time, time]) -> tuple[datetime, datetime]:
    """The actual bedtime and wake-up datetimes for the night starting on `day`.

    Bedtimes before noon count as after midnight, so friday = ("00:00", "09:00")
    means midnight at the end of Friday until 9am Saturday.
    """
    bed, wake = night
    bedtime = datetime.combine(day, bed)
    if bed < time(12):
        bedtime += timedelta(days=1)
    return bedtime, datetime.combine(day + timedelta(days=1), wake)


def sleep_window(nights, now: datetime) -> Optional[tuple[datetime, datetime]]:
    """Return (bedtime, wake-up time) if `now` is during a scheduled night, else None.

    `nights` is a Schedule dict, or a function giving the night for a date.
    """
    lookup = nights if callable(nights) else (lambda day: nights.get(DAYS[day.weekday()]))
    for days_back in (1, 0):
        day = (now - timedelta(days=days_back)).date()
        night = lookup(day)
        if night is None:
            continue
        bedtime, wake_time = night_times(day, night)
        if bedtime <= now < wake_time:
            return bedtime, wake_time
    return None


def tonight(now: datetime, window: Optional[tuple[datetime, datetime]]) -> date:
    """The date "tonight" refers to: the night under way, or the one starting today."""
    if window is not None:
        bedtime = window[0]
        return bedtime.date() - timedelta(days=1 if bedtime.time() < time(12) else 0)
    if now.time() < time(5):
        return now.date() - timedelta(days=1)
    return now.date()


def _parse_change(bedtime: str, wake_up: str) -> Union[str, None, list[str]]:
    """Read a schedule change: "default", None (no bedtime), or [bedtime, wake-up]."""
    if bedtime == "default" or wake_up == "default":
        return "default"
    if bedtime in ("none", "no", "skip", "off"):
        return None
    bed, wake = parse_clock(bedtime), parse_clock(wake_up)  # Raises ValueError.
    return [bed.strftime("%H:%M"), wake.strftime("%H:%M")]


class SleepPlan:
    """NOVA's own changes to her sleep schedule, saved to a JSON file.

    Changes either replace a weekday's night every week, or a single date's
    night ("tonight"). Anything not changed uses the schedule in config.yaml.
    """

    def __init__(self, path: Path):
        """Load NOVA's schedule changes from `path` (a JSON file), if it exists."""
        self.path = Path(path)
        self.nights: dict[str, Optional[list[str]]] = {}
        self.dates: dict[str, Optional[list[str]]] = {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.nights = dict(data.get("nights", {}))
            self.dates = dict(data.get("dates", {}))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as error:
            print(f"Couldn't read {self.path.name}, ignoring NOVA's schedule changes: {error}")

    def night_for(self, day: date, base: Schedule) -> Optional[tuple[time, time]]:
        """The (bedtime, wake-up time) for the night starting on `day`, or None."""
        for overrides, key in ((self.dates, day.isoformat()), (self.nights, DAYS[day.weekday()])):
            if key in overrides:
                times = overrides[key]
                return None if times is None else (parse_clock(times[0]), parse_clock(times[1]))
        return base.get(DAYS[day.weekday()])

    def change(
        self,
        nights: str,
        bedtime: str,
        wake_up: str,
        now: datetime,
        window: Optional[tuple[datetime, datetime]],
    ) -> str:
        """Change the schedule. Returns a sentence describing what changed.

        nights: "tonight", a day ("friday"), "weeknights", "weekends" or "every night".
        bedtime/wake_up: "HH:MM", or bedtime "none" to not sleep, or both
        "default" to go back to the normal schedule.
        """
        which = nights.strip().lower()
        times = _parse_change(bedtime.strip().lower(), wake_up.strip().lower())
        target, keys = self._targets(which, now, window)

        for key in keys:
            if isinstance(times, str):  # "default"
                target.pop(key, None)
            else:
                target[key] = times
        self._forget_old_dates(now)
        self._save()

        if times == "default":
            return f"{which} is back to your normal schedule."
        if times is None:
            return f"No bedtime for {which}."
        return f"{which}: bedtime {times[0]}, wake up {times[1]}."

    def _targets(
        self, which: str, now: datetime, window: Optional[tuple[datetime, datetime]]
    ) -> tuple[dict[str, Optional[list[str]]], list[str]]:
        """Which overrides to change for `which`: (dates or nights, keys)."""
        if which == "tonight":
            return self.dates, [tonight(now, window).isoformat()]
        if which in DAYS:
            return self.nights, [which]
        for names, days in (
            (("weeknights", "weekdays"), WEEKNIGHTS),
            (("weekends", "weekend"), WEEKENDS),
            (("every night", "everyday", "every day", "all"), DAYS),
        ):
            if which in names:
                return self.nights, list(days)
        raise ValueError("nights should be tonight, a day like friday, weeknights, weekends or every night")

    def describe(self, base: Schedule, now: datetime, window: Optional[tuple[datetime, datetime]]) -> str:
        """The schedule for the coming week, for NOVA to read."""
        lines = []
        first_night = tonight(now, window)
        for offset in range(7):
            day = first_night + timedelta(days=offset)
            night = self.night_for(day, base)
            label = "tonight" if offset == 0 else f"{DAYS[day.weekday()]} night"
            if night is None:
                lines.append(f"{label}: no bedtime")
            else:
                bed, wake = night_times(day, night)
                lines.append(f"{label}: bed {bed:%H:%M}, wake {wake:%H:%M}")
        return "\n".join(lines)

    def _forget_old_dates(self, now: datetime) -> None:
        cutoff = (now.date() - timedelta(days=2)).isoformat()
        self.dates = {d: t for d, t in self.dates.items() if d >= cutoff}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"nights": self.nights, "dates": self.dates}, indent=4), encoding="utf-8")


class SleepState(Enum):
    """Where NOVA is in her sleep cycle."""

    AWAKE = "awake"
    BEDTIME = "bedtime"  # Should be asleep, but hasn't gone to sleep yet.
    ASLEEP = "asleep"
    WOKEN = "woken"  # Woken up by a ping during the night.


class SleepCycle:
    """Tracks whether NOVA is awake, and moves her between states."""

    def __init__(self) -> None:
        """Start awake; the first update() moves her to the right state."""
        self.state = SleepState.AWAKE
        self.window: Optional[tuple[datetime, datetime]] = None
        self.bedtime_since: Optional[datetime] = None
        self.last_reminder: Optional[datetime] = None
        self.reminders = 0
        self.last_activity: Optional[datetime] = None
        self._started = False

    def update(
        self,
        now: datetime,
        window: Optional[tuple[datetime, datetime]],
        force_after_minutes: float,
        stay_awake_minutes: float,
    ) -> Optional[str]:
        """Move to the right state for `now`.

        Returns what happened, if anything: "asleep_on_start", "bedtime", "bedtime_moved", "fell_asleep",
        "dozed_off", or "woke_up".
        """
        first_update = not self._started
        self._started = True
        if window is None:
            return self._night_over(now) if self.state != SleepState.AWAKE else None

        self.window = window
        if self.state == SleepState.AWAKE:
            return self._night_starts(now, first_update)
        if self.state == SleepState.BEDTIME:
            if self.bedtime_since and now - self.bedtime_since >= timedelta(minutes=force_after_minutes):
                self.state = SleepState.ASLEEP
                return "fell_asleep"
        elif self.state == SleepState.WOKEN:
            quiet_since = self.last_activity or now
            if now - quiet_since >= timedelta(minutes=stay_awake_minutes):
                self.state = SleepState.ASLEEP
                return "dozed_off"
        return None

    def _night_over(self, now: datetime) -> str:
        """The sleep window ended: back to awake. Returns "woke_up" or "bedtime_moved"."""
        previous = self.window
        slept = self.state in (SleepState.ASLEEP, SleepState.WOKEN)
        self.state = SleepState.AWAKE
        self.window = None
        self.bedtime_since = self.last_reminder = None
        self.reminders = 0
        # Only a real morning counts as waking up. If the night ended early
        # because she moved her bedtime, she just stays up.
        if slept and previous is not None and now >= previous[1]:
            return "woke_up"
        return "bedtime_moved"

    def _night_starts(self, now: datetime, first_update: bool) -> str:
        """The sleep window started: bedtime (or asleep, if the bot just started)."""
        if first_update:  # Bot started in the middle of the night.
            self.state = SleepState.ASLEEP
            return "asleep_on_start"
        self.state = SleepState.BEDTIME
        self.bedtime_since = now
        self.last_reminder = None
        self.reminders = 0
        return "bedtime"

    def on_message(self, now: datetime, pinged: bool) -> str:
        """Note a message from someone. Returns "ignore", "woken" or "ok"."""
        if self.state == SleepState.ASLEEP:
            if not pinged:
                return "ignore"
            self.state = SleepState.WOKEN
            self.last_activity = now
            return "woken"
        self.last_activity = now
        return "ok"

    def reminder_due(self, now: datetime, every_minutes: float) -> bool:
        """Whether it's time to remind her to go to sleep again."""
        if self.state != SleepState.BEDTIME:
            return False
        if self.last_reminder is None:
            return True
        return now - self.last_reminder >= timedelta(minutes=every_minutes)

    def mark_reminded(self, now: datetime) -> None:
        """Note that NOVA was just reminded it's bedtime."""
        self.last_reminder = now
        self.reminders += 1

    def go_to_sleep(self) -> bool:
        """She decided to sleep. Returns False if it's not night time."""
        if self.state in (SleepState.BEDTIME, SleepState.WOKEN):
            self.state = SleepState.ASLEEP
            return True
        return False

    def prompt_note(self) -> str:
        """A line for the prompt describing how awake she is, or "" when awake."""
        if self.state == SleepState.BEDTIME and self.window:
            bedtime = self.window[0].strftime("%H:%M")
            return (
                f"It's past your bedtime ({bedtime}) and you're getting sleepy. Wrap up "
                "naturally: say goodnight if you're talking with people, then call go_to_sleep."
            )
        if self.state == SleepState.WOKEN:
            return (
                "You were asleep, but someone pinged you and woke you up. You're a bit "
                "groggy. You can chat; you'll drift back to sleep once things go quiet, "
                "or call go_to_sleep when you're done."
            )
        return ""
