"""NOVA's dashboard as a web app: the same pages as dashboard.py, in a browser.

In Docker it runs next to the bot (see compose.yaml). Without Docker, run:
    python webapp.py
and open http://localhost:8080.

Like the desktop dashboard it only reads NOVA's files, except for memories,
which can be added, edited and deleted. The pages show private things (DMs and
notes about people), so without DASHBOARD_PASSWORD it only answers to this computer.
"""

import base64
import binascii
import hmac
import ipaddress
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from aiohttp import web
from dotenv import load_dotenv

from classes.dashboard_data import (
    DM_SECTION,
    OFFLINE_AFTER,
    ago,
    collect_sent,
    day_label,
    in_time,
    keep_text,
    parse_time,
    read_memories,
    sleep_nights,
    utc_to_local,
)
from classes.memory import MemoryManager, MemoryType
from constants import (
    FOLLOW_UPS_PATH,
    IN_DOCKER,
    MEMORY_DB_PATH,
    PEOPLE_PATH,
    PROJECT_DIR,
    SERVER_STORE_PATH,
    STATUS_PATH,
)

WEB_FOLDER = PROJECT_DIR / "web"
LOCAL_NAMES = ("localhost", "127.0.0.1", "::1")
PASSWORD: web.AppKey[str] = web.AppKey("password", str)
Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}

# How each state looks: label and color name (see web/style.css).
STATES = {
    "awake": ("Awake", "green"),
    "bedtime": ("Past Bedtime", "orange"),
    "asleep": ("Asleep", "indigo"),
    "woken": ("Woken Up", "yellow"),
}
MOODS = {"chill": "teal", "happy": "yellow", "bored": "gray", "tired": "indigo", "grumpy": "red", "hyped": "pink"}
MEMORY_NAMES = {"quick_note": "Note", "short_term": "Short-term", "long_term": "Long-term"}

# ----- Reading NOVA's files ---------------------------------------------------


class JsonFile:
    """A JSON file the bot writes, re-read only when it changes.

    The bot may be halfway through writing it, so if it can't be read, the last
    good contents are used instead of showing an empty page for a moment.
    """

    def __init__(self, path: Path, default: Any):
        """Remember which file to read.

        Args:
            path (Path): The file.
            default (Any): Its contents if it doesn't exist.
        """
        self.path = path
        self.default = default
        self._data = default
        self._stamp: Optional[tuple[int, int]] = None

    def read(self) -> Any:
        """Return the file's latest contents.

        Returns:
            Any: The parsed JSON, or the default if there's no such file.
        """
        try:
            stat = self.path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if stamp != self._stamp:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
                self._stamp = stamp
        except FileNotFoundError:
            self._data, self._stamp = self.default, None
        except (OSError, ValueError):
            pass
        return self._data


STATUS = JsonFile(STATUS_PATH, {})
STORE = JsonFile(SERVER_STORE_PATH, {})
FOLLOW_UPS = JsonFile(FOLLOW_UPS_PATH, [])
PEOPLE = JsonFile(PEOPLE_PATH, {})

# ----- The pages ------------------------------------------------------------------


def plural(count: int, word: str, many: str = "") -> str:
    """Write a count with its word.

    Args:
        count (int): How many.
        word (str): The singular word.
        many (str): The plural, if it isn't just the word with an "s".

    Returns:
        str: Like "1 server" or "3 servers".
    """
    return f"{count} {word if count == 1 else many or word + 's'}"


def connection_view(status: dict) -> dict:
    """Say whether the bot is running.

    Args:
        status (dict): The contents of status.json.

    Returns:
        dict: "online", a short "label", its "color" and a longer "detail".
    """
    updated = parse_time(status.get("updated"))
    if updated is None:
        return {"online": False, "label": "Not started", "color": "gray", "detail": "Waiting for the bot to start…"}
    if datetime.now() - updated < OFFLINE_AFTER:
        name = status.get("username") or "?"
        return {"online": True, "label": "Online", "color": "green", "detail": f"Online as @{name}"}
    detail = f"The bot isn't running. Last seen {ago(updated)}."
    return {"online": False, "label": "Offline", "color": "red", "detail": detail}


def countdown(status: dict, until: Optional[datetime], label: str) -> dict:
    """Make the part of a tile that counts down to when NOVA is back.

    Args:
        status (dict): The contents of status.json.
        until (Optional[datetime]): The local time she's back.
        label (str): What to show before the time that's left, like "Back in".

    Returns:
        dict: "countdown" with the "label" and "until" (in milliseconds, for JavaScript), or {} if she
        isn't gone or the bot isn't running.
    """
    if until is None or until <= datetime.now() or not connection_view(status)["online"]:
        return {}
    return {"countdown": {"label": label, "until": int(until.timestamp() * 1000)}}


def sleep_tile(status: dict) -> dict:
    """Describe whether NOVA is awake.

    Args:
        status (dict): The contents of status.json.

    Returns:
        dict: The tile's "title", "value", "sub" and "color".
    """
    state = status.get("state")
    value, color = STATES.get(str(state), ("Unknown", "gray"))
    wake, bed = parse_time(status.get("wake_up")), parse_time(status.get("bedtime"))
    sub, extra = "Pings wake her at night", {}
    if state == "asleep":
        extra = countdown(status, wake, "Wakes up in")
    if state in ("asleep", "woken") and wake:
        sub = f"Wakes up at {wake:%H:%M}"
    elif state == "bedtime" and bed:
        sub = f"Bedtime was {bed:%H:%M}"
    return {"title": "Sleep", "value": value, "sub": sub, "color": color, **extra}


def mood_tile(status: dict) -> dict:
    """Describe NOVA's mood and energy.

    Args:
        status (dict): The contents of status.json.

    Returns:
        dict: The tile, with "energy" (0 to 100) if moods are on.
    """
    mood = status.get("mood")
    if not mood:
        return {"title": "Mood", "value": "—", "sub": "Moods are off" if status else "", "color": "text"}
    energy = status.get("energy") or 0
    return {
        "title": "Mood",
        "value": str(mood).title(),
        "sub": f"Energy {energy}/100",
        "color": MOODS.get(mood, "text"),
        "energy": energy,
    }


def activity_tile(status: dict) -> dict:
    """Describe what NOVA is doing this minute, and for how long she's been running.

    Args:
        status (dict): The contents of status.json.

    Returns:
        dict: The tile.
    """
    value, sub, color = "Idle", "Waiting for messages", "text"
    away = countdown(status, parse_time(status.get("away_until")), "Back in")
    if away:
        value, sub, color = "Away", "Not looking at her phone", "yellow"
    elif status.get("dreaming"):
        value, sub, color = "Dreaming", "Tidying up today's memories", "purple"
    elif status.get("thinking"):
        value, sub, color = "Thinking", "Working on a reply", "blue"
    started = parse_time(status.get("started"))
    if started:
        minutes = int((datetime.now() - started).total_seconds() // 60)
        sub += f" · Up {minutes // 60}h {minutes % 60}m"
    return {"title": "Right Now", "value": value, "sub": sub, "color": color, **away}


def overview_view(status: dict, sent: list, nights: list, follow_ups: list, totals: tuple[int, int]) -> dict:
    """Build the Overview page.

    Args:
        status (dict): The contents of status.json.
        sent (list): NOVA's sent messages, from collect_sent.
        nights (list): Her coming nights, from sleep_nights.
        follow_ups (list): Her planned follow-ups, soonest first.
        totals (tuple[int, int]): How many memories she has, and how many people she has notes on.

    Returns:
        dict: The page's "tiles", "recent" and "coming" lists.
    """
    memories, people = totals
    model = str(status.get("model") or "Not connected").rsplit("/", maxsplit=1)[-1]
    backend = (status.get("connection") or "") + (" · Sees images" if status.get("can_see_images") else "")
    tiles = [
        sleep_tile(status),
        mood_tile(status),
        {
            "title": "Discord Status",
            "value": status.get("discord_status") or "None",
            "sub": "Changes every hour or two",
            "color": "text",
        },
        activity_tile(status),
        {
            "title": "Today",
            "value": plural(count_today(sent), "message"),
            "sub": f"{plural(memories, 'memory', 'memories')} · {plural(people, 'person', 'people')}",
            "color": "text",
        },
        {"title": "Model", "value": model, "sub": backend, "color": "text"},
    ]
    recent = [
        {
            "title": f"DM with {where}" if server == DM_SECTION else where,
            "detail": content or ("Photo" if images else "Empty message"),
            "when": ago(utc_to_local(time_sent)),
            "color": "green",
        }
        for time_sent, where, server, content, images in sent[:4]
    ]
    coming = []
    if nights and nights[0]["bed"] is not None:
        night = nights[0]
        coming.append(
            {
                "title": "Sleeping now" if night["now"] else "Bedtime",
                "detail": f"{night['bed']:%H:%M} – {night['wake']:%H:%M}",
                "when": night["label"],
                "color": "indigo",
            }
        )
    for item in follow_ups[:3]:
        coming.append(
            {
                "title": f"Ask @{item.get('username', '?')}",
                "detail": str(item.get("about", "")),
                "when": due_text(parse_time(item.get("due"))),
                "color": "orange",
            }
        )
    return {"tiles": tiles, "recent": recent, "coming": coming}


def count_today(sent: list) -> int:
    """Count the messages NOVA sent today.

    Args:
        sent (list): Her sent messages, from collect_sent.

    Returns:
        int: How many were sent today.
    """
    today = datetime.now().date()
    return sum(1 for message in sent if (utc_to_local(message[0]) or datetime.min).date() == today)


def due_text(due: Optional[datetime]) -> str:
    """Say when a follow-up is due.

    Args:
        due (Optional[datetime]): The local time, or None.

    Returns:
        str: Like "in 2h" or "Due now" ("" for None).
    """
    if due is None:
        return ""
    return in_time(due) if due > datetime.now() else "Due now"


def messages_view(sent: list) -> dict:
    """Build the Messages page, grouped by day.

    Args:
        sent (list): NOVA's sent messages, newest first.

    Returns:
        dict: The page's "subtitle", "count" and "groups".
    """
    groups: list[dict] = []
    for time_sent, where, server, content, images in sent:
        when = utc_to_local(time_sent)
        heading = day_label(when)
        if not groups or groups[-1]["title"] != heading:
            groups.append({"title": heading, "rows": []})
        groups[-1]["rows"].append(
            {
                "title": f"DM with {where}" if server == DM_SECTION else f"{where} · {server}",
                "when": f"{when:%H:%M}" if when else "",
                "text": content or ("Photo" if images else "Empty message"),
            }
        )
    today = count_today(sent)
    return {"subtitle": f"{today} sent today", "count": today, "groups": groups}


def memories_view(memories: list[dict], total: int, archived: int) -> dict:
    """Build the Memories page.

    Args:
        memories (list[dict]): NOVA's memories, newest first.
        total (int): How many she has.
        archived (int): How many are archived.

    Returns:
        dict: The page's "subtitle", "count" and "items".
    """
    items = [
        {
            "id": memory["id"],
            "type": memory["type"],
            "content": memory["content"],
            "tags": [str(tag) for tag in memory["tags"]],
            "importance": min(max(int(memory.get("importance") or 1), 1), 5),
            "updated_at": memory["updated_at"],
            "when": ago(parse_time(memory["updated_at"])),
        }
        for memory in memories
    ]
    return {"subtitle": f"{total} saved · {archived} archived", "count": total, "items": items}


def servers_view(store: dict, me: str) -> dict:
    """Build the Servers page: every channel, most recently active first.

    Args:
        store (dict): The server store.
        me (str): NOVA's username with @.

    Returns:
        dict: The page's "subtitle", "count" and "groups" (servers first, DMs last).
    """
    groups = []
    for server in sorted(store, key=lambda name: (name == DM_SECTION, name)):
        rows = []
        for channel, messages in store[server].items():
            last = (messages[-1].get("time_sent") or "") if messages else ""
            mine = sum(1 for message in messages if message.get("username") == me)
            detail = f"{plural(len(messages), 'message')} · {mine} hers · {ago(utc_to_local(last))}"
            rows.append((last, channel if server == DM_SECTION else f"# {channel}", detail if messages else "No messages"))
        rows.sort(reverse=True)
        groups.append({"title": server, "rows": [{"title": title, "when": detail} for _, title, detail in rows]})
    count = sum(1 for server in store if server != DM_SECTION)
    return {"subtitle": plural(count, "server"), "count": count, "groups": groups}


def sleep_view(nights: list[dict]) -> dict:
    """Build the Sleep page.

    Args:
        nights (list[dict]): NOVA's coming nights, from sleep_nights.

    Returns:
        dict: The page's "subtitle" and "nights".
    """
    rows = []
    for night in nights:
        times, hours = "No bedtime", ""
        if night["bed"] is not None:
            times = f"{night['bed']:%H:%M} – {night['wake']:%H:%M}"
            hours = f"{(night['wake'] - night['bed']).total_seconds() / 3600:.0f}h"
        rows.append({**{key: night[key] for key in ("label", "date", "changed", "now")}, "times": times, "hours": hours})
    changed = sum(1 for night in nights if night["changed"])
    return {"subtitle": f"NOVA changed {plural(changed, 'night')}" if changed else "Normal schedule", "nights": rows}


def follow_ups_view(items: list[dict]) -> dict:
    """Build the Follow-ups page.

    Args:
        items (list[dict]): NOVA's planned follow-ups, soonest first.

    Returns:
        dict: The page's "subtitle", "count" and "items".
    """
    rows = []
    for item in items:
        due = parse_time(item.get("due"))
        about = str(item.get("about", ""))
        where = "in a DM" if item.get("dm_with") else "in the server"
        rows.append(
            {
                "title": about[:1].upper() + about[1:],
                "when": due_text(due),
                "late": due is not None and due <= datetime.now(),
                "detail": f"Ask @{item.get('username', '?')} {where}" + (f" · {due:%a %b %d, %H:%M}" if due else ""),
            }
        )
    return {"subtitle": f"{len(items)} planned", "count": len(items), "items": rows}


def people_view(profiles: dict) -> dict:
    """Build the People page, most recently seen first.

    Args:
        profiles (dict): The contents of people.json.

    Returns:
        dict: The page's "subtitle", "count" and "items".
    """
    people = sorted(profiles.values(), key=lambda person: person.get("last_seen") or "", reverse=True)
    items = []
    for person in people:
        seen = ago(parse_time(person.get("last_seen")))
        items.append(
            {
                "username": str(person.get("username", "?")),
                "nickname": person.get("nickname") or "",
                "seen": f"Seen {seen}" if seen else "",
                "notes": list(person.get("notes") or []),
                "private_notes": list(person.get("private_notes") or []),
            }
        )
    return {"subtitle": plural(len(items), "person", "people"), "count": len(items), "items": items}


def build_state() -> dict:
    """Read NOVA's files and build every page.

    Returns:
        dict: Everything the browser shows.
    """
    status = STATUS.read()
    store = STORE.read()
    me = f"@{status.get('username') or 'NOVA-AI'}"
    sent = collect_sent(store, me)
    nights = sleep_nights(status)
    follow_ups = sorted(FOLLOW_UPS.read(), key=lambda item: item.get("due") or "")
    people = people_view(PEOPLE.read())
    memories = memories_view(*read_memories())
    return {
        "updated": f"{datetime.now():%H:%M:%S}",
        "connection": connection_view(status),
        "memory_types": [{"value": kind, "label": name, "keep": keep_text(kind)} for kind, name in MEMORY_NAMES.items()],
        "pages": {
            "overview": overview_view(status, sent, nights, follow_ups, (memories["count"], people["count"])),
            "messages": messages_view(sent),
            "memories": memories,
            "servers": servers_view(store, me),
            "sleep": sleep_view(nights),
            "followups": follow_ups_view(follow_ups),
            "people": people,
        },
    }


# ----- Requests ---------------------------------------------------------------------


def error_response(status: int, message: str, **extra: Any) -> web.Response:
    """Make an error answer the page can show.

    Args:
        status (int): The HTTP status code.
        message (str): What went wrong, in plain words.
        **extra (Any): More fields for the page.

    Returns:
        web.Response: The answer.
    """
    return web.json_response({"error": message, **extra}, status=status)


def password_matches(header: str, password: str) -> bool:
    """Check the password a browser sent (any username is fine).

    Args:
        header (str): The Authorization header.
        password (str): The right password.

    Returns:
        bool: True if it's right.
    """
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        given = base64.b64decode(encoded, validate=True).partition(b":")[2]
    except (binascii.Error, ValueError):
        return False
    return hmac.compare_digest(given, password.encode())


def refusal(request: web.Request) -> Optional[web.Response]:
    """Decide whether to turn a request away.

    Args:
        request (web.Request): The request.

    Returns:
        Optional[web.Response]: The answer to send instead, or None if it's allowed.
    """
    password = request.app[PASSWORD]
    if password and not password_matches(request.headers.get("Authorization", ""), password):
        response = error_response(401, "Sign in with NOVA's dashboard password.")
        response.headers["WWW-Authenticate"] = 'Basic realm="NOVA", charset="UTF-8"'
        return response
    # Without a password, only answer to this computer's own names. This also stops
    # other websites from pointing their own domain name here to read the pages.
    if not password and request.url.host not in LOCAL_NAMES:
        return error_response(403, "Set DASHBOARD_PASSWORD in .env to open NOVA's dashboard from another address.")
    # Other websites can't send this header, so they can't change her memories.
    if request.method not in ("GET", "HEAD") and request.headers.get("X-Requested-With") != "nova":
        return error_response(403, "Changes can only be made from NOVA's dashboard.")
    return None


@web.middleware
async def guard(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Turn away requests that aren't allowed, and explain database problems.

    Args:
        request (web.Request): The request.
        handler (Handler): What answers it.

    Returns:
        web.StreamResponse: The answer.
    """
    response: Optional[web.StreamResponse] = None if request.path == "/healthz" else refusal(request)
    if response is None:
        try:
            response = await handler(request)
        except (sqlite3.Error, OSError) as error:
            response = error_response(503, f"Couldn't open NOVA's memories: {error}")
    response.headers.update(SECURITY_HEADERS)
    return response


async def index(_request: web.Request) -> web.FileResponse:
    """Send the page itself.

    Args:
        _request (web.Request): The request (unused).

    Returns:
        web.FileResponse: web/index.html.
    """
    return web.FileResponse(WEB_FOLDER / "index.html")


async def health(_request: web.Request) -> web.Response:
    """Tell Docker the web app is running.

    Args:
        _request (web.Request): The request (unused).

    Returns:
        web.Response: "ok".
    """
    return web.Response(text="ok")


async def get_state(_request: web.Request) -> web.Response:
    """Send everything the pages show.

    Args:
        _request (web.Request): The request (unused).

    Returns:
        web.Response: The result of build_state.
    """
    return web.json_response(build_state())


async def read_memory(request: web.Request) -> dict:
    """Read and check the memory sent by the editor.

    Args:
        request (web.Request): The request.

    Returns:
        dict: "content", "memory_type", "tags" and "importance", as MemoryManager takes them.

    Raises:
        ValueError: If something's missing or wrong, explained in plain words.
    """
    data = await request.json()
    if not isinstance(data, dict):
        raise ValueError("That isn't a memory.")
    content, tags, importance = data.get("content"), data.get("tags", []), data.get("importance", 1)
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Write what NOVA should remember first.")
    if data.get("type") not in MEMORY_NAMES:
        raise ValueError("Pick a kind of memory.")
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise ValueError("Tags should be a list of words.")
    if type(importance) is not int or not 1 <= importance <= 5:  # pylint: disable=unidiomatic-typecheck  # True is an int.
        raise ValueError("Importance should be 1 to 5.")
    return {
        "content": content.strip(),
        "memory_type": MemoryType(data["type"]),
        "tags": list(dict.fromkeys(tag.strip() for tag in tags if tag.strip())),
        "importance": importance,
    }


async def add_memory(request: web.Request) -> web.Response:
    """Save a new memory.

    Args:
        request (web.Request): The request, with the memory.

    Returns:
        web.Response: The new memory's "id", or what's wrong with it.
    """
    try:
        values = await read_memory(request)
    except ValueError as error:
        return error_response(400, str(error))
    return web.json_response({"id": MemoryManager(MEMORY_DB_PATH).store_memory(**values)}, status=201)


async def edit_memory(request: web.Request) -> web.Response:
    """Change a memory, unless the bot changed it while it was being edited.

    Args:
        request (web.Request): The request, with the memory and the "updated_at"
            it had when editing began (left out to overwrite it anyway).

    Returns:
        web.Response: The memory's "id"; or an error, with its "current" text on a conflict.
    """
    memory_id = int(request.match_info["id"])
    try:
        values = await read_memory(request)
    except ValueError as error:
        return error_response(400, str(error))
    seen = (await request.json()).get("updated_at")
    store = MemoryManager(MEMORY_DB_PATH)
    current = store.get_memory(memory_id)
    if current is None:
        return error_response(404, "NOVA archived or deleted this memory.")
    if seen is not None and seen != current["updated_at"]:
        return error_response(409, "NOVA changed this memory.", current=current["content"])
    store.update_memory(memory_id, **values)
    return web.json_response({"id": memory_id})


async def delete_memory(request: web.Request) -> web.Response:
    """Delete a memory. Like when NOVA deletes one, it's archived first.

    Args:
        request (web.Request): The request.

    Returns:
        web.Response: The memory's "id". Deleting one that's already gone is fine.
    """
    memory_id = int(request.match_info["id"])
    MemoryManager(MEMORY_DB_PATH).delete_memory(memory_id)
    return web.json_response({"id": memory_id})


def make_app(password: str = "") -> web.Application:
    """Build the web app.

    Args:
        password (str): The password to ask for, or "" to only answer to this computer.

    Returns:
        web.Application: The app, ready to run.
    """
    app = web.Application(middlewares=[guard])
    app[PASSWORD] = password
    app.router.add_get("/", index)
    app.router.add_get("/healthz", health)
    app.router.add_get("/api/state", get_state)
    app.router.add_post("/api/memories", add_memory)
    app.router.add_put(r"/api/memories/{id:\d{1,18}}", edit_memory)
    app.router.add_delete(r"/api/memories/{id:\d{1,18}}", delete_memory)
    app.router.add_static("/static", WEB_FOLDER)
    return app


def is_local(address: str) -> bool:
    """Check whether an address can only be reached from this computer.

    Args:
        address (str): The address the web app is opened on, like "127.0.0.1".

    Returns:
        bool: True if other devices can't reach it.
    """
    try:
        return address == "localhost" or ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def main() -> None:
    """Start the web app with the settings from .env."""
    load_dotenv(PROJECT_DIR / ".env")
    password = os.getenv("DASHBOARD_PASSWORD", "").strip()
    # In Docker this is the address compose.yaml opens the port on. If nothing says
    # which one that is, assume the worst: that everyone can reach it.
    address = os.getenv("DASHBOARD_BIND", "").strip() or ("0.0.0.0" if IN_DOCKER else "127.0.0.1")
    if not password and not is_local(address):
        sys.exit("NOVA's dashboard shows private chats. Set DASHBOARD_PASSWORD in .env to open it to other devices.")
    port = 8080 if IN_DOCKER else int(os.getenv("PORT", "").strip() or 8080)
    web.run_app(make_app(password), host="0.0.0.0" if IN_DOCKER else address, port=port, access_log=None)


if __name__ == "__main__":
    main()
