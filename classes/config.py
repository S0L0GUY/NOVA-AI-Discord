"""Loads config.yaml and reloads it automatically when the file changes."""

import json
import logging
import os
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, Optional

import yaml

from classes.mood import MAX_STATUS_LENGTH, STATUS_DOTS, STATUS_KINDS, Status
from classes.sleep import DAYS, parse_clock

log = logging.getLogger(__name__)

# Friday and Saturday nights: midnight to 9am. Other nights: midnight to 6am.
DEFAULT_SLEEP_SCHEDULE = tuple((day, "00:00", "09:00" if day in ("friday", "saturday") else "06:00") for day in DAYS)

# Used when config.yaml has no status options.
DEFAULT_STATUSES = (
    Status("☕ waking up", 6, 10),
    Status("music", kind="listening"),
    Status("📚 doing homework 😩", 13, 19),
    Status("🍜 getting food", 11, 14),
    Status("Minecraft", 14, 24, "playing"),
    Status("YouTube", 18, 24, "watching"),
    Status("🥱 so tired", 22, 2, dot="idle"),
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
    "voice": "voice_",
    "chess": "chess_",
}


@dataclass(frozen=True)
class Config:  # pylint: disable=too-many-instance-attributes  # One field per setting in config.yaml.
    """Settings from config.yaml. Missing settings use these defaults."""

    gemini_model: Optional[str] = None  # None: the default in gemini_backend.py.
    system_prompt: str = "You are NOVA, a member of this Discord server."
    about_me: str = ""
    history_length: int = 30
    memories_in_prompt: int = 40
    messages_per_channel: int = 100
    max_images: int = 3
    open_dashboard: bool = True
    log_level: str = "INFO"
    always_reply_when_addressed: bool = True
    send_plain_text_replies: bool = True
    dm_memories_private: bool = True
    never_message_in: tuple[str, ...] = ()  # Channel names (lowercase, without #) and IDs.
    reading_pause_seconds: float = 3.0
    typing_chars_per_second: float = 18.0
    max_typing_seconds: float = 8.0
    generation_timeout_seconds: float = 120.0
    max_attempts: int = 3
    retry_delays_seconds: tuple[float, ...] = (3.0, 10.0)
    idle_enabled: bool = True
    idle_quiet_minutes_min: float = 30.0
    idle_quiet_minutes_max: float = 60.0
    idle_active_within_days: float = 0.25
    idle_channels: tuple[str, ...] = ()
    idle_max_per_day: int = 4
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
    status_can_set_own: bool = True
    status_options: tuple[Status, ...] = DEFAULT_STATUSES
    texting_split_messages: bool = True
    texting_split_chance: float = 0.3
    texting_typo_chance: float = 0.04
    texting_chime_in_chance: float = 0.15  # Chance she may answer a message that isn't for her.
    texting_keep_talking_chance: float = 0.6  # The same while she's talking with that person.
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
    channel_members_enabled: bool = True
    channel_members_in_prompt: int = 15
    voice_enabled: bool = True
    voice_name: str = "Leda"
    voice_microphone: float = 0.5  # 0: studio clean, 1: a bad microphone.
    voice_model: str = ""  # Empty: the same as gemini_model.
    voice_pause_seconds: float = 0.8
    voice_decides_when_to_speak: bool = True
    voice_leave_after_minutes: float = 1.0
    voice_leave_after_quiet_minutes: float = 10.0  # 0: she stays however quiet it is.
    voice_drop_in_minutes: float = 20.0  # 0: she only joins when asked.
    voice_break_ice_minutes: float = 3.0  # 0: she never talks into a silence.
    voice_react_to_noise: bool = True
    voice_join_in_wait_seconds: float = 45.0  # The least time between joining in when nobody's talking to her.
    voice_noise_wait_seconds: float = 30.0  # The least time between two reactions to noises.
    chess_enabled: bool = True
    chess_max_games: int = 3
    chess_increment_seconds: int = 5

    def may_message_in(self, channel: Any) -> bool:
        """Check whether NOVA may post in a channel, going by never_message_in.

        Threads follow the channel they're in. DMs have no name, so they're always allowed.

        Args:
            channel (Any): A server channel, thread or DM.

        Returns:
            bool: False if the channel is on the list, by name or ID.
        """
        for place in (channel, getattr(channel, "parent", None)):
            if _channel_key(getattr(place, "name", None)) in self.never_message_in:
                return False
        ids = (getattr(channel, "id", None), getattr(channel, "parent_id", None))
        return not any(str(channel_id) in self.never_message_in for channel_id in ids if channel_id)

    def sleep_times(self) -> dict:
        """Return the sleep schedule with real clock times.

        Returns:
            dict: Day names mapped to (bedtime, wake-up time) as ``datetime.time`` values.
        """
        return {day: (parse_clock(bed), parse_clock(wake)) for day, bed, wake in self.sleep_schedule}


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
    data = _flatten_sections(data)
    # An empty string means "automatic".
    values: dict[str, Any] = {"gemini_model": str(gemini.get("model") or "").strip() or None}
    if "sleep_schedule" in data:
        values["sleep_schedule"] = _parse_sleep_schedule(data["sleep_schedule"])
    if "never_message_in" in data:
        values["never_message_in"] = _parse_channels("never_message_in", data["never_message_in"])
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


def _channel_key(name: Any) -> str:
    """Write a channel's name or ID the way never_message_in stores it.

    Args:
        name (Any): The name (with or without #) or ID, or None.

    Returns:
        str: The name in lowercase without the #, or "" if there is none.
    """
    return "" if name is None else str(name).strip().lstrip("#").strip().lower()


def _parse_channels(name: str, channels: Any) -> tuple[str, ...]:
    """Check a list of channels, e.g. ``["announcements", "#rules", 123456789012345678]``.

    Args:
        name (str): The setting's name, for the error message.
        channels (Any): Channel names and IDs, or just one.

    Returns:
        tuple[str, ...]: The names in lowercase without the #, and the IDs as text.

    Raises:
        ValueError: If it isn't a list of names and IDs. An entry like ``- #rules``
            is empty to YAML, so ignoring it would let her post there.
    """
    if channels is None:
        return ()
    if isinstance(channels, (str, int)):
        channels = [channels]
    if not isinstance(channels, list) or not all(
        isinstance(c, (str, int)) and not isinstance(c, bool) and _channel_key(c) for c in channels
    ):
        raise ValueError(f"'{name}' in config.yaml should be a list of channel names in quotes, like [\"rules\"]")
    return tuple(_channel_key(channel) for channel in channels)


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


def _parse_choice(name: str, value: Any, choices: tuple[str, ...]) -> str:
    """Check a status setting that has to be one of a few words.

    Args:
        name (str): The setting's name, for the error message.
        value (Any): The value from config.yaml.
        choices (tuple[str, ...]): The words it can be.

    Returns:
        str: The word, in lowercase.

    Raises:
        ValueError: If it isn't one of the choices.
    """
    word = str(value).strip().lower()
    if word not in choices:
        raise ValueError(f"a status {name} should be one of {', '.join(choices)}, got {value!r}")
    return word


def _parse_statuses(options) -> tuple[Status, ...]:
    """Check the status list, e.g. ``[{"text": "Minecraft", "type": "playing", "hours": "14-24"}]``.

    Args:
        options (list): Statuses, each a text or a dict with "text" and optional
            "type", "hours" and "dot".

    Returns:
        tuple[Status, ...]: The statuses.

    Raises:
        ValueError: If a status has no text or one of its settings can't be understood.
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
        text = str(option["text"]).strip()
        if len(text) > MAX_STATUS_LENGTH:
            raise ValueError(f"a status can be at most {MAX_STATUS_LENGTH} characters, got {text!r}")
        kind = _parse_choice("type", option.get("type") or "custom", tuple(STATUS_KINDS))
        dot = _parse_choice("dot", option.get("dot") or "online", STATUS_DOTS)
        parsed.append(Status(text, start % 24, end, kind, dot))
    return tuple(parsed)


class ConfigFile:
    """Gives the current settings, reloading config.yaml if it was edited."""

    def __init__(self, path: Path, quiet_path: Optional[Path] = None):
        """Load the settings from a file.

        Args:
            path (Path): Where config.yaml is.
            quiet_path (Optional[Path]): Where channels silenced with /nova_channels are
                saved. They're added to never_message_in.

        Raises:
            RuntimeError: If a file is broken, or config.yaml is missing.
        """
        self.path = Path(path)
        self.quiet_path = quiet_path
        self._quiet_ids = self._load_quiet_ids()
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
                self._config, self._mtime = self._with_quiet(config), mtime
        except (OSError, yaml.YAMLError, ValueError) as error:
            if self._config is None:
                raise RuntimeError(f"Couldn't load {self.path}: {error}") from error
            log.error("Couldn't reload config.yaml, keeping previous settings: %s", error)
            self._mtime = self.path.stat().st_mtime if self.path.exists() else None
        assert self._config is not None  # Set by the first get(), or __init__ would have failed.
        return self._config

    def set_quiet(self, channel_id: int, quiet: bool) -> None:
        """Silence NOVA in a channel, or undo that. config.yaml itself isn't changed.

        Args:
            channel_id (int): The channel's Discord ID.
            quiet (bool): True to silence her there, False to undo it.

        Raises:
            OSError: If it can't be saved; then nothing changes.
        """
        assert self.quiet_path is not None
        ids = [i for i in self._quiet_ids if i != str(channel_id)] + ([str(channel_id)] if quiet else [])
        # Write a new file and swap it in, so a crash can't leave half a list.
        self.quiet_path.parent.mkdir(parents=True, exist_ok=True)
        draft = self.quiet_path.with_suffix(".tmp")
        draft.write_text(json.dumps(ids, indent=4), encoding="utf-8")
        os.replace(draft, self.quiet_path)
        self._quiet_ids = ids
        self._mtime = None  # Put the settings together again.

    def _with_quiet(self, config: Config) -> Config:
        """Add the channels silenced with /nova_channels to the settings.

        Args:
            config (Config): The settings from config.yaml.

        Returns:
            Config: The settings with both lists of channels in never_message_in.
        """
        return replace(config, never_message_in=(*config.never_message_in, *self._quiet_ids))

    def _load_quiet_ids(self) -> list[str]:
        """Read the channels silenced with /nova_channels.

        Returns:
            list[str]: Their IDs ([] if there are none).

        Raises:
            RuntimeError: If the file is broken, because ignoring it would let her post there.
        """
        if self.quiet_path is None or not self.quiet_path.exists():
            return []
        try:
            return list(_parse_channels("quiet_channels", json.loads(self.quiet_path.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as error:
            raise RuntimeError(f"Couldn't load {self.quiet_path}, fix or delete it: {error}") from error
