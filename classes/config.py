"""Loads config.yaml and reloads it automatically when the file changes."""

from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Optional

import yaml

from classes.sleep import DAYS, parse_clock

# Friday and Saturday nights: midnight to 9am. Other nights: midnight to 6am.
DEFAULT_SLEEP_SCHEDULE = tuple((day, "00:00", "09:00" if day in ("friday", "saturday") else "06:00") for day in DAYS)

# (status, from hour, until hour). Hours wrap past midnight, e.g. 22 to 2.
DEFAULT_STATUSES = (
    ("☕ waking up", 6, 10),
    ("🎧 listening to music", 0, 24),
    ("📚 doing homework 😩", 13, 19),
    ("🍜 getting food", 11, 14),
    ("🎮 playing minecraft", 14, 24),
    ("📺 watching youtube", 18, 24),
    ("🥱 so tired", 22, 2),
)

# config.yaml sections whose settings are named <prefix><setting> in Config.
SECTIONS = {
    "idle_chat": "idle_",
    "sleep": "sleep_",
    "mood": "mood_",
    "status": "status_",
    "texting": "texting_",
    "people": "people_",
    "dreams": "dreams_",
    "follow_ups": "follow_ups_",
    "gifs": "gifs_",
}


@dataclass(frozen=True)
class Config:  # pylint: disable=too-many-instance-attributes  # One field per setting in config.yaml.
    """Settings from config.yaml. Missing settings use these defaults."""

    lm_studio_host: Optional[str] = None
    lm_studio_model: Optional[str] = None
    system_prompt: str = "You are NOVA, a member of this Discord server."
    about_me: str = ""
    history_length: int = 30
    memories_in_prompt: int = 20
    messages_per_channel: int = 100
    max_images: int = 3
    always_reply_when_addressed: bool = True
    send_plain_text_replies: bool = True
    dm_memories_private: bool = True
    reading_pause_seconds: float = 3.0
    typing_chars_per_second: float = 18.0
    max_typing_seconds: float = 8.0
    generation_timeout_seconds: float = 120.0
    max_attempts: int = 3
    retry_delays_seconds: tuple[float, ...] = (3.0, 10.0)
    idle_enabled: bool = True
    idle_quiet_minutes_min: float = 120.0
    idle_quiet_minutes_max: float = 360.0
    idle_active_within_days: float = 3.0
    idle_channels: tuple[str, ...] = ()
    idle_max_per_day: int = 3
    sleep_enabled: bool = True
    sleep_can_change_schedule: bool = True
    # (day, bedtime, wake-up time) for each night that has a bedtime.
    sleep_schedule: tuple[tuple[str, str, str], ...] = DEFAULT_SLEEP_SCHEDULE
    sleep_reminder_minutes: float = 20.0
    sleep_force_after_minutes: float = 90.0
    sleep_stay_awake_minutes: float = 15.0
    sleep_good_morning_chance: float = 0.5
    sleep_snooze_minutes_max: float = 30.0
    mood_enabled: bool = True
    status_enabled: bool = True
    status_change_minutes_min: float = 45.0
    status_change_minutes_max: float = 150.0
    status_options: tuple[tuple[str, int, int], ...] = DEFAULT_STATUSES
    texting_split_messages: bool = True
    texting_split_chance: float = 0.3
    texting_typo_chance: float = 0.04
    texting_afk_chance: float = 0.08
    texting_afk_minutes_min: float = 1.0
    texting_afk_minutes_max: float = 6.0
    people_enabled: bool = True
    people_in_prompt: int = 8
    dreams_enabled: bool = True
    dreams_after_minutes: float = 20.0
    dreams_max_messages: int = 150
    dreams_timeout_seconds: float = 300.0
    follow_ups_enabled: bool = True
    follow_ups_max_per_day: int = 3
    gifs_enabled: bool = True
    gifs_rating: str = "pg-13"
    gifs_max_per_hour: int = 3

    def sleep_times(self) -> dict:
        """Return the sleep schedule as {day: (bedtime, wake-up time)}."""
        return {day: (parse_clock(bed), parse_clock(wake)) for day, bed, wake in self.sleep_schedule}


def parse_config(data: dict) -> Config:
    """Turn the contents of config.yaml into a Config, checking the types."""
    if not isinstance(data, dict):
        raise ValueError("config.yaml should contain settings like 'key: value'")

    lm_studio = data.get("lm_studio") or {}
    data = _flatten_sections(data)
    values: dict[str, Any] = {
        # Empty strings mean "automatic".
        "lm_studio_host": str(lm_studio.get("host") or "").strip() or None,
        "lm_studio_model": str(lm_studio.get("model") or "").strip() or None,
    }
    if "sleep_schedule" in data:
        values["sleep_schedule"] = _parse_sleep_schedule(data["sleep_schedule"])
    if "status_options" in data:
        values["status_options"] = _parse_statuses(data["status_options"])

    defaults = Config()
    for field in fields(Config):
        if field.name not in values and field.name in data:
            values[field.name] = _coerce(field.name, getattr(defaults, field.name), data[field.name])

    if not str(values.get("system_prompt", defaults.system_prompt)).strip():
        raise ValueError("'system_prompt' in config.yaml is empty")
    return Config(**values)


def _flatten_sections(data: dict) -> dict:
    """Rename settings in sections like "sleep:" to sleep_<setting>, as in Config."""
    data = dict(data)
    for section, prefix in SECTIONS.items():
        content = data.pop(section, None) or {}
        if not isinstance(content, dict):
            raise ValueError(f"'{section}' in config.yaml should contain settings like 'key: value'")
        for key, value in content.items():
            data[prefix + key] = value
    return data


def _coerce(name: str, default: Any, value: Any) -> Any:
    """Convert a config value to the type of its default, or explain what's wrong."""
    try:
        if isinstance(default, bool):
            return _to_bool(value)
        if isinstance(default, tuple):
            kind = type(default[0]) if default else str
            return tuple(kind(v) for v in (value or ())) or default
        return type(default)(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{name}' in config.yaml should be like {default!r}, got {value!r}") from None


def _to_bool(value: Any) -> bool:
    """Read true/false, also from text like "yes" or "off" (bool("false") would be True)."""
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0"):
        return False
    raise ValueError(value)


def _parse_sleep_schedule(schedule) -> tuple[tuple[str, str, str], ...]:
    """Check the sleep schedule, e.g. {"friday": ["00:00", "09:00"], ...}."""
    if not isinstance(schedule, dict):
        raise ValueError('\'sleep: schedule\' in config.yaml should list days, like  friday: ["00:00", "09:00"]')
    nights = []
    for day, times in schedule.items():
        day = str(day).strip().lower()
        if day not in DAYS:
            raise ValueError(f"'{day}' in the sleep schedule isn't a day of the week")
        if times is None:
            continue  # No bedtime that night.
        if not isinstance(times, (list, tuple)) or len(times) != 2:
            raise ValueError(f"'{day}' in the sleep schedule should be [bedtime, wake-up time]")
        try:
            bed, wake = (parse_clock(t).strftime("%H:%M") for t in times)
        except ValueError as error:
            raise ValueError(f"'{day}' in the sleep schedule: {error}") from None
        nights.append((day, bed, wake))
    return tuple(nights)


def _parse_statuses(options) -> tuple[tuple[str, int, int], ...]:
    """Check the status list, e.g. [{"text": "🎮 playing minecraft", "hours": "14-24"}]."""
    if not options:
        return ()
    if not isinstance(options, list):
        raise ValueError("'status: options' in config.yaml should be a list")
    parsed = []
    for option in options:
        if isinstance(option, str):
            option = {"text": option}
        if not isinstance(option, dict) or not str(option.get("text") or "").strip():
            raise ValueError(f'each status needs a text, like  - text: "🎮 gaming"  (got {option!r})')
        start, end = 0, 24
        hours = option.get("hours")
        if hours not in (None, ""):
            try:
                start, end = (int(part) for part in str(hours).replace(" ", "").split("-"))
            except ValueError:
                raise ValueError(f'status hours should look like "14-23", got {hours!r}') from None
            if not (0 <= start <= 24 and 0 <= end <= 24):
                raise ValueError(f"status hours should be between 0 and 24, got {hours!r}")
        parsed.append((str(option["text"]).strip(), start % 24 if start != 24 else 0, end))
    return tuple(parsed)


class ConfigFile:
    """Gives the current settings, reloading config.yaml if it was edited."""

    def __init__(self, path: Path):
        """Load the settings from `path`, failing if the file is missing or broken."""
        self.path = Path(path)
        self._mtime: Optional[float] = None
        self._config: Optional[Config] = None
        self.get()  # Fail at startup if the file is missing or broken.

    def get(self) -> Config:
        """Return the latest settings.

        If an edit breaks the file, the previous settings are kept and the
        problem is printed, so a typo doesn't take the bot down.
        """
        try:
            mtime = self.path.stat().st_mtime
            if mtime != self._mtime:
                with open(self.path, encoding="utf-8") as file:
                    config = parse_config(yaml.safe_load(file) or {})
                if self._config is not None:
                    print("Reloaded config.yaml")
                self._config, self._mtime = config, mtime
        except (OSError, yaml.YAMLError, ValueError) as error:
            if self._config is None:
                raise RuntimeError(f"Couldn't load {self.path}: {error}") from error
            print(f"Couldn't reload config.yaml, keeping previous settings: {error}")
            self._mtime = self.path.stat().st_mtime if self.path.exists() else None
        assert self._config is not None  # Set by the first get(), or __init__ would have failed.
        return self._config
