"""Loads config.yaml and reloads it automatically when the file changes."""

import logging
import re
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Optional

import yaml

from classes.sleep import DAYS, parse_clock
from constants import IN_DOCKER

log = logging.getLogger(__name__)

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
    "channel_members": "channel_members_",
}


@dataclass(frozen=True)
class Config:  # pylint: disable=too-many-instance-attributes  # One field per setting in config.yaml.
    """Settings from config.yaml. Missing settings use these defaults."""

    ai_backend: str = "lm_studio"  # "gemini", "lm_studio" or "ollama"
    gemini_model: Optional[str] = None
    lm_studio_host: Optional[str] = None
    lm_studio_model: Optional[str] = None
    ollama_host: Optional[str] = None
    ollama_model: Optional[str] = None
    ollama_context_length: int = 8192
    system_prompt: str = "You are NOVA, a member of this Discord server."
    about_me: str = ""
    history_length: int = 30
    memories_in_prompt: int = 20
    messages_per_channel: int = 100
    max_images: int = 3
    open_dashboard: bool = True
    log_level: str = "INFO"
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
    channel_members_enabled: bool = True
    channel_members_in_prompt: int = 15

    def sleep_times(self) -> dict:
        """Return the sleep schedule with real clock times.

        Returns:
            dict: Day names mapped to (bedtime, wake-up time) as ``datetime.time`` values.
        """
        return {day: (parse_clock(bed), parse_clock(wake)) for day, bed, wake in self.sleep_schedule}

    @property
    def backend_name(self) -> str:
        """Return the name of the AI app NOVA uses, for messages.

        Returns:
            str: "Gemini Live", "LM Studio" or "Ollama".
        """
        return {"gemini": "Gemini Live", "ollama": "Ollama"}.get(self.ai_backend, "LM Studio")

    @property
    def backend_target(self) -> tuple:
        """Return what NOVA connects to, so she can reconnect when it changes.

        Returns:
            tuple: The backend and its connection settings, e.g. ("lm_studio", host).
        """
        if self.ai_backend == "gemini":
            return ("gemini",)
        if self.ai_backend == "ollama":
            return ("ollama", self.ollama_host, self.ollama_context_length)
        return ("lm_studio", self.lm_studio_host)

    @property
    def model_name(self) -> Optional[str]:
        """Return the model chosen in config.yaml for the current backend.

        Returns:
            Optional[str]: The model name, or None to pick one automatically.
        """
        if self.ai_backend == "gemini":
            return self.gemini_model
        return self.ollama_model if self.ai_backend == "ollama" else self.lm_studio_model


def parse_config(data: dict) -> Config:
    """Turn the contents of config.yaml into a Config, checking the types.

    Settings missing from the file keep their defaults.

    Args:
        data (dict): The parsed YAML.

    Returns:
        Config: The settings.

    Raises:
        ValueError: If a setting has the wrong type or value, explained in plain words.
    """
    if not isinstance(data, dict):
        raise ValueError("config.yaml should contain settings like 'key: value'")

    gemini = data.get("gemini") or {}
    lm_studio = data.get("lm_studio") or {}
    ollama = data.get("ollama") or {}
    data = _flatten_sections(data)
    backend = str(data.get("ai_backend") or "lm_studio").strip().lower().replace(" ", "_").replace("-", "_")
    if backend in ("lmstudio", "lms"):
        backend = "lm_studio"
    if backend in ("gemini_live", "google"):
        backend = "gemini"
    if backend not in ("gemini", "lm_studio", "ollama"):
        raise ValueError(
            f"'ai_backend' in config.yaml should be \"gemini\", \"lm_studio\" or \"ollama\", got {backend!r}"
        )
    values: dict[str, Any] = {
        "ai_backend": backend,
        # Empty strings mean "automatic".
        "gemini_model": str(gemini.get("model") or "").strip() or None,
        "lm_studio_host": _reachable_host(lm_studio.get("host"), 1234),
        "lm_studio_model": str(lm_studio.get("model") or "").strip() or None,
        "ollama_host": _reachable_host(ollama.get("host"), 11434),
        "ollama_model": str(ollama.get("model") or "").strip() or None,
    }
    if ollama.get("context_length") not in (None, ""):
        values["ollama_context_length"] = _coerce("ollama: context_length", 8192, ollama["context_length"])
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


def _reachable_host(value: Any, port: int) -> Optional[str]:
    """Read an AI app's address, so that it also works from inside Docker.

    In a container, "localhost" is the container itself. The computer it runs on
    is called host.docker.internal there.

    Args:
        value (Any): The "host" setting from config.yaml.
        port (int): The app's usual port, for when the setting is empty.

    Returns:
        Optional[str]: The address, or None to find the app automatically.
    """
    host = str(value or "").strip()
    if not IN_DOCKER:
        return host or None
    return re.sub(r"^(https?://)?(localhost|127\.0\.0\.1)(?=[:/]|$)", r"\1host.docker.internal", host or f"localhost:{port}")


def _flatten_sections(data: dict) -> dict:
    """Rename settings in sections like "sleep:" to sleep_<setting>, as in Config.

    Args:
        data (dict): The parsed YAML.

    Returns:
        dict: A copy of the settings with the sections in SECTIONS flattened.

    Raises:
        ValueError: If a section isn't a set of "key: value" settings.
    """
    data = dict(data)
    for section, prefix in SECTIONS.items():
        content = data.pop(section, None) or {}
        if not isinstance(content, dict):
            raise ValueError(f"'{section}' in config.yaml should contain settings like 'key: value'")
        for key, value in content.items():
            data[prefix + key] = value
    return data


def _coerce(name: str, default: Any, value: Any) -> Any:
    """Convert a config value to the type of its default.

    Args:
        name (str): The setting's name, for the error message.
        default (Any): The setting's default value, whose type is used.
        value (Any): The value from config.yaml.

    Returns:
        Any: The value converted to the default's type.

    Raises:
        ValueError: If the value can't be converted, explaining what's expected.
    """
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
    """Read true/false, also from text like "yes" or "off".

    ``bool("false")`` would be True, so text is read by hand.

    Args:
        value (Any): The value from config.yaml.

    Returns:
        bool: The value as a boolean.

    Raises:
        ValueError: If the value isn't a recognisable true/false.
    """
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0"):
        return False
    raise ValueError(value)


def _parse_sleep_schedule(schedule) -> tuple[tuple[str, str, str], ...]:
    """Check the sleep schedule, e.g. ``{"friday": ["00:00", "09:00"], ...}``.

    Args:
        schedule (dict): Days mapped to [bedtime, wake-up time], or None for no bedtime.

    Returns:
        tuple[tuple[str, str, str], ...]: (day, bedtime, wake-up time) for each
        night, with times as "HH:MM".

    Raises:
        ValueError: If a day or time can't be understood.
    """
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
    """Check the status list, e.g. ``[{"text": "🎮 playing minecraft", "hours": "14-24"}]``.

    Args:
        options (list): Statuses, each a text or a dict with "text" and optional "hours".

    Returns:
        tuple[tuple[str, int, int], ...]: (text, from hour, until hour) for each status.

    Raises:
        ValueError: If a status has no text or its hours can't be understood.
    """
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
        """Load the settings from a file.

        Args:
            path (Path): Where config.yaml is.

        Raises:
            RuntimeError: If the file is missing or broken.
        """
        self.path = Path(path)
        self._mtime: Optional[float] = None
        self._config: Optional[Config] = None
        self.get()  # Fail at startup if the file is missing or broken.

    def get(self) -> Config:
        """Return the latest settings, reloading config.yaml if it was edited.

        If an edit breaks the file, the previous settings are kept and the
        problem is printed, so a typo doesn't take the bot down.

        Returns:
            Config: The current settings.

        Raises:
            RuntimeError: If the settings have never loaded successfully.
        """
        try:
            mtime = self.path.stat().st_mtime
            if mtime != self._mtime:
                with open(self.path, encoding="utf-8") as file:
                    config = parse_config(yaml.safe_load(file) or {})
                if self._config is not None:
                    log.info("Reloaded config.yaml")
                self._config, self._mtime = config, mtime
        except (OSError, yaml.YAMLError, ValueError) as error:
            if self._config is None:
                raise RuntimeError(f"Couldn't load {self.path}: {error}") from error
            log.error("Couldn't reload config.yaml, keeping previous settings: %s", error)
            self._mtime = self.path.stat().st_mtime if self.path.exists() else None
        assert self._config is not None  # Set by the first get(), or __init__ would have failed.
        return self._config
