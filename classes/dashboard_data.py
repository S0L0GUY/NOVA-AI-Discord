"""Reads NOVA's files for the dashboards: the desktop window (dashboard.py) and the web app (webapp.py)."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

from classes.config import ConfigFile
from classes.memory import DEFAULT_TTL_DAYS
from classes.sleep import DAYS, SleepPlan, night_times, tonight
from constants import CONFIG_PATH, MEMORY_DB_PATH, SLEEP_CHANGES_PATH

DM_SECTION = "Direct Messages"
# The bot writes its status every minute; older than this means it's not running.
OFFLINE_AFTER = timedelta(minutes=3)

# ----- Reading NOVA's files ---------------------------------------------------


def read_json(path, default):
    """Read a JSON file.

    Args:
        path (str | Path): The file to read.
        default (Any): What to return if the file is missing or broken.

    Returns:
        Any: The file's contents, or `default`.
    """
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file)
    except (OSError, ValueError):
        return default


def read_memories(limit: Optional[int] = None) -> tuple[list[dict], int, int]:
    """Read NOVA's newest memories and how many she has (read-only).

    Args:
        limit (Optional[int]): The most memories to return, or None for all.

    Returns:
        tuple[list[dict], int, int]: The newest memories (tags as lists), the
        total number of memories, and how many are archived.
    """
    memories, total, archived = [], 0, 0
    try:
        conn = sqlite3.connect(f"file:{MEMORY_DB_PATH.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        with conn:
            rows = conn.execute("SELECT * FROM memories ORDER BY updated_at DESC LIMIT ?", (limit or -1,)).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        conn.close()
        for row in rows:
            memory = dict(row)
            try:
                memory["tags"] = json.loads(memory["tags"] or "[]")
            except ValueError:
                memory["tags"] = []
            memories.append(memory)
    except sqlite3.Error:
        pass
    archive = MEMORY_DB_PATH.with_name("memories_archive.db")
    try:
        conn = sqlite3.connect(f"file:{archive.as_posix()}?mode=ro", uri=True)
        archived = conn.execute("SELECT COUNT(*) FROM archived_memories").fetchone()[0]
        conn.close()
    except sqlite3.Error:
        pass
    return memories, total, archived


def sleep_nights(status: dict) -> list[dict]:
    """Work out NOVA's next 7 nights, with her own schedule changes.

    Args:
        status (dict): The contents of status.json (for the night under way).

    Returns:
        list[dict]: One dict per night with "label", "date", "changed" (whether
        NOVA changed it), "bed" and "wake" (datetimes, or None for no bedtime)
        and "now" (whether it's that night right now). [] if sleep is off.
    """
    try:
        config = ConfigFile(CONFIG_PATH).get()
    except RuntimeError:
        return []
    if not config.sleep_enabled:
        return []
    plan = SleepPlan(SLEEP_CHANGES_PATH)
    base = config.sleep_times()
    now = datetime.now()
    window: Optional[tuple[datetime, datetime]] = None
    bed, wake = parse_time(status.get("bedtime")), parse_time(status.get("wake_up"))
    if bed is not None and wake is not None and wake > now:
        window = (bed, wake)
    first = tonight(now, window)
    nights = []
    for offset in range(7):
        day = first + timedelta(days=offset)
        night = plan.night_for(day, base)
        changed = day.isoformat() in plan.dates or DAYS[day.weekday()] in plan.nights
        entry = {
            "label": "Tonight" if offset == 0 else day.strftime("%A"),
            "date": day.strftime("%b %d"),
            "changed": changed,
            "bed": None,
            "wake": None,
            "now": False,
        }
        if night is not None:
            bed, wake = night_times(day, night)
            entry.update(bed=bed, wake=wake, now=bed <= now < wake)
        nights.append(entry)
    return nights


# ----- Time helpers -------------------------------------------------------------


def parse_time(value) -> datetime | None:
    """Parse an ISO time.

    Args:
        value (Any): The time as text, or None.

    Returns:
        datetime | None: The time (timezone-naive), or None if it's missing or broken.
    """
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def utc_to_local(value: str) -> datetime | None:
    """Convert a server store time to local time.

    Args:
        value (str): A UTC time without a timezone, as stored in the server store.

    Returns:
        datetime | None: The local time (timezone-naive), or None if it's broken.
    """
    parsed = parse_time(value)
    if parsed is None:
        return None
    return parsed.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def ago(when: datetime | None) -> str:
    """Describe how long ago a time was.

    Args:
        when (datetime | None): The local time.

    Returns:
        str: Like "just now", "5m ago" or "yesterday" ("in ..." for future
        times, "" for None).
    """
    if when is None:
        return ""
    seconds = (datetime.now() - when).total_seconds()
    if seconds < 0:
        return in_time(when)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    days = int(seconds // 86400)
    return "yesterday" if days == 1 else f"{days}d ago"


def in_time(when: datetime) -> str:
    """Describe how long until a time.

    Args:
        when (datetime): A future local time.

    Returns:
        str: Like "in 5m", "in 2h" or "in 3d".
    """
    seconds = (when - datetime.now()).total_seconds()
    if seconds < 3600:
        return f"in {max(1, int(seconds // 60))}m"
    if seconds < 86400:
        return f"in {int(seconds // 3600)}h"
    return f"in {int(seconds // 86400)}d"


def short(text: str, limit: int) -> str:
    """Shorten text to fit a label.

    Args:
        text (str): The text; runs of spaces and newlines become single spaces.
        limit (int): The most characters to keep.

    Returns:
        str: The text, cut with "…" if it was too long.
    """
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def day_label(when: Optional[datetime]) -> str:
    """Return the group heading for a time.

    Args:
        when (Optional[datetime]): The local time, or None.

    Returns:
        str: "Today", "Yesterday", a date like "Friday, November 27", or
        "Earlier" for None.
    """
    if when is None:
        return "Earlier"
    days = (datetime.now().date() - when.date()).days
    return "Today" if days == 0 else "Yesterday" if days == 1 else f"{when:%A, %B} {when.day}"


# ----- Working out what to show ---------------------------------------------------


def keep_text(memory_type: str) -> str:
    """Say how long the bot keeps a type of memory before archiving it.

    Args:
        memory_type (str): The memory type's value, like "short_term".

    Returns:
        str: Like "Archived 7 days after it was first saved." or "Kept until deleted."
    """
    days = DEFAULT_TTL_DAYS.get(memory_type, 0)
    if days <= 0:
        return "Kept until deleted."
    return f"Archived {days} day{'' if days == 1 else 's'} after it was first saved."


def collect_sent(store: dict, me: str) -> list[tuple]:
    """Return NOVA's newest messages.

    Args:
        store (dict): The server store.
        me (str): NOVA's username with @.

    Returns:
        list[tuple]: Up to 40 messages, newest first, as (time sent, place,
        server, content, image count).
    """
    sent = []
    for server, channels in store.items():
        for channel, messages in channels.items():
            where = channel if server == DM_SECTION else f"#{channel}"
            sent += [
                (m.get("time_sent", ""), where, server, m.get("content", ""), len(m.get("images") or []))
                for m in messages
                if m.get("username") == me
            ]
    sent.sort(reverse=True)
    return sent[:40]
