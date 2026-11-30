"""NOVA's dashboard: a dark-mode window showing what she's up to.

Run it alongside the bot (in a second terminal):
    python dashboard.py

It only reads NOVA's files (it never changes anything), and refreshes every
few seconds. The live status comes from data/status.json, which the bot
updates every minute.
"""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import customtkinter as ctk

from classes.config import ConfigFile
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

# Colors.
BG = "#0d0f14"
CARD = "#151922"
BORDER = "#232a37"
ROW = "#1b202b"
ROW_HOVER = "#212736"
TEXT = "#e7e9ee"
MUTED = "#8a93a6"
FAINT = "#5b6375"
ACCENT = "#38bdf8"
GREEN = "#34d399"
YELLOW = "#fbbf24"
PURPLE = "#a78bfa"
RED = "#f87171"
ORANGE = "#fb923c"

STATE_LOOK = {
    "awake": ("Awake", GREEN),
    "bedtime": ("Past bedtime", YELLOW),
    "asleep": ("Asleep", PURPLE),
    "woken": ("Woken up", ORANGE),
}
MOOD_EMOJI = {
    "chill": "😌",
    "happy": "😄",
    "bored": "😐",
    "tired": "🥱",
    "grumpy": "😾",
    "hyped": "🤩",
}
MEMORY_LOOK = {
    "long_term": ("LONG", PURPLE),
    "short_term": ("SHORT", ACCENT),
    "quick_note": ("NOTE", YELLOW),
}


# ----- Reading NOVA's files ---------------------------------------------------


def read_json(path, default):
    """Read a JSON file, or return `default` if it's missing or broken."""
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file)
    except (OSError, ValueError):
        return default


def read_memories(limit: int = 40) -> tuple[list[dict], int, int]:
    """Newest memories, the total count, and how many are archived."""
    memories, total, archived = [], 0, 0
    try:
        conn = sqlite3.connect(f"file:{MEMORY_DB_PATH.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        with conn:
            rows = conn.execute("SELECT * FROM memories ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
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
    """The next 7 nights: label, bedtime, wake-up, and whether NOVA changed it."""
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
    """Parse an ISO time into a naive local datetime, or return None."""
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def utc_to_local(value: str) -> datetime | None:
    """Server store times are UTC without a timezone; return local time."""
    parsed = parse_time(value)
    if parsed is None:
        return None
    return parsed.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def ago(when: datetime | None) -> str:
    """Describe how long ago `when` was, like "5m ago"."""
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
    """Describe how long until `when`, like "in 2h"."""
    seconds = (when - datetime.now()).total_seconds()
    if seconds < 3600:
        return f"in {max(1, int(seconds // 60))}m"
    if seconds < 86400:
        return f"in {int(seconds // 3600)}h"
    return f"in {int(seconds // 86400)}d"


def short(text: str, limit: int) -> str:
    """Cut `text` to `limit` characters, adding an ellipsis if needed."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ----- Widgets ------------------------------------------------------------------


class Card(ctk.CTkFrame):
    """A rounded panel with a title, a count chip, and a scrolling list."""

    def __init__(self, master, title: str, empty_text: str):
        """Make an empty card with `title`; `empty_text` is shown when there's nothing to list."""
        super().__init__(master, fg_color=CARD, border_color=BORDER, border_width=1, corner_radius=14)
        self.empty_text = empty_text
        self._signature: Optional[str] = None
        self._wrapping: list[ctk.CTkLabel] = []

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=16, pady=(14, 8))
        ctk.CTkLabel(header, text=title, text_color=TEXT, font=font(15, "bold")).pack(side="left")
        self.chip = ctk.CTkLabel(header, text="", text_color=MUTED, font=font(11), fg_color=ROW, corner_radius=8, height=22)
        self.chip.pack(side="right")

        self.body = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            scrollbar_button_color=BORDER,
            scrollbar_button_hover_color=FAINT,
        )
        self.body.pack(fill="both", expand=True, padx=(8, 4), pady=(0, 10))
        self.bind("<Configure>", self._rewrap)

    def set_chip(self, text: str) -> None:
        """Show `text` in the small chip next to the card's title."""
        self.chip.configure(text=f"  {text}  " if text else "")

    def needs_update(self, data) -> bool:
        """Clear the card and return True if `data` changed since the last refresh."""
        signature = json.dumps(data, default=str, sort_keys=True)
        if signature == self._signature:
            return False
        self._signature = signature
        for child in self.body.winfo_children():
            child.destroy()
        self._wrapping.clear()
        return True

    def empty(self) -> None:
        """Show the card's "nothing here" text."""
        ctk.CTkLabel(self.body, text=self.empty_text, text_color=FAINT, font=font(12)).pack(pady=24)

    def row(self) -> ctk.CTkFrame:
        """Add a row to the card and return it."""
        frame = ctk.CTkFrame(self.body, fg_color=ROW, corner_radius=10)
        frame.pack(fill="x", padx=4, pady=3)
        frame.bind("<Enter>", lambda _: frame.configure(fg_color=ROW_HOVER))
        frame.bind("<Leave>", lambda _: frame.configure(fg_color=ROW))
        return frame

    def wrapping_label(self, master, text: str, color: str = TEXT, size: int = 13) -> ctk.CTkLabel:
        """Add a label whose text wraps to the card's width."""
        label = ctk.CTkLabel(
            master,
            text=text,
            text_color=color,
            font=font(size),
            justify="left",
            anchor="w",
            wraplength=self._wrap_width(),
        )
        self._wrapping.append(label)
        return label

    def _wrap_width(self) -> int:
        return max(200, self.winfo_width() - 70)

    def _rewrap(self, _event=None) -> None:
        width = self._wrap_width()
        for label in self._wrapping:
            try:
                label.configure(wraplength=width)
            except Exception:
                pass


class Tile(ctk.CTkFrame):
    """A small stat box in the top row."""

    def __init__(self, master, title: str):
        """Make a tile labelled `title`."""
        super().__init__(master, fg_color=CARD, border_color=BORDER, border_width=1, corner_radius=14)
        ctk.CTkLabel(self, text=title.upper(), text_color=FAINT, font=font(10, "bold")).pack(anchor="w", padx=16, pady=(12, 0))
        self.value = ctk.CTkLabel(self, text="—", text_color=TEXT, font=font(19, "bold"), anchor="w")
        self.value.pack(anchor="w", fill="x", padx=16)
        self.extra = ctk.CTkFrame(self, fg_color="transparent", height=6)
        self.extra.pack(fill="x", padx=16)
        self.sub = ctk.CTkLabel(self, text="", text_color=MUTED, font=font(11), anchor="w")
        self.sub.pack(anchor="w", fill="x", padx=16, pady=(0, 12))

    def show(self, value: str, sub: str = "", color: str = TEXT) -> None:
        """Show a value, a line under it, and the value's color."""
        self.value.configure(text=value, text_color=color)
        self.sub.configure(text=sub)


def font(size: int, weight: str = "normal") -> ctk.CTkFont:
    """Return a font in the dashboard's typeface."""
    return ctk.CTkFont(family="Segoe UI", size=size, weight=weight)


def pill(master, text: str, color: str) -> ctk.CTkLabel:
    """A small colored tag."""
    return ctk.CTkLabel(
        master,
        text=f" {text} ",
        text_color=BG,
        fg_color=color,
        corner_radius=6,
        font=font(9, "bold"),
        height=18,
    )


# ----- The window ----------------------------------------------------------------


class Dashboard(ctk.CTk):
    """The dashboard window: status tiles on top, cards below."""

    def __init__(self):
        """Build the window and start refreshing it."""
        super().__init__(fg_color=BG)
        ctk.set_appearance_mode("dark")
        self.title("NOVA Dashboard")
        self.geometry("1400x880")
        self.minsize(1100, 700)

        # Header: name, online dot, last refresh.
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=24, pady=(18, 10))
        ctk.CTkLabel(header, text="NOVA", text_color=TEXT, font=font(26, "bold")).pack(side="left")
        self.online = ctk.CTkLabel(header, text="", font=font(12), text_color=MUTED)
        self.online.pack(side="left", padx=14, pady=(6, 0))
        self.refreshed = ctk.CTkLabel(header, text="", font=font(11), text_color=FAINT)
        self.refreshed.pack(side="right", pady=(6, 0))

        # Top row of stat tiles.
        tiles = ctk.CTkFrame(self, fg_color="transparent")
        tiles.pack(fill="x", padx=18)
        self.tiles = {}
        for column, (key, title) in enumerate(
            [
                ("state", "Sleep"),
                ("mood", "Mood"),
                ("status", "Discord status"),
                ("activity", "Right now"),
                ("model", "Model"),
            ]
        ):
            tile = Tile(tiles, title)
            tile.grid(row=0, column=column, sticky="nsew", padx=6, pady=6)
            tiles.grid_columnconfigure(column, weight=1, uniform="tiles")
            self.tiles[key] = tile
        self.energy = ctk.CTkProgressBar(
            self.tiles["mood"].extra, height=6, progress_color=GREEN, fg_color=ROW, corner_radius=3
        )
        self.energy.pack(fill="x", pady=(4, 2))
        self.energy.set(0)

        # Cards: 3 columns x 2 rows.
        grid = ctk.CTkFrame(self, fg_color="transparent")
        grid.pack(fill="both", expand=True, padx=18, pady=(6, 18))
        self.cards = {
            "messages": Card(grid, "Recent Messages Sent", "NOVA hasn't said anything yet."),
            "memories": Card(grid, "Recent Memories", "No memories yet."),
            "servers": Card(grid, "Server List", "No servers yet. Is the bot running?"),
            "sleep": Card(grid, "Sleep Schedule", "Sleep is turned off in config.yaml."),
            "followups": Card(
                grid, "Follow-ups Planned", "Nothing planned. She adds these when people mention upcoming things."
            ),
            "people": Card(grid, "People She Knows", "No notes on anyone yet."),
        }
        for index, card in enumerate(self.cards.values()):
            card.grid(row=index // 3, column=index % 3, sticky="nsew", padx=6, pady=6)
        for column in range(3):
            grid.grid_columnconfigure(column, weight=1, uniform="cards")
        for row in range(2):
            grid.grid_rowconfigure(row, weight=1, uniform="rows")

        self.refresh()

    # ----- Refreshing -----------------------------------------------------------

    def refresh(self) -> None:
        """Re-read NOVA's files and update everything, then schedule the next refresh."""
        try:
            status = read_json(STATUS_PATH, {})
            store = read_json(SERVER_STORE_PATH, None)
            if store is not None:
                self._store = store
            store = getattr(self, "_store", {})
            me = f"@{status.get('username') or 'NOVA-AI'}"

            self.show_status(status)
            self.show_messages(store, me)
            self.show_memories()
            self.show_servers(store, me)
            self.show_sleep(status)
            self.show_followups()
            self.show_people()
            self.refreshed.configure(text=f"Updated {datetime.now():%H:%M:%S}")
        except Exception as error:  # Keep the window alive no matter what.
            self.refreshed.configure(text=f"Refresh failed: {error!r}")
        self.after(REFRESH_MS, self.refresh)

    def show_status(self, status: dict) -> None:
        """Update the top row of tiles from status.json."""
        updated = parse_time(status.get("updated"))
        online = updated is not None and datetime.now() - updated < OFFLINE_AFTER
        if online:
            self.online.configure(text=f"●  Online as @{status.get('username') or '?'}", text_color=GREEN)
        elif updated:
            self.online.configure(text=f"●  Bot offline (last seen {ago(updated)})", text_color=RED)
        else:
            self.online.configure(text="●  Waiting for the bot to start…", text_color=FAINT)
        dim = (lambda color: color) if online else (lambda _color: FAINT)

        self._show_sleep(status, dim)
        self._show_mood(status, dim)
        self.tiles["status"].show(short(status.get("discord_status") or "None", 26), "Changes every hour or two", dim(TEXT))
        self._show_activity(status, dim)
        self._show_model(status, dim)

    def _show_sleep(self, status: dict, dim: Callable[[str], str]) -> None:
        state, color = STATE_LOOK.get(str(status.get("state")), ("Unknown", MUTED))
        wake = parse_time(status.get("wake_up"))
        bed = parse_time(status.get("bedtime"))
        if status.get("state") in ("asleep", "woken") and wake:
            sub = f"Wakes up at {wake:%H:%M}"
        elif status.get("state") == "bedtime" and bed:
            sub = f"Bedtime was {bed:%H:%M}"
        else:
            sub = "Pings wake her at night"
        self.tiles["state"].show(state, sub, dim(color))

    def _show_mood(self, status: dict, dim: Callable[[str], str]) -> None:
        mood, energy = status.get("mood"), status.get("energy")
        if mood:
            self.tiles["mood"].show(f"{MOOD_EMOJI.get(mood, '')} {mood.title()}", f"Energy {energy}/100", dim(TEXT))
            level = (energy or 0) / 100
            self.energy.set(level)
            self.energy.configure(progress_color=GREEN if level > 0.6 else YELLOW if level > 0.3 else RED)
        else:
            self.tiles["mood"].show("—", "Moods are off" if status else "", dim(TEXT))
            self.energy.set(0)

    def _show_activity(self, status: dict, dim: Callable[[str], str]) -> None:
        if status.get("dreaming"):
            activity, sub, color = "Dreaming", "Tidying up today's memories", PURPLE
        elif status.get("thinking"):
            activity, sub, color = "Thinking", "Working on a reply", ACCENT
        elif status.get("afk_in"):
            activity, sub, color = "AFK", "Away from her phone", YELLOW
        else:
            activity, sub, color = "Idle", "Waiting for messages", TEXT
        started = parse_time(status.get("started"))
        if started:
            uptime = datetime.now() - started
            sub += f" · up {int(uptime.total_seconds() // 3600)}h {int(uptime.total_seconds() % 3600 // 60)}m"
        self.tiles["activity"].show(activity, sub, dim(color))

    def _show_model(self, status: dict, dim: Callable[[str], str]) -> None:
        model = status.get("model") or "Not connected"
        sub = status.get("lm_studio") or ""
        if status.get("can_see_images"):
            sub += "  ·  👁 sees images"
        self.tiles["model"].show(short(model.split("/")[-1], 24), sub, dim(TEXT))

    def show_messages(self, store: dict, me: str) -> None:
        """List the most recent messages NOVA sent."""
        sent = []
        for server, channels in store.items():
            for channel, messages in channels.items():
                for message in messages:
                    if message.get("username") == me:
                        where = channel if server == DM_SECTION else f"#{channel}"
                        sent.append(
                            (
                                message.get("time_sent", ""),
                                where,
                                server,
                                message.get("content", ""),
                                len(message.get("images") or []),
                            )
                        )
        sent.sort(reverse=True)
        sent = sent[:40]
        today = datetime.now().date()
        count_today = sum(1 for s in sent if (utc_to_local(s[0]) or datetime.min).date() == today)

        card = self.cards["messages"]
        card.set_chip(f"{count_today} today")
        if not card.needs_update(sent):
            return
        if not sent:
            card.empty()
        for time_sent, where, server, content, images in sent:
            row = card.row()
            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x", padx=12, pady=(8, 0))
            label = "DM with " + where if server == DM_SECTION else f"{where}  ·  {server}"
            ctk.CTkLabel(top, text=short(label, 48), text_color=ACCENT, font=font(11, "bold")).pack(side="left")
            ctk.CTkLabel(top, text=ago(utc_to_local(time_sent)), text_color=FAINT, font=font(11)).pack(side="right")
            text = content or ("(GIF/image)" if images else "(empty)")
            card.wrapping_label(row, text).pack(fill="x", padx=12, pady=(2, 9))

    def show_memories(self) -> None:
        """List NOVA's most important and newest memories."""
        memories, total, archived = read_memories()
        card = self.cards["memories"]
        card.set_chip(f"{total} saved · {archived} archived")
        if not card.needs_update(memories):
            return
        if not memories:
            card.empty()
        for memory in memories:
            row = card.row()
            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x", padx=12, pady=(8, 0))
            name, color = MEMORY_LOOK.get(memory["type"], (memory["type"], MUTED))
            pill(top, name, color).pack(side="left")
            stars = "★" * int(memory.get("importance") or 0)
            ctk.CTkLabel(top, text=stars, text_color=YELLOW, font=font(11)).pack(side="left", padx=8)
            private = [t for t in memory["tags"] if str(t).startswith("private:")]
            if private:
                ctk.CTkLabel(top, text=f"🔒 {private[0][8:]}", text_color=MUTED, font=font(11)).pack(side="left")
            ctk.CTkLabel(top, text=ago(parse_time(memory.get("updated_at"))), text_color=FAINT, font=font(11)).pack(
                side="right"
            )
            card.wrapping_label(row, memory["content"]).pack(fill="x", padx=12, pady=(2, 0))
            tags = [t for t in memory["tags"] if not str(t).startswith("private:")]
            if tags:
                ctk.CTkLabel(row, text="  ".join(f"#{t}" for t in tags), text_color=FAINT, font=font(11), anchor="w").pack(
                    fill="x", padx=12
                )
            ctk.CTkFrame(row, fg_color="transparent", height=6).pack()

    def show_servers(self, store: dict, me: str) -> None:
        """List the servers and channels NOVA can see."""
        servers = []
        for server, channels in store.items():
            rows = []
            for channel, messages in channels.items():
                people = [m for m in messages if m.get("username") != me]
                last = messages[-1].get("time_sent") if messages else None
                mine = len(messages) - len(people)
                rows.append((last or "", channel, len(messages), mine))
            rows.sort(reverse=True)
            servers.append((server == DM_SECTION, server, rows))
        servers.sort()  # Servers first, DMs last.

        card = self.cards["servers"]
        count = sum(1 for s in servers if not s[0])
        card.set_chip(f"{count} server{'' if count == 1 else 's'}")
        if not card.needs_update(servers):
            return
        if not servers:
            card.empty()
        for is_dm, server, rows in servers:
            ctk.CTkLabel(
                card.body,
                text=("💬  " if is_dm else "🏠  ") + server,
                text_color=TEXT,
                font=font(13, "bold"),
                anchor="w",
            ).pack(fill="x", padx=8, pady=(10, 4))
            for last, channel, count, mine in rows:
                row = card.row()
                inner = ctk.CTkFrame(row, fg_color="transparent")
                inner.pack(fill="x", padx=12, pady=7)
                name = channel if is_dm else f"#{channel}"
                ctk.CTkLabel(inner, text=short(name, 30), text_color=TEXT if count else FAINT, font=font(12)).pack(side="left")
                when = ago(utc_to_local(last)) if last else "no messages"
                ctk.CTkLabel(inner, text=when, text_color=FAINT, font=font(11)).pack(side="right")
                if count:
                    ctk.CTkLabel(inner, text=f"{count} msgs · {mine} hers   ", text_color=MUTED, font=font(11)).pack(
                        side="right"
                    )

    def show_sleep(self, status: dict) -> None:
        """Show NOVA's sleep schedule for the coming week."""
        nights = sleep_nights(status)
        card = self.cards["sleep"]
        changed = sum(1 for n in nights if n["changed"])
        card.set_chip(f"{changed} changed by NOVA" if changed else "default schedule")
        if not card.needs_update(nights):
            return
        if not nights:
            card.empty()
        for night in nights:
            row = card.row()
            inner = ctk.CTkFrame(row, fg_color="transparent")
            inner.pack(fill="x", padx=12, pady=9)
            color = ACCENT if night["label"] == "Tonight" else TEXT
            ctk.CTkLabel(inner, text=night["label"], text_color=color, font=font(13, "bold"), width=90, anchor="w").pack(
                side="left"
            )
            ctk.CTkLabel(inner, text=night["date"], text_color=FAINT, font=font(11), width=50, anchor="w").pack(side="left")
            if night["bed"] is None:
                times = "No bedtime 🎉"
            else:
                hours = (night["wake"] - night["bed"]).total_seconds() / 3600
                times = f"🌙 {night['bed']:%H:%M} → ☀️ {night['wake']:%H:%M}  ({hours:.0f}h)"
            ctk.CTkLabel(inner, text=times, text_color=TEXT, font=font(12)).pack(side="left", padx=6)
            if night["now"] or night["changed"]:
                tags = ctk.CTkFrame(row, fg_color="transparent")
                tags.pack(fill="x", padx=12, pady=(0, 9))
                inner.pack_configure(pady=(9, 4))
                if night["now"]:
                    pill(tags, "SLEEP TIME NOW", PURPLE).pack(side="left", padx=(0, 6))
                if night["changed"]:
                    pill(tags, "CHANGED BY NOVA", ORANGE).pack(side="left")

    def show_followups(self) -> None:
        """List the follow-ups NOVA has planned."""
        items = read_json(FOLLOW_UPS_PATH, [])
        items = sorted(items, key=lambda item: item.get("due", ""))
        card = self.cards["followups"]
        card.set_chip(f"{len(items)} planned")
        if not card.needs_update(items):
            return
        if not items:
            card.empty()
        for item in items:
            row = card.row()
            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x", padx=12, pady=(8, 0))
            who = f"@{item.get('username', '?')}" + ("  (DM)" if item.get("dm_with") else "")
            ctk.CTkLabel(top, text=who, text_color=ACCENT, font=font(12, "bold")).pack(side="left")
            due = parse_time(item.get("due"))
            if due:
                when = f"{due:%a %b %d, %H:%M}  ·  {in_time(due) if due > datetime.now() else 'due now'}"
                ctk.CTkLabel(top, text=when, text_color=FAINT, font=font(11)).pack(side="right")
            card.wrapping_label(row, f"Ask about: {item.get('about', '')}").pack(fill="x", padx=12, pady=(2, 9))

    def show_people(self) -> None:
        """List the people NOVA has notes about."""
        profiles = read_json(PEOPLE_PATH, {})
        people = sorted(profiles.values(), key=lambda p: p.get("last_seen") or "", reverse=True)
        card = self.cards["people"]
        card.set_chip(f"{len(people)} people")
        if not card.needs_update(people):
            return
        if not people:
            card.empty()
        for person in people:
            row = card.row()
            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x", padx=12, pady=(8, 0))
            name = f"@{person.get('username', '?')}"
            ctk.CTkLabel(top, text=name, text_color=TEXT, font=font(13, "bold")).pack(side="left")
            if person.get("nickname"):
                ctk.CTkLabel(top, text=f"“{person['nickname']}”", text_color=MUTED, font=font(12)).pack(side="left", padx=6)
            seen = parse_time(person.get("last_seen"))
            ctk.CTkLabel(top, text=f"seen {ago(seen)}" if seen else "", text_color=FAINT, font=font(11)).pack(side="right")
            notes = list(person.get("notes") or [])
            private = list(person.get("private_notes") or [])
            if notes:
                card.wrapping_label(row, " · ".join(notes), MUTED, 12).pack(fill="x", padx=12, pady=(2, 0))
            if private:
                card.wrapping_label(row, "🔒 " + " · ".join(private), MUTED, 12).pack(fill="x", padx=12, pady=(2, 0))
            if not notes and not private:
                ctk.CTkLabel(row, text="No notes yet", text_color=FAINT, font=font(11), anchor="w").pack(fill="x", padx=12)
            ctk.CTkFrame(row, fg_color="transparent", height=6).pack()


if __name__ == "__main__":
    Dashboard().mainloop()
