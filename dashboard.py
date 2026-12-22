"""NOVA's dashboard: a dark-mode window showing what she's up to.

It opens by itself when bot.py starts (open_dashboard in config.yaml), or run
it on its own:
    python dashboard.py

It only reads NOVA's files, except on the Memories page, where you can add,
edit and delete her memories (saved through the same MemoryManager the bot
uses). It refreshes every few seconds. The live status comes from data/status.json, which the bot
updates every minute.
"""

import json
import sqlite3
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import customtkinter as ctk

from classes.config import ConfigFile
from classes.memory import DEFAULT_TTL_DAYS, MemoryManager, MemoryType
from classes.sleep import DAYS, SleepPlan, night_times, tonight
from constants import (
    CONFIG_PATH,
    FOLLOW_UPS_PATH,
    MEMORY_DB_PATH,
    PEOPLE_PATH,
    SERVER_STORE_PATH,
    SLEEP_CHANGES_PATH,
    STATUS_PATH,
)

REFRESH_MS = 3000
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


# ----- Look ----------------------------------------------------------------------

# macOS dark mode: Apple's grays and "system" colors.
WINDOW = "#1c1c1e"
SIDEBAR = "#252527"
GROUP = "#2c2c2e"
SEPARATOR = "#3a3a3c"
TEXT = "#f5f5f7"
SECONDARY = "#a1a1a6"
TERTIARY = "#6e6e73"
BLUE = "#0a84ff"
GREEN = "#30d158"
ORANGE = "#ff9f0a"
YELLOW = "#ffd60a"
RED = "#ff453a"
PURPLE = "#bf5af2"
INDIGO = "#5e5ce6"
TEAL = "#64d2ff"
PINK = "#ff375f"
GRAY = "#8e8e93"

STATE_LOOK = {
    "awake": ("Awake", GREEN),
    "bedtime": ("Past Bedtime", ORANGE),
    "asleep": ("Asleep", INDIGO),
    "woken": ("Woken Up", YELLOW),
}
MOOD_COLOR = {"chill": TEAL, "happy": YELLOW, "bored": GRAY, "tired": INDIGO, "grumpy": RED, "hyped": PINK}
MEMORY_LOOK = {
    "long_term": ("Long-term", PURPLE),
    "short_term": ("Short-term", BLUE),
    "quick_note": ("Note", YELLOW),
}
AVATAR_COLORS = (BLUE, GREEN, ORANGE, PURPLE, PINK, TEAL, INDIGO)

# Sidebar pages: key, title, icon, icon color, text when there's nothing to show.
PAGES = (
    ("overview", "Overview", "⌂", BLUE, ""),
    ("messages", "Messages", "✉", GREEN, "NOVA hasn't said anything yet."),
    ("memories", "Memories", "✦", PURPLE, "No memories yet."),
    ("servers", "Servers", "☰", INDIGO, "No servers yet. Is the bot running?"),
    ("sleep", "Sleep", "☾", TEAL, "Sleep is turned off in config.yaml."),
    ("followups", "Follow-ups", "✓", ORANGE, "Nothing planned. She adds these when people mention upcoming things."),
    ("people", "People", "☺", PINK, "No notes on anyone yet."),
)

# Apple's fonts if installed, then the closest system font (Segoe UI Variable on Windows 11).
TEXT_FONTS = ("SF Pro Text", ".AppleSystemUIFont", "Segoe UI Variable Text", "Segoe UI", "Inter", "Helvetica Neue", "Arial")
DISPLAY_FONTS = (
    "SF Pro Display",
    ".AppleSystemUIFont",
    "Segoe UI Variable Display",
    "Segoe UI",
    "Inter Display",
    "Inter",
    "Helvetica Neue",
    "Arial",
)
_FAMILIES: dict[str, Optional[str]] = {"text": None, "display": None, "semibold": None}
_FONTS: dict[tuple[int, str], ctk.CTkFont] = {}


def choose_fonts(root) -> None:
    """Pick the best installed fonts. Call once the window exists.

    Args:
        root (tk.Misc): Any widget in the window.
    """
    families = set(tkfont.families(root))
    _FAMILIES["text"] = next((f for f in TEXT_FONTS if f in families), None)
    _FAMILIES["display"] = next((f for f in DISPLAY_FONTS if f in families), None)
    for base in (_FAMILIES["display"], _FAMILIES["text"], "Segoe UI"):
        for name in (f"{base} Semibold", f"{base} Semib", f"{base} SemiBold"):
            if name in families:
                _FAMILIES["semibold"] = name
                return


def font(size: int, weight: str = "normal") -> ctk.CTkFont:
    """Return a font, in Apple's style of sizes. Fonts are cached.

    Args:
        size (int): Size in points; 17 and up use the display font.
        weight (str): "normal", "semibold" or "bold".

    Returns:
        ctk.CTkFont: The font.
    """
    key = (size, weight)
    if key not in _FONTS:
        family = _FAMILIES["display"] if size >= 17 else _FAMILIES["text"]
        tk_weight = "bold" if weight == "bold" else "normal"
        if weight == "semibold":
            family, tk_weight = (_FAMILIES["semibold"], "normal") if _FAMILIES["semibold"] else (family, "bold")
        _FONTS[key] = ctk.CTkFont(family=family or "TkDefaultFont", size=size, weight=tk_weight)
    return _FONTS[key]


def blend(color: str, background: str, amount: float) -> str:
    """Mix a color into a background (Tk has no transparency).

    Args:
        color (str): The color, like "#ff9f0a".
        background (str): The background color, like "#1c1c1e".
        amount (float): How much of `color` to use, 0 to 1.

    Returns:
        str: The mixed color, like "#3a2a14".
    """
    mixed = (round(int(color[i : i + 2], 16) * amount + int(background[i : i + 2], 16) * (1 - amount)) for i in (1, 3, 5))
    return "#" + "".join(f"{value:02x}" for value in mixed)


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


# ----- Widgets ------------------------------------------------------------------


def hairline(master) -> tk.Frame:
    """Make a 1-pixel separator line between rows (too thin for a customtkinter frame).

    Args:
        master (tk.Misc): The widget to put it in.

    Returns:
        tk.Frame: The line; pack it yourself.
    """
    return tk.Frame(master, height=1, background=SEPARATOR, borderwidth=0, highlightthickness=0)


def badge(master, text: str, color: str) -> ctk.CTkLabel:
    """Make a small tinted capsule, like the tags in Apple's apps.

    Args:
        master (tk.Misc): The widget to put it in.
        text (str): The badge text.
        color (str): The text color; the background is a faint tint of it.

    Returns:
        ctk.CTkLabel: The badge; pack it yourself.
    """
    return ctk.CTkLabel(
        master,
        text=f"  {text}  ",
        text_color=color,
        fg_color=blend(color, GROUP, 0.2),
        corner_radius=7,
        font=font(11, "semibold"),
        height=20,
    )


def avatar(master, name: str, size: int = 34) -> ctk.CTkLabel:
    """Make a round avatar with the person's initial, like Contacts.

    Args:
        master (tk.Misc): The widget to put it in.
        name (str): The person's name; picks the initial and the color.
        size (int): Width and height in pixels.

    Returns:
        ctk.CTkLabel: The avatar; pack it yourself.
    """
    color = AVATAR_COLORS[sum(map(ord, name)) % len(AVATAR_COLORS)]
    return ctk.CTkLabel(
        master,
        text=(name[:1] or "?").upper(),
        width=size,
        height=size,
        corner_radius=size // 2,
        fg_color=color,
        text_color="#ffffff",
        font=font(14, "semibold"),
    )


def title_line(master, left: str, right: str = "", color: str = TEXT, weight: str = "semibold") -> ctk.CTkFrame:
    """Add a row's first line: a title on the left, a quiet detail on the right.

    Args:
        master (tk.Misc): The row to add it to.
        left (str): The title.
        right (str): The detail, or "" for none.
        color (str): The title's color.
        weight (str): The title's font weight.

    Returns:
        ctk.CTkFrame: The line (already packed), to add more to.
    """
    line = ctk.CTkFrame(master, fg_color="transparent")
    line.pack(fill="x")
    ctk.CTkLabel(line, text=left, text_color=color, font=font(13, weight), anchor="w").pack(side="left")
    if right:
        ctk.CTkLabel(line, text=right, text_color=TERTIARY, font=font(12)).pack(side="right")
    return line


class Page(ctk.CTkFrame):
    """One page of the window: a large title, and inset grouped lists like macOS settings."""

    def __init__(self, master, title: str, empty_text: str = ""):
        """Make an empty page with a title and a scrolling body.

        Args:
            master (tk.Misc): The widget to put the page in.
            title (str): The large title at the top.
            empty_text (str): Shown when there's nothing to list.
        """
        super().__init__(master, fg_color=WINDOW, corner_radius=0)
        self.empty_text = empty_text
        self._signature: Optional[str] = None
        self._wrapping: list[tuple[ctk.CTkLabel, int]] = []
        self._group: Optional[ctk.CTkFrame] = None
        self._rows = 0
        self._rewrap_job: Optional[str] = None
        self._wrapped_at = 0

        header = self.header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=40, pady=(30, 12))
        ctk.CTkLabel(header, text=title, text_color=TEXT, font=font(26, "bold"), anchor="w").pack(anchor="w")
        self.subtitle = ctk.CTkLabel(header, text="", text_color=SECONDARY, font=font(13), anchor="w")
        self.subtitle.pack(anchor="w")

        # Like macOS overlay scrollbars: only visible while hovered.
        self.body = ctk.CTkScrollableFrame(
            self, fg_color="transparent", scrollbar_button_color=WINDOW, scrollbar_button_hover_color=SEPARATOR
        )
        self.body.pack(fill="both", expand=True, padx=(28, 6), pady=(0, 18))
        self.bind("<Configure>", self._schedule_rewrap)

    def set_subtitle(self, text: str) -> None:
        """Show text under the page title.

        Args:
            text (str): The subtitle.
        """
        self.subtitle.configure(text=text)

    def needs_update(self, data) -> bool:
        """Check whether the page's data changed since the last refresh, and clear it if so.

        Args:
            data (Any): The data the page shows (must be JSON-serialisable, or str-able).

        Returns:
            bool: True if the data changed and the page was cleared to be rebuilt.
        """
        signature = json.dumps(data, default=str, sort_keys=True)
        if signature == self._signature:
            return False
        self._signature = signature
        for child in self.body.winfo_children():
            child.destroy()
        self._wrapping.clear()
        self._wrapped_at = 0
        self._group = None
        return True

    def empty(self) -> None:
        """Show the page's "nothing here" text, centered like an Apple empty state."""
        ctk.CTkLabel(self.body, text=self.empty_text, text_color=TERTIARY, font=font(15), wraplength=420).pack(pady=90)

    def section(self, title: str = "") -> ctk.CTkFrame:
        """Start a new rounded group of rows, with an optional heading above it.

        Args:
            title (str): The heading, or "" for none.

        Returns:
            ctk.CTkFrame: The group.
        """
        if title:
            ctk.CTkLabel(self.body, text=title, text_color=SECONDARY, font=font(13, "semibold"), anchor="w").pack(
                fill="x", padx=16, pady=(14 if self._group else 2, 6)
            )
        self._group = ctk.CTkFrame(self.body, fg_color=GROUP, corner_radius=12)
        self._group.pack(fill="x", padx=12, pady=(0, 8))
        self._rows = 0
        return self._group

    def row(self) -> ctk.CTkFrame:
        """Add a row to the current group, with a hairline between rows.

        Returns:
            ctk.CTkFrame: The new row (already packed).
        """
        group = self._group or self.section()
        if self._rows:
            hairline(group).pack(fill="x", padx=(16, 0))
        self._rows += 1
        frame = ctk.CTkFrame(group, fg_color="transparent")
        frame.pack(fill="x", padx=16, pady=11)
        return frame

    def wrapping_label(self, master, text: str, color: str = SECONDARY, indent: int = 0) -> ctk.CTkLabel:
        """Make a label whose text wraps to the page's width.

        The wrap width is updated when the window is resized.

        Args:
            master (tk.Misc): The widget to put it in.
            text (str): The label text.
            color (str): The text color.
            indent (int): Pixels to take off the wrap width, for indented labels.

        Returns:
            ctk.CTkLabel: The label; pack it yourself.
        """
        label = ctk.CTkLabel(
            master,
            text=text,
            text_color=color,
            font=font(13),
            justify="left",
            anchor="w",
            wraplength=self._wrap_width(indent),
        )
        self._wrapping.append((label, indent))
        return label

    def _wrap_width(self, indent: int = 0) -> int:
        """Return how wide wrapping text may be on this page.

        Args:
            indent (int): Pixels to take off, for indented labels.

        Returns:
            int: The wrap width in pixels (at least 200).
        """
        return max(200, self.winfo_width() - 150 - indent)

    def _schedule_rewrap(self, _event=None) -> None:
        """Rewrap the labels once the window stops changing size.

        Resizing sends a stream of events; rewrapping on every one of them
        re-lays out the whole page each time, which makes the window stutter
        and flicker. So wait until the size has settled for a moment.

        Args:
            _event (Optional[tk.Event]): The resize event (ignored).
        """
        if self._rewrap_job is not None:
            self.after_cancel(self._rewrap_job)
        self._rewrap_job = self.after(120, self._rewrap)

    def _rewrap(self, _event=None) -> None:
        """Update every wrapping label's width after the page is resized.

        Args:
            _event (Optional[tk.Event]): The resize event (ignored).
        """
        self._rewrap_job = None
        width = self.winfo_width()
        if width == self._wrapped_at:
            return  # Only moved, or the size didn't change: nothing to do.
        self._wrapped_at = width
        for label, indent in self._wrapping:
            try:
                label.configure(wraplength=self._wrap_width(indent))
            except Exception:
                pass


class Tile(ctk.CTkFrame):
    """A widget on the Overview page, like the ones in macOS Notification Center."""

    def __init__(self, master, title: str, icon: str, color: str):
        """Make a tile with a tinted icon and title.

        Args:
            master (tk.Misc): The widget to put it in.
            title (str): The tile's title.
            icon (str): A one-character icon.
            color (str): The icon and title color.
        """
        super().__init__(master, fg_color=GROUP, corner_radius=18)
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(16, 0))
        ctk.CTkLabel(head, text=icon, text_color=color, font=font(13)).pack(side="left")
        ctk.CTkLabel(head, text=title, text_color=color, font=font(12, "semibold")).pack(side="left", padx=(6, 0))
        self.value = ctk.CTkLabel(self, text="—", text_color=TEXT, font=font(22, "semibold"), anchor="w")
        self.value.pack(fill="x", padx=18, pady=(6, 0))
        self.extra = ctk.CTkFrame(self, fg_color="transparent", height=4)
        self.extra.pack(fill="x", padx=18)
        self.sub = ctk.CTkLabel(self, text="", text_color=SECONDARY, font=font(12), anchor="w")
        self.sub.pack(fill="x", padx=18, pady=(2, 16))
        self._shown: Optional[tuple[str, str, str]] = None

    def show(self, value: str, sub: str = "", color: str = TEXT) -> None:
        """Show a value and a line under it (only redrawn if it changed).

        Args:
            value (str): The big value.
            sub (str): The line under it.
            color (str): The value's color.
        """
        if (value, sub, color) == self._shown:
            return
        self._shown = (value, sub, color)
        self.value.configure(text=value, text_color=color)
        self.sub.configure(text=sub)


class MiniList(ctk.CTkFrame):
    """A short titled list on the Overview page."""

    def __init__(self, master, title: str, empty_text: str):
        """Make an empty list with a heading.

        Args:
            master (tk.Misc): The widget to put it in.
            title (str): The heading.
            empty_text (str): Shown when the list is empty.
        """
        super().__init__(master, fg_color="transparent")
        self.empty_text = empty_text
        self._signature: Optional[str] = None
        ctk.CTkLabel(self, text=title, text_color=SECONDARY, font=font(13, "semibold"), anchor="w").pack(
            fill="x", padx=4, pady=(0, 6)
        )
        self.group = ctk.CTkFrame(self, fg_color=GROUP, corner_radius=12)
        self.group.pack(fill="x")

    def show(self, rows: list[tuple[str, str, str, str]]) -> None:
        """Show rows, rebuilding the list only if they changed.

        Args:
            rows (list[tuple[str, str, str, str]]): (title, detail, time, dot color) for each row.
        """
        signature = json.dumps(rows)
        if signature == self._signature:
            return
        self._signature = signature
        for child in self.group.winfo_children():
            child.destroy()
        if not rows:
            ctk.CTkLabel(self.group, text=self.empty_text, text_color=TERTIARY, font=font(13)).pack(pady=22)
        for index, (title, detail, when, color) in enumerate(rows):
            if index:
                hairline(self.group).pack(fill="x", padx=(36, 0))
            row = ctk.CTkFrame(self.group, fg_color="transparent")
            row.pack(fill="x", padx=(14, 16), pady=10)
            ctk.CTkLabel(row, text="●", text_color=color, font=font(10), width=14).pack(side="left", anchor="n", pady=(2, 0))
            text = ctk.CTkFrame(row, fg_color="transparent")
            text.pack(side="left", fill="x", expand=True, padx=(8, 0))
            title_line(text, short(title, 44), when)
            ctk.CTkLabel(text, text=short(detail, 60), text_color=SECONDARY, font=font(12), anchor="w").pack(fill="x")


class Overview(Page):
    """The first page: status widgets, recent messages and what's coming up."""

    def __init__(self, master):
        """Build the Overview page's tiles and lists.

        Args:
            master (tk.Misc): The widget to put the page in.
        """
        super().__init__(master, "Overview")
        grid = ctk.CTkFrame(self.body, fg_color="transparent")
        grid.pack(fill="x", padx=6)
        self.tiles: dict[str, Tile] = {}
        for index, (key, title, icon, color) in enumerate(
            [
                ("state", "Sleep", "☾", INDIGO),
                ("mood", "Mood", "♥", PINK),
                ("status", "Discord Status", "◉", GREEN),
                ("activity", "Right Now", "●", BLUE),
                ("today", "Today", "✉", ORANGE),
                ("model", "Model", "◆", PURPLE),
            ]
        ):
            tile = Tile(grid, title, icon, color)
            tile.grid(row=index // 3, column=index % 3, sticky="nsew", padx=6, pady=6)
            self.tiles[key] = tile
        for column in range(3):
            grid.grid_columnconfigure(column, weight=1, uniform="tiles")
        self.energy = ctk.CTkProgressBar(self.tiles["mood"].extra, height=5, corner_radius=3, fg_color=SEPARATOR)
        self.energy.pack(fill="x", pady=(6, 2))
        self.energy.set(0)

        lists = ctk.CTkFrame(self.body, fg_color="transparent")
        lists.pack(fill="x", padx=12, pady=(18, 0))
        lists.grid_columnconfigure((0, 1), weight=1, uniform="lists")
        self.recent = MiniList(lists, "Recent Messages", "Nothing sent yet")
        self.recent.grid(row=0, column=0, sticky="new", padx=(0, 8))
        self.coming = MiniList(lists, "Coming Up", "Nothing planned")
        self.coming.grid(row=0, column=1, sticky="new", padx=(8, 0))

    def show_status(self, status: dict, online: bool) -> None:
        """Update the tiles from status.json.

        Args:
            status (dict): The contents of status.json.
            online (bool): Whether the bot is running; tiles are dimmed when it isn't.
        """

        def dim(color: str) -> str:
            """Return a color, or a dim gray when the bot isn't running.

            Args:
                color (str): The normal color.

            Returns:
                str: The color to use.
            """
            return color if online else TERTIARY

        state, color = STATE_LOOK.get(str(status.get("state")), ("Unknown", GRAY))
        wake, bed = parse_time(status.get("wake_up")), parse_time(status.get("bedtime"))
        if status.get("state") in ("asleep", "woken") and wake:
            sub = f"Wakes up at {wake:%H:%M}"
        else:
            sub = f"Bedtime was {bed:%H:%M}" if status.get("state") == "bedtime" and bed else "Pings wake her at night"
        self.tiles["state"].show(state, sub, dim(color))
        self._show_mood(status, dim)
        discord_status = status.get("discord_status") or "None"
        self.tiles["status"].show(short(discord_status, 24), "Changes every hour or two", dim(TEXT))
        self._show_activity(status, dim)
        model = status.get("model") or "Not connected"
        sub = (status.get("lm_studio") or "") + ("  ·  Sees images" if status.get("can_see_images") else "")
        self.tiles["model"].show(short(model.split("/")[-1], 22), sub, dim(TEXT))

    def _show_mood(self, status: dict, dim: Callable[[str], str]) -> None:
        """Update the Mood tile and the energy bar.

        Args:
            status (dict): The contents of status.json.
            dim (Callable[[str], str]): Dims colors when the bot isn't running.
        """
        mood, energy = status.get("mood"), status.get("energy")
        if not mood:
            self.tiles["mood"].show("—", "Moods are off" if status else "", dim(TEXT))
            self.energy.set(0)
            return
        self.tiles["mood"].show(str(mood).title(), f"Energy {energy}/100", dim(MOOD_COLOR.get(mood, TEXT)))
        level = (energy or 0) / 100
        self.energy.set(level)
        self.energy.configure(progress_color=GREEN if level > 0.6 else YELLOW if level > 0.3 else RED)

    def _show_activity(self, status: dict, dim: Callable[[str], str]) -> None:
        """Update the Right Now tile: dreaming, thinking, away or idle, and the uptime.

        Args:
            status (dict): The contents of status.json.
            dim (Callable[[str], str]): Dims colors when the bot isn't running.
        """
        if status.get("dreaming"):
            activity, sub, color = "Dreaming", "Tidying up today's memories", PURPLE
        elif status.get("thinking"):
            activity, sub, color = "Thinking", "Working on a reply", BLUE
        elif status.get("afk_in"):
            activity, sub, color = "Away", "Not looking at her phone", YELLOW
        else:
            activity, sub, color = "Idle", "Waiting for messages", TEXT
        started = parse_time(status.get("started"))
        if started:
            minutes = int((datetime.now() - started).total_seconds() // 60)
            sub += f"  ·  Up {minutes // 60}h {minutes % 60}m"
        self.tiles["activity"].show(activity, sub, dim(color))

    def show_today(self, sent: list, memories: int, people: int) -> None:
        """Show how much NOVA has said today.

        Args:
            sent (list): Her sent messages, from collect_sent.
            memories (int): How many memories she has.
            people (int): How many people she has notes about.
        """
        today = datetime.now().date()
        count = sum(1 for s in sent if (utc_to_local(s[0]) or datetime.min).date() == today)
        self.tiles["today"].show(f"{count} message{'' if count == 1 else 's'}", f"{memories} memories  ·  {people} people")

    def show_lists(self, sent: list, follow_ups: list, nights: list) -> None:
        """Fill in Recent Messages and Coming Up.

        Args:
            sent (list): Her sent messages, from collect_sent.
            follow_ups (list): Her planned follow-ups, soonest first.
            nights (list): Her coming nights, from sleep_nights.
        """
        recent = []
        for time_sent, where, server, content, images in sent[:4]:
            place = f"DM with {where}" if server == DM_SECTION else where
            recent.append((place, content or ("Photo" if images else "Empty message"), ago(utc_to_local(time_sent)), GREEN))
        self.recent.show(recent)

        coming = []
        if nights and nights[0]["bed"] is not None:
            night = nights[0]
            title = "Sleeping now" if night["now"] else "Bedtime"
            coming.append((title, f"{night['bed']:%H:%M} – {night['wake']:%H:%M}", night["label"], INDIGO))
        for item in follow_ups[:3]:
            due = parse_time(item.get("due"))
            when = (in_time(due) if due > datetime.now() else "Due now") if due else ""
            coming.append((f"Ask @{item.get('username', '?')}", str(item.get("about", "")), when, ORANGE))
        self.coming.show(coming)


class Sidebar(ctk.CTkFrame):
    """The left sidebar, like System Settings: who NOVA is, and the pages."""

    def __init__(self, master, on_select: Callable[[str], None]):
        """Build the sidebar.

        Args:
            master (tk.Misc): The window.
            on_select (Callable[[str], None]): Called with a page key when one is
                clicked (or picked with Ctrl+number).
        """
        super().__init__(master, fg_color=SIDEBAR, corner_radius=0, width=232)
        self.pack_propagate(False)
        self.on_select = on_select
        self.items: dict[str, tuple[ctk.CTkFrame, ctk.CTkLabel]] = {}

        me = ctk.CTkFrame(self, fg_color="transparent")
        me.pack(fill="x", padx=18, pady=(26, 18))
        ctk.CTkLabel(
            me, text="N", width=42, height=42, corner_radius=21, fg_color=INDIGO, text_color="#ffffff", font=font(18, "bold")
        ).pack(side="left")
        names = ctk.CTkFrame(me, fg_color="transparent")
        names.pack(side="left", padx=(12, 0))
        ctk.CTkLabel(names, text="NOVA", text_color=TEXT, font=font(15, "semibold"), anchor="w").pack(anchor="w")
        self.status = ctk.CTkLabel(names, text="Starting…", text_color=TERTIARY, font=font(12), anchor="w")
        self.status.pack(anchor="w")

        for number, (key, title, icon, color, _) in enumerate(PAGES, start=1):
            self._add_item(key, title, icon, color, number)

        self.updated = ctk.CTkLabel(self, text="", text_color=TERTIARY, font=font(11))
        self.updated.pack(side="bottom", pady=(0, 16))

    def _add_item(self, key: str, title: str, icon: str, color: str, number: int) -> None:
        """Add a clickable page to the sidebar.

        Args:
            key (str): The page's key.
            title (str): The page's name.
            icon (str): A one-character icon.
            color (str): The icon's background color.
            number (int): Its position, for the Ctrl+number shortcut.
        """
        item = ctk.CTkFrame(self, fg_color="transparent", corner_radius=8)
        item.pack(fill="x", padx=10, pady=1)
        glyph = ctk.CTkLabel(
            item, text=icon, width=24, height=24, corner_radius=6, fg_color=color, text_color="#ffffff", font=font(13)
        )
        glyph.pack(side="left", padx=(8, 10), pady=5)
        name = ctk.CTkLabel(item, text=title, text_color=TEXT, font=font(13), anchor="w")
        name.pack(side="left")
        count = ctk.CTkLabel(item, text="", text_color=TERTIARY, font=font(12))
        count.pack(side="right", padx=10)
        for widget in (item, glyph, name, count):
            widget.bind("<Button-1>", lambda _event, page=key: self.on_select(page))
        self.items[key] = (item, count)
        self.winfo_toplevel().bind(f"<Control-Key-{number}>", lambda _event, page=key: self.on_select(page))

    def select(self, key: str) -> None:
        """Highlight the chosen page, like a selected sidebar item on a Mac.

        Args:
            key (str): The page's key.
        """
        for page, (item, count) in self.items.items():
            chosen = page == key
            item.configure(fg_color=BLUE if chosen else "transparent")
            count.configure(text_color=TEXT if chosen else TERTIARY)

    def set_count(self, key: str, text: str) -> None:
        """Show a small count next to a page's name.

        Args:
            key (str): The page's key.
            text (str): The count, or "" for none.
        """
        self.items[key][1].configure(text=text)

    def set_online(self, text: str, color: str) -> None:
        """Show whether the bot is running, under NOVA's name.

        Args:
            text (str): Like "Online" or "Offline".
            color (str): The dot and text color.
        """
        self.status.configure(text=f"● {text}", text_color=color)


# ----- Editing memories -----------------------------------------------------------

# The memory types in the order the editor shows them.
MEMORY_TYPES = (MemoryType.QUICK_NOTE, MemoryType.SHORT_TERM, MemoryType.LONG_TERM)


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


class Dialog(ctk.CTkToplevel):
    """A small dark window in front of the dashboard that blocks it until closed."""

    def __init__(self, master, title: str):
        """Make an empty dialog.

        Args:
            master (tk.Misc): The dashboard window.
            title (str): The dialog's title bar text.
        """
        super().__init__(master, fg_color=WINDOW)
        self.title(title)
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _event: self.destroy())
        # customtkinter windows need a moment to appear before they can take focus.
        self.after(150, self._take_focus)

    def _take_focus(self) -> None:
        """Bring the dialog to the front and keep clicks off the dashboard."""
        try:
            self.lift()
            self.focus_force()
            self.grab_set()
        except tk.TclError:
            pass

    def center(self) -> None:
        """Put the dialog in the middle of the dashboard window."""
        self.update_idletasks()
        master = self.master
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_reqwidth()) // 2
        y = master.winfo_rooty() + (master.winfo_height() - self.winfo_reqheight()) // 3
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def buttons(self, ok_text: str, on_ok: Callable[[], None], ok_color: str = BLUE) -> None:
        """Add Cancel and OK buttons at the bottom right.

        Args:
            ok_text (str): The OK button's text, like "Save".
            on_ok (Callable[[], None]): Called when OK is clicked.
            ok_color (str): The OK button's color.
        """
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=24, pady=(4, 20))
        ctk.CTkButton(
            bar, text=ok_text, command=on_ok, width=96, fg_color=ok_color, hover_color=blend(ok_color, "#000000", 0.8),
            font=font(13, "semibold"),
        ).pack(side="right")
        ctk.CTkButton(
            bar, text="Cancel", command=self.destroy, width=96, fg_color=SEPARATOR, hover_color=GROUP,
            text_color=TEXT, font=font(13),
        ).pack(side="right", padx=(0, 8))


class ConfirmDialog(Dialog):
    """Ask a yes/no question, like a macOS alert."""

    def __init__(self, master, title: str, message: str, ok_text: str, on_ok: Callable[[], None], ok_color: str = BLUE):
        """Show the question.

        Args:
            master (tk.Misc): The dashboard window.
            title (str): The bold first line.
            message (str): The explanation under it.
            ok_text (str): The OK button's text.
            on_ok (Callable[[], None]): Called if OK is clicked (after the dialog closes).
            ok_color (str): The OK button's color.
        """
        super().__init__(master, title)
        self._on_ok = on_ok
        ctk.CTkLabel(self, text=title, text_color=TEXT, font=font(15, "semibold"), anchor="w").pack(
            fill="x", padx=24, pady=(22, 4)
        )
        ctk.CTkLabel(
            self, text=message, text_color=SECONDARY, font=font(13), justify="left", anchor="w", wraplength=380
        ).pack(fill="x", padx=24, pady=(0, 16))
        self.buttons(ok_text, self._ok, ok_color)
        self.bind("<Return>", lambda _event: self._ok())
        self.center()

    def _ok(self) -> None:
        """Close the dialog, then do what was confirmed."""
        self.destroy()
        self._on_ok()


class MemoryEditor(Dialog):
    """Add a new memory, or edit one, like a sheet in a Mac app."""

    def __init__(self, master, memory: Optional[dict], on_save: Callable[[dict], None]):
        """Show the editor.

        Args:
            master (tk.Misc): The dashboard window.
            memory (Optional[dict]): The memory to edit, or None for a new one.
            on_save (Callable[[dict], None]): Called with {"content", "type",
                "tags", "importance"} when Save is clicked and the fields are valid.
                It returns nothing; the editor closes itself first.
        """
        super().__init__(master, "Edit Memory" if memory else "New Memory")
        self._on_save = on_save
        memory = memory or {}
        names = {kind.value: MEMORY_LOOK[kind.value][0] for kind in MEMORY_TYPES}
        self._types = {name: value for value, name in names.items()}

        ctk.CTkLabel(
            self, text="Edit Memory" if memory else "New Memory", text_color=TEXT, font=font(17, "semibold"), anchor="w"
        ).pack(fill="x", padx=24, pady=(20, 12))

        self._label("Kind")
        self.kind = ctk.CTkSegmentedButton(
            self, values=list(self._types), command=self._show_keep, font=font(13),
            selected_color=BLUE, selected_hover_color=blend(BLUE, "#000000", 0.8),
            unselected_color=GROUP, unselected_hover_color=SEPARATOR, fg_color=GROUP,
        )
        self.kind.set(names.get(memory.get("type"), names[MemoryType.LONG_TERM.value]))
        self.kind.pack(fill="x", padx=24)
        self.keep = ctk.CTkLabel(self, text="", text_color=TERTIARY, font=font(12), anchor="w")
        self.keep.pack(fill="x", padx=24, pady=(2, 10))
        self._show_keep()

        self._label("Importance")
        self.importance = ctk.CTkSegmentedButton(
            self, values=[f"{n}★" for n in range(1, 6)], font=font(13),
            selected_color=ORANGE, selected_hover_color=blend(ORANGE, "#000000", 0.8),
            unselected_color=GROUP, unselected_hover_color=SEPARATOR, fg_color=GROUP,
        )
        importance = min(max(int(memory.get("importance") or 1), 1), 5)
        self.importance.set(f"{importance}★")
        self.importance.pack(fill="x", padx=24, pady=(0, 10))

        self._label("What NOVA remembers")
        self.content = ctk.CTkTextbox(
            self, width=440, height=130, wrap="word", fg_color=GROUP, border_color=SEPARATOR, border_width=1,
            text_color=TEXT, font=font(13), corner_radius=8,
        )
        self.content.insert("1.0", memory.get("content", ""))
        self.content.pack(fill="x", padx=24, pady=(0, 10))

        self._label("Tags")
        self.tags = ctk.CTkEntry(
            self, placeholder_text="Comma-separated, like games, minecraft", fg_color=GROUP, border_color=SEPARATOR,
            text_color=TEXT, font=font(13), height=32,
        )
        if memory.get("tags"):
            self.tags.insert(0, ", ".join(str(t) for t in memory["tags"]))
        self.tags.pack(fill="x", padx=24)
        ctk.CTkLabel(
            self, text="A tag like private:alice keeps the memory to DMs with @alice.", text_color=TERTIARY,
            font=font(12), anchor="w",
        ).pack(fill="x", padx=24, pady=(2, 6))

        self.error = ctk.CTkLabel(self, text="", text_color=RED, font=font(12), anchor="w")
        self.error.pack(fill="x", padx=24)
        self.buttons("Save" if memory else "Add", self._save)
        self.bind("<Control-Return>", lambda _event: self._save())
        self.after(200, self.content.focus_set)
        self.center()

    def _label(self, text: str) -> None:
        """Add a field's label.

        Args:
            text (str): The label.
        """
        ctk.CTkLabel(self, text=text, text_color=SECONDARY, font=font(12, "semibold"), anchor="w").pack(
            fill="x", padx=24, pady=(0, 4)
        )

    def _show_keep(self, _value=None) -> None:
        """Say how long the chosen kind of memory is kept.

        Args:
            _value (Optional[str]): The chosen kind (ignored; read from the button).
        """
        self.keep.configure(text=keep_text(self._types.get(self.kind.get(), "")))

    def _save(self) -> None:
        """Check the fields, close, and hand them to on_save."""
        content = self.content.get("1.0", "end").strip()
        if not content:
            self.error.configure(text="Write what NOVA should remember first.")
            return
        tags = [tag.strip() for tag in self.tags.get().split(",") if tag.strip()]
        values = {
            "content": content,
            "type": MemoryType(self._types[self.kind.get()]),
            "tags": list(dict.fromkeys(tags)),  # No duplicates, same order.
            "importance": int(self.importance.get().rstrip("★")),
        }
        self.destroy()
        self._on_save(values)


# ----- The window ----------------------------------------------------------------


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


class Dashboard(ctk.CTk):
    """The dashboard window: a sidebar, and one page at a time."""

    def __init__(self):
        """Build the window and start refreshing it."""
        super().__init__(fg_color=WINDOW)
        ctk.set_appearance_mode("dark")
        choose_fonts(self)
        self.title("NOVA")
        self.geometry("1280x820")
        self.minsize(980, 640)
        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.sidebar = Sidebar(self, self.select)
        self.sidebar.grid(row=0, column=0, sticky="ns")
        ctk.CTkFrame(self, width=1, fg_color="#000000", corner_radius=0).grid(row=0, column=1, sticky="ns")
        content = ctk.CTkFrame(self, fg_color=WINDOW, corner_radius=0)
        content.grid(row=0, column=2, sticky="nsew")
        content.grid_rowconfigure(0, weight=1)
        content.grid_columnconfigure(0, weight=1)

        self.overview = Overview(content)
        self.pages: dict[str, Page] = {"overview": self.overview}
        for key, title, _icon, _color, empty_text in PAGES[1:]:
            self.pages[key] = Page(content, title, empty_text)
        self._shown_page: Optional[str] = None
        ctk.CTkButton(
            self.pages["memories"].header, text="＋  New Memory", command=self.new_memory, width=130, height=30,
            fg_color=BLUE, hover_color=blend(BLUE, "#000000", 0.8), font=font(13, "semibold"),
        ).place(relx=1.0, rely=0.5, anchor="e")

        self._store: dict = {}
        self.select("overview")
        self.refresh()

    def select(self, key: str) -> None:
        """Show a page.

        Args:
            key (str): The page's key.
        """
        self.sidebar.select(key)
        if key == self._shown_page:
            return
        # Only the page on screen is in the layout. If every page were stacked
        # in the window at once, each resize would re-lay out and redraw all of
        # them, hidden ones too, which is what made the window glitch.
        if self._shown_page is not None:
            self.pages[self._shown_page].grid_remove()
        page = self.pages[key]
        page.grid(row=0, column=0, sticky="nsew")
        self._shown_page = key
        page.after_idle(page._rewrap)

    # ----- Refreshing -----------------------------------------------------------

    def refresh(self) -> None:
        """Re-read NOVA's files and update everything, then schedule the next refresh."""
        try:
            status = read_json(STATUS_PATH, {})
            store = read_json(SERVER_STORE_PATH, None)
            if store is not None:
                self._store = store
            me = f"@{status.get('username') or 'NOVA-AI'}"

            self.show_status(status)
            sent = self.show_messages(self._store, me)
            memories = self.show_memories()
            self.show_servers(self._store, me)
            nights = self.show_sleep(status)
            follow_ups = self.show_followups()
            people = self.show_people()
            self.overview.show_today(sent, memories, people)
            self.overview.show_lists(sent, follow_ups, nights)
            self.sidebar.updated.configure(text=f"Updated {datetime.now():%H:%M:%S}")
        except Exception as error:  # Keep the window alive no matter what.
            self.sidebar.updated.configure(text=f"Refresh failed: {error!r}")
        self.after(REFRESH_MS, self.refresh)

    def show_status(self, status: dict) -> None:
        """Show whether NOVA is online, and update the Overview tiles.

        Args:
            status (dict): The contents of status.json.
        """
        updated = parse_time(status.get("updated"))
        online = updated is not None and datetime.now() - updated < OFFLINE_AFTER
        if online:
            self.sidebar.set_online("Online", GREEN)
            self.overview.set_subtitle(f"Online as @{status.get('username') or '?'}")
        elif updated:
            self.sidebar.set_online("Offline", RED)
            self.overview.set_subtitle(f"The bot isn't running. Last seen {ago(updated)}.")
        else:
            self.sidebar.set_online("Not started", TERTIARY)
            self.overview.set_subtitle("Waiting for the bot to start…")
        self.overview.show_status(status, online)

    def show_messages(self, store: dict, me: str) -> list[tuple]:
        """List the most recent messages NOVA sent, grouped by day.

        Args:
            store (dict): The server store.
            me (str): NOVA's username with @.

        Returns:
            list[tuple]: Her sent messages, from collect_sent.
        """
        sent = collect_sent(store, me)
        today = datetime.now().date()
        count_today = sum(1 for s in sent if (utc_to_local(s[0]) or datetime.min).date() == today)
        page = self.pages["messages"]
        page.set_subtitle(f"{count_today} sent today")
        self.sidebar.set_count("messages", str(count_today) if count_today else "")
        if page.needs_update(sent):
            if not sent:
                page.empty()
            heading = None
            for time_sent, where, server, content, images in sent:
                when = utc_to_local(time_sent)
                if day_label(when) != heading:
                    heading = day_label(when)
                    page.section(heading)
                row = page.row()
                place = f"DM with {where}" if server == DM_SECTION else f"{where}  ·  {server}"
                title_line(row, short(place, 60), f"{when:%H:%M}" if when else "")
                text = content or ("Photo" if images else "Empty message")
                page.wrapping_label(row, text).pack(fill="x", pady=(2, 0))
        return sent

    def show_memories(self) -> int:
        """List NOVA's newest memories.

        Returns:
            int: How many memories she has.
        """
        memories, total, archived = read_memories()
        page = self.pages["memories"]
        page.set_subtitle(f"{total} saved  ·  {archived} archived")
        self.sidebar.set_count("memories", str(total) if total else "")
        if page.needs_update(memories):
            if not memories:
                page.empty()
            for memory in memories:
                self._memory_row(page, memory)
        return total

    def _memory_row(self, page: Page, memory: dict) -> None:
        """Add one memory to the Memories page.

        Args:
            page (Page): The Memories page.
            memory (dict): The memory.
        """
        row = page.row()
        top = ctk.CTkFrame(row, fg_color="transparent")
        top.pack(fill="x")
        name, color = MEMORY_LOOK.get(memory["type"], (memory["type"], GRAY))
        badge(top, name, color).pack(side="left")
        stars = "★" * int(memory.get("importance") or 0)
        ctk.CTkLabel(top, text=stars, text_color=YELLOW, font=font(11)).pack(side="left", padx=8)
        private = [t for t in memory["tags"] if str(t).startswith("private:")]
        if private:
            ctk.CTkLabel(top, text=f"Private to @{private[0][8:]}", text_color=TERTIARY, font=font(12)).pack(side="left")
        for text, color, action in (("Delete", RED, self.delete_memory), ("Edit", BLUE, self.edit_memory)):
            ctk.CTkButton(
                top, text=text, width=52, height=22, corner_radius=6, fg_color="transparent",
                hover_color=blend(color, GROUP, 0.2), text_color=color, font=font(12),
                command=lambda memory_id=memory["id"], act=action: act(memory_id),
            ).pack(side="right", padx=(4, 0))
        when = ago(parse_time(memory.get("updated_at")))
        ctk.CTkLabel(top, text=when, text_color=TERTIARY, font=font(12)).pack(side="right", padx=(0, 6))
        page.wrapping_label(row, memory["content"], TEXT).pack(fill="x", pady=(6, 0))
        tags = [t for t in memory["tags"] if not str(t).startswith("private:")]
        if tags:
            ctk.CTkLabel(row, text="   ".join(f"#{t}" for t in tags), text_color=BLUE, font=font(12), anchor="w").pack(
                fill="x", pady=(2, 0)
            )

    # ----- Changing memories ------------------------------------------------------

    def _memories(self) -> Optional[MemoryManager]:
        """Open NOVA's memory database, the same way the bot does.

        Returns:
            Optional[MemoryManager]: The memory store, or None (with the error
            shown on the page) if the database can't be opened.
        """
        try:
            return MemoryManager(MEMORY_DB_PATH)
        except (OSError, sqlite3.Error) as error:
            self._memory_error(error)
            return None

    def _memory_error(self, error: Exception) -> None:
        """Show that a memory couldn't be changed.

        Args:
            error (Exception): What went wrong.
        """
        self.pages["memories"].set_subtitle(f"Couldn't change the memory: {error}")

    def _reload_memories(self) -> None:
        """Show the Memories page again straight away, after a change."""
        self.show_memories()

    def new_memory(self) -> None:
        """Open the editor for a new memory, and save it when done."""
        MemoryEditor(self, None, self._add_memory)

    def _add_memory(self, values: dict) -> None:
        """Save a new memory from the editor.

        Args:
            values (dict): The editor's "content", "type", "tags" and "importance".
        """
        store = self._memories()
        if store is None:
            return
        try:
            store.store_memory(values["content"], values["type"], values["tags"], values["importance"])
        except sqlite3.Error as error:
            self._memory_error(error)
            return
        self._reload_memories()

    def edit_memory(self, memory_id: int) -> None:
        """Open the editor for a memory, and save the changes when done.

        If the bot changed or deleted the memory while the editor was open, ask
        before overwriting it.

        Args:
            memory_id (int): The memory's ID.
        """
        store = self._memories()
        if store is None:
            return
        memory = store.get_memory(memory_id)
        if memory is None:
            self._reload_memories()
            return

        def write(values: dict) -> None:
            try:
                store.update_memory(
                    memory_id,
                    content=values["content"],
                    tags=values["tags"],
                    importance=values["importance"],
                    memory_type=values["type"],
                )
            except sqlite3.Error as error:
                self._memory_error(error)
                return
            self._reload_memories()

        def save(values: dict) -> None:
            current = store.get_memory(memory_id)
            if current is None:
                ConfirmDialog(
                    self, "This memory is gone",
                    "NOVA archived or deleted it while you were editing. Save your version as a new memory?",
                    "Save as New", lambda: self._add_memory(values),
                )
            elif current["updated_at"] != memory["updated_at"]:
                ConfirmDialog(
                    self, "NOVA changed this memory",
                    f"While you were editing, it became:\n\n“{short(current['content'], 200)}”\n\nReplace it with yours?",
                    "Replace", lambda: write(values),
                )
            else:
                write(values)

        MemoryEditor(self, memory, save)

    def delete_memory(self, memory_id: int) -> None:
        """Ask, then delete a memory. Like when NOVA deletes one, it's archived first.

        Args:
            memory_id (int): The memory's ID.
        """
        store = self._memories()
        if store is None:
            return
        memory = store.get_memory(memory_id)
        if memory is None:
            self._reload_memories()
            return

        def delete() -> None:
            try:
                store.delete_memory(memory_id)
            except sqlite3.Error as error:
                self._memory_error(error)
                return
            self._reload_memories()

        ConfirmDialog(
            self, "Delete this memory?",
            f"“{short(memory['content'], 200)}”\n\nNOVA will forget it. A copy is kept in memories_archive.db.",
            "Delete", delete, RED,
        )

    def show_servers(self, store: dict, me: str) -> None:
        """List the servers and channels NOVA can see.

        Args:
            store (dict): The server store.
            me (str): NOVA's username with @.
        """
        servers = []
        for server, channels in store.items():
            rows = []
            for channel, messages in channels.items():
                mine = sum(1 for m in messages if m.get("username") == me)
                last = messages[-1].get("time_sent") if messages else ""
                rows.append((last or "", channel, len(messages), mine))
            rows.sort(reverse=True)
            servers.append((server == DM_SECTION, server, rows))
        servers.sort()  # Servers first, DMs last.

        page = self.pages["servers"]
        count = sum(1 for s in servers if not s[0])
        page.set_subtitle(f"{count} server{'' if count == 1 else 's'}")
        self.sidebar.set_count("servers", str(count) if count else "")
        if not page.needs_update(servers):
            return
        if not servers:
            page.empty()
        for is_dm, server, rows in servers:
            page.section(server)
            for last, channel, total, mine in rows:
                detail = f"{total} messages  ·  {mine} hers  ·  {ago(utc_to_local(last))}" if total else "No messages"
                title_line(page.row(), short(channel if is_dm else f"# {channel}", 34), detail, weight="normal")

    def show_sleep(self, status: dict) -> list[dict]:
        """Show NOVA's sleep schedule for the coming week.

        Args:
            status (dict): The contents of status.json.

        Returns:
            list[dict]: The coming nights, from sleep_nights.
        """
        nights = sleep_nights(status)
        page = self.pages["sleep"]
        changed = sum(1 for n in nights if n["changed"])
        page.set_subtitle(f"NOVA changed {changed} night{'' if changed == 1 else 's'}" if changed else "Normal schedule")
        if page.needs_update(nights):
            if not nights:
                page.empty()
            else:
                page.section("This Week")
            for night in nights:
                self._night_row(page, night)
        return nights

    @staticmethod
    def _night_row(page: Page, night: dict) -> None:
        """Add one night to the Sleep page.

        Args:
            page (Page): The Sleep page.
            night (dict): The night, from sleep_nights.
        """
        row = page.row()
        line = ctk.CTkFrame(row, fg_color="transparent")
        line.pack(fill="x")
        color = BLUE if night["label"] == "Tonight" else TEXT
        ctk.CTkLabel(line, text=night["label"], text_color=color, font=font(13, "semibold"), width=96, anchor="w").pack(
            side="left"
        )
        ctk.CTkLabel(line, text=night["date"], text_color=TERTIARY, font=font(12)).pack(side="left")
        if night["bed"] is None:
            ctk.CTkLabel(line, text="No bedtime", text_color=SECONDARY, font=font(13)).pack(side="right")
        else:
            hours = (night["wake"] - night["bed"]).total_seconds() / 3600
            ctk.CTkLabel(line, text=f"  {hours:.0f}h", text_color=TERTIARY, font=font(12)).pack(side="right")
            times = f"{night['bed']:%H:%M} – {night['wake']:%H:%M}"
            ctk.CTkLabel(line, text=times, text_color=SECONDARY, font=font(13)).pack(side="right")
        if night["now"] or night["changed"]:
            tags = ctk.CTkFrame(row, fg_color="transparent")
            tags.pack(fill="x", pady=(6, 0))
            if night["now"]:
                badge(tags, "Sleep time now", PURPLE).pack(side="left", padx=(0, 6))
            if night["changed"]:
                badge(tags, "Changed by NOVA", ORANGE).pack(side="left")

    def show_followups(self) -> list[dict]:
        """List the follow-ups NOVA has planned, like Reminders.

        Returns:
            list[dict]: The follow-ups, soonest first.
        """
        items = sorted(read_json(FOLLOW_UPS_PATH, []), key=lambda item: item.get("due", ""))
        page = self.pages["followups"]
        page.set_subtitle(f"{len(items)} planned")
        self.sidebar.set_count("followups", str(len(items)) if items else "")
        if not page.needs_update(items):
            return items
        if not items:
            page.empty()
        for item in items:
            row = page.row()
            ctk.CTkLabel(row, text="○", text_color=ORANGE, font=font(18), width=22).pack(side="left", anchor="n")
            text = ctk.CTkFrame(row, fg_color="transparent")
            text.pack(side="left", fill="x", expand=True, padx=(10, 0))
            due = parse_time(item.get("due"))
            late = due is not None and due <= datetime.now()
            when = ("Due now" if late else in_time(due)) if due else ""
            about = str(item.get("about", ""))
            title_line(text, short(about[:1].upper() + about[1:], 60), when, weight="normal")
            where = "in a DM" if item.get("dm_with") else "in the server"
            detail = f"Ask @{item.get('username', '?')} {where}" + (f"  ·  {due:%a %b %d, %H:%M}" if due else "")
            ctk.CTkLabel(text, text=detail, text_color=RED if late else SECONDARY, font=font(12), anchor="w").pack(fill="x")
        return items

    def show_people(self) -> int:
        """List the people NOVA has notes about, like Contacts.

        Returns:
            int: How many people she has notes about.
        """
        profiles = read_json(PEOPLE_PATH, {})
        people = sorted(profiles.values(), key=lambda p: p.get("last_seen") or "", reverse=True)
        page = self.pages["people"]
        page.set_subtitle(f"{len(people)} people")
        self.sidebar.set_count("people", str(len(people)) if people else "")
        if page.needs_update(people):
            if not people:
                page.empty()
            for person in people:
                self._person_row(page, person)
        return len(people)

    @staticmethod
    def _person_row(page: Page, person: dict) -> None:
        """Add one person to the People page.

        Args:
            page (Page): The People page.
            person (dict): Their profile.
        """
        row = page.row()
        username = str(person.get("username", "?"))
        avatar(row, username).pack(side="left", anchor="n")
        text = ctk.CTkFrame(row, fg_color="transparent")
        text.pack(side="left", fill="x", expand=True, padx=(12, 0))
        seen = parse_time(person.get("last_seen"))
        line = title_line(text, f"@{username}", f"Seen {ago(seen)}" if seen else "")
        if person.get("nickname"):
            ctk.CTkLabel(line, text=f"  {person['nickname']}", text_color=SECONDARY, font=font(13)).pack(side="left")
        notes = list(person.get("notes") or [])
        private = list(person.get("private_notes") or [])
        if notes:
            page.wrapping_label(text, " · ".join(notes), indent=46).pack(fill="x", pady=(2, 0))
        if private:
            page.wrapping_label(text, "Only in DMs: " + " · ".join(private), TERTIARY, indent=46).pack(fill="x", pady=(2, 0))
        if not notes and not private:
            ctk.CTkLabel(text, text="No notes yet", text_color=TERTIARY, font=font(12), anchor="w").pack(fill="x")


if __name__ == "__main__":
    Dashboard().mainloop()
