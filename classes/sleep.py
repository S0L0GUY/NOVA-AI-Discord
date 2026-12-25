"""NOVA's sleep schedule: when she should be asleep, and whether she is."""

import json
import logging
from datetime import date, datetime, time, timedelta
from enum import Enum
from pathlib import Path
from typing import Callable, Optional, TypeAlias, Union

log = logging.getLogger(__name__)

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

WEEKNIGHTS = ("sunday", "monday", "tuesday", "wednesday", "thursday")
WEEKENDS = ("friday", "saturday")

# {day: (bedtime, wake-up time)} for the night that starts on that day.
Schedule = dict[str, tuple[time, time]]
# Looks up the (bedtime, wake-up time) for the night starting on a date, or None.
NightLookup: TypeAlias = Callable[[date], Optional[tuple[time, time]]]


def parse_clock(value) -> time:
    """Read a 24-hour time like "06:00" or "23:30".

    YAML turns unquoted times like 06:00 into minutes (360), so that's accepted too.

    Args:
        value (str | int): The time as text, or as minutes after midnight.

    Returns:
        time: The time.

    Raises:
        ValueError: If it isn't a valid time.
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
    """Return the actual bedtime and wake-up time for the night starting on a day.

    Bedtimes before noon count as after midnight, so friday = ("00:00", "09:00")
    means midnight at the end of Friday until 9am Saturday.

    Args:
        day (date): The day the night starts on.
        night (tuple[time, time]): (bedtime, wake-up time) as clock times.

    Returns:
        tuple[datetime, datetime]: The bedtime and wake-up time.
    """
    bed, wake = night
    bedtime = datetime.combine(day, bed)
    if bed < time(12):
        bedtime += timedelta(days=1)
    return bedtime, datetime.combine(day + timedelta(days=1), wake)


def sleep_window(nights: Union[Schedule, NightLookup], now: datetime) -> Optional[tuple[datetime, datetime]]:
    """Return the scheduled night `now` falls in, if any.

    Args:
        nights (Schedule | Callable[[date], Optional[tuple[time, time]]]): A
            Schedule dict, or a function giving the night for a date.
        now (datetime): The current local time.

    Returns:
        Optional[tuple[datetime, datetime]]: (bedtime, wake-up time), or None if
        it isn't night time.
    """
    lookup: NightLookup = nights if callable(nights) else (lambda day: nights.get(DAYS[day.weekday()]))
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
    """Return the date "tonight" refers to: the night under way, or the one starting today.

    Before 5am with no night under way, that's still yesterday's night.

    Args:
        now (datetime): The current local time.
        window (Optional[tuple[datetime, datetime]]): (bedtime, wake-up time) of the night under way, or None.

    Returns:
        date: The day tonight's night starts on.
    """
    if window is not None:
        bedtime = window[0]
        return bedtime.date() - timedelta(days=1 if bedtime.time() < time(12) else 0)
    if now.time() < time(5):
        return now.date() - timedelta(days=1)
    return now.date()


def _parse_change(bedtime: str, wake_up: str) -> Union[str, None, list[str]]:
    """Read a schedule change.

    Args:
        bedtime (str): "HH:MM", "none" (no bedtime) or "default", in lowercase.
        wake_up (str): "HH:MM" or "default", in lowercase.

    Returns:
        Union[str, None, list[str]]: "default" to go back to the normal schedule,
        None for no bedtime, or [bedtime, wake-up time] as "HH:MM".

    Raises:
        ValueError: If a time can't be understood.
    """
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
        """Load NOVA's schedule changes from a JSON file, if it exists.

        Args:
            path (Path): Where her schedule changes are saved.
        """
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
            log.warning("Couldn't read %s, ignoring NOVA's schedule changes: %s", self.path.name, error)

    def night_for(self, day: date, base: Schedule) -> Optional[tuple[time, time]]:
        """Return the night starting on a day, with NOVA's changes applied.

        Changes for that exact date win over changes for that weekday, which win
        over the schedule in config.yaml.

        Args:
            day (date): The day the night starts on.
            base (Schedule): The schedule from config.yaml.

        Returns:
            Optional[tuple[time, time]]: (bedtime, wake-up time), or None for no bedtime.
        """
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
        """Change the schedule and save it.

        Args:
            nights (str): "tonight", a day ("friday"), "weeknights", "weekends" or "every night".
            bedtime (str): "HH:MM", "none" to not sleep, or "default".
            wake_up (str): "HH:MM", or "default" (either one "default" goes back to
                the normal schedule).
            now (datetime): The current local time.
            window (Optional[tuple[datetime, datetime]]): (bedtime, wake-up time) of the night under way, or None.

        Returns:
            str: A sentence describing what changed, for NOVA.

        Raises:
            ValueError: If `nights` or a time can't be understood.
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
        """Work out which overrides to change.

        Args:
            which (str): "tonight", a day, "weeknights", "weekends" or "every night", in lowercase.
            now (datetime): The current local time.
            window (Optional[tuple[datetime, datetime]]): (bedtime, wake-up time) of the night under way, or None.

        Returns:
            tuple[dict[str, Optional[list[str]]], list[str]]: The overrides to change
            (by date or by weekday) and the keys in it.

        Raises:
            ValueError: If `which` isn't one of the options.
        """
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
        """Describe the schedule for the coming week, for NOVA to read.

        Args:
            base (Schedule): The schedule from config.yaml.
            now (datetime): The current local time.
            window (Optional[tuple[datetime, datetime]]): (bedtime, wake-up time) of the night under way, or None.

        Returns:
            str: One line per night, like "friday night: bed 00:00, wake 09:00".
        """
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
        """Drop date-specific changes for nights more than two days ago.

        Args:
            now (datetime): The current local time.
        """
        cutoff = (now.date() - timedelta(days=2)).isoformat()
        self.dates = {d: t for d, t in self.dates.items() if d >= cutoff}

    def _save(self) -> None:
        """Write the schedule changes to their JSON file, creating its folder if needed."""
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
        """Move to the right state for the current time.

        Args:
            now (datetime): The current local time.
            window (Optional[tuple[datetime, datetime]]): (bedtime, wake-up time) of the night under way, or None.
            force_after_minutes (float): How long after bedtime she falls asleep anyway.
            stay_awake_minutes (float): How long she stays up after being woken, once
                the chat goes quiet.

        Returns:
            Optional[str]: What happened, if anything: "asleep_on_start", "bedtime",
            "bedtime_moved", "fell_asleep", "dozed_off" or "woke_up".
        """
        first_update = not self._started
        self._started = True
        if window is None:
            return self._night_over(now) if self.state != SleepState.AWAKE else None

        self.window = window
        if self.state == SleepState.AWAKE:
            return self._night_starts(now, first_update)
        if self.state == SleepState.BEDTIME:
            if self.overdue(now, force_after_minutes):
                self.state = SleepState.ASLEEP
                return "fell_asleep"
        elif self.state == SleepState.WOKEN:
            quiet_since = self.last_activity or now
            if now - quiet_since >= timedelta(minutes=stay_awake_minutes):
                self.state = SleepState.ASLEEP
                return "dozed_off"
        return None

    def _night_over(self, now: datetime) -> str:
        """Go back to awake because the sleep window ended.

        Args:
            now (datetime): The current local time.

        Returns:
            str: "woke_up" after a real night's sleep, or "bedtime_moved" if the night
            ended early because she moved her bedtime.
        """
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
        """Start the night: bedtime, or straight to asleep if the bot just started.

        Args:
            now (datetime): The current local time.
            first_update (bool): Whether this is the first update since the bot started.

        Returns:
            str: "asleep_on_start" or "bedtime".
        """
        if first_update:  # Bot started in the middle of the night.
            self.state = SleepState.ASLEEP
            return "asleep_on_start"
        self.state = SleepState.BEDTIME
        self.bedtime_since = now
        self.last_reminder = None
        self.reminders = 0
        return "bedtime"

    def on_message(self, now: datetime, pinged: bool) -> str:
        """Note a message from someone.

        Args:
            now (datetime): The current local time.
            pinged (bool): Whether the message pings her (which wakes her up).

        Returns:
            str: "ignore" if she's asleep and wasn't pinged, "woken" if it woke her
            up, otherwise "ok".
        """
        if self.state == SleepState.ASLEEP:
            if not pinged:
                return "ignore"
            self.state = SleepState.WOKEN
            self.last_activity = now
            return "woken"
        self.last_activity = now
        return "ok"

    def overdue(self, now: datetime, force_after_minutes: float) -> bool:
        """Check whether she's stayed up so long after bedtime that she has to sleep now.

        Args:
            now (datetime): The current local time.
            force_after_minutes (float): How long after bedtime she falls asleep anyway.

        Returns:
            bool: True if she should go to sleep.
        """
        if self.state != SleepState.BEDTIME or self.bedtime_since is None:
            return False
        return now - self.bedtime_since >= timedelta(minutes=force_after_minutes)

    def reminder_due(self, now: datetime, every_minutes: float) -> bool:
        """Check whether it's time to remind her to go to sleep again.

        Args:
            now (datetime): The current local time.
            every_minutes (float): Minutes between reminders.

        Returns:
            bool: True if it's bedtime and a reminder is due.
        """
        if self.state != SleepState.BEDTIME:
            return False
        if self.last_reminder is None:
            return True
        return now - self.last_reminder >= timedelta(minutes=every_minutes)

    def mark_reminded(self, now: datetime) -> None:
        """Note that NOVA was just reminded it's bedtime.

        Args:
            now (datetime): The current local time.
        """
        self.last_reminder = now
        self.reminders += 1

    def go_to_sleep(self) -> bool:
        """Fall asleep because she decided to.

        Returns:
            bool: True if she fell asleep, False if it isn't night time.
        """
        if self.state in (SleepState.BEDTIME, SleepState.WOKEN):
            self.state = SleepState.ASLEEP
            return True
        return False

    def prompt_note(self) -> str:
        """Describe how awake she is, for the prompt.

        Returns:
            str: A line about being sleepy or just woken up, or "" when awake.
        """
        if self.state == SleepState.BEDTIME and self.window:
            bedtime = self.window[0].strftime("%H:%M")
            return (
                f"It's past your bedtime ({bedtime}) and you're getting sleepy. Wrap up "
                "naturally: if you're talking with people, say goodnight and when you'll be up "
                f"({self.window[1]:%H:%M}), then call go_to_sleep."
            )
        if self.state == SleepState.WOKEN:
            return (
                "You were asleep, but someone pinged you and woke you up. You're a bit "
                "groggy. You can chat; you'll drift back to sleep once things go quiet, "
                "or call go_to_sleep when you're done."
            )
        return ""
