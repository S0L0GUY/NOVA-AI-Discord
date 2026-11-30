"""Small helpers shared by NOVA's agent, tools and dreams."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Union

import discord

# A channel NOVA can talk in: a server text channel or a DM.
ChatChannel = Union[discord.TextChannel, discord.DMChannel]

# Markers LM Studio / thinking models put around the model's reasoning.
_REASONING_END = re.compile(r"__LM_STUDIO_INTERNAL_LSEP_SYNTHETIC_REASONING_END_[0-9a-fA-F]+__|</think>")
_REASONING_START = re.compile(r"__LM_STUDIO_INTERNAL_LSEP_SYNTHETIC_REASONING_START_[0-9a-fA-F]+__|<think>")
# Plain text that starts like this is the model thinking out loud, not a reply.
_THINKING_OPENERS = (
    "i'll ",
    "i will ",
    "i should",
    "i need to",
    "i'm going to",
    "let me ",
    "the user",
    "okay, so",
    "ok so",
    "since ",
    "i think i'll",
    "i don't think i",
    "no response",
    "staying quiet",
    "i'll stay",
    "not responding",
)


def utc_now() -> datetime:
    """Return the current UTC time without a timezone, matching the server store's times."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def final_answer(text: str) -> str:
    """Return the part of the model's output after its reasoning ("" if it never finished thinking)."""
    parts = _REASONING_END.split(text)
    if len(parts) > 1:
        answer = parts[-1]
    elif _REASONING_START.search(text):
        return ""
    else:
        answer = text
    return answer.strip().strip('"').strip()


def looks_like_reply(answer: str) -> bool:
    """Check whether plain text from the model looks like a chat message, not silence or thinking."""
    lowered = answer.lower()
    if not answer or "(quiet)" in lowered or lowered.strip(".() ") in ("quiet", ""):
        return False
    return not lowered.startswith(_THINKING_OPENERS)


def dm_partner(channel: Any) -> Optional[str]:
    """Return the other person's username in a DM, or None in a server channel."""
    if getattr(channel, "guild", None) is not None:
        return None
    recipient = getattr(channel, "recipient", None)
    return recipient.name if recipient else "someone"


def my_name_in(channel: Any) -> str:
    """Return NOVA's username, in a server channel or a DM."""
    guild = getattr(channel, "guild", None)
    return guild.me.name if guild is not None else channel.me.name


def private_tag(username: str) -> str:
    """Return the memory tag that marks a memory as private to one person."""
    return f"private:{username.lower()}"


def can_see_memory(memory: dict, dm_with: Optional[str]) -> bool:
    """Check visibility: private memories (saved in a DM) only show up in DMs with that person."""
    private = [t.lower() for t in memory.get("tags") or [] if t.lower().startswith("private:")]
    if not private:
        return True
    return dm_with is not None and private_tag(dm_with) in private


def format_message(
    message: dict,
    my_name: str,
    image_numbers: dict[str, int],
    can_see: bool,
    number: Optional[int] = None,
) -> str:
    """Turn a stored message into one line of chat log, numbered if `number` is given."""
    author = message["username"]
    if author == f"@{my_name}":
        author += " (you)"
    line = f"[{message['time_sent']}] {author}: {message['content']}"
    if number is not None:
        line = f"#{number} {line}"
    for image in message.get("images") or []:
        image_number = image_numbers.get(image.get("path", ""))
        if image_number is not None:
            line += f" [image {image_number}]"
        elif can_see:
            line += " [image, seen earlier]"
        else:
            line += " [image]"
    return line


def split_tags(tags: str) -> list[str]:
    """Split a comma-separated tag list."""
    return [tag.strip() for tag in tags.split(",") if tag.strip()]


def memory_line(memory: dict) -> str:
    """Format a memory as one line of the prompt."""
    line = f"[id {memory['id']}, {memory['type']}, importance {memory['importance']}] {memory['content']}"
    if memory["tags"]:
        line += f" (tags: {', '.join(memory['tags'])})"
    return line


def people_in(messages: Iterable[dict], my_name: str) -> list[str]:
    """Return the usernames (without @) of the people in these messages, first appearance first."""
    people: list[str] = []
    for message in messages:
        name = message["username"].lstrip("@")
        if name != my_name and name not in people:
            people.append(name)
    return people


def messages_after(messages: list[dict], mark: Any, default_since: str) -> list[dict]:
    """Return the messages after a dream progress mark ({"time", "id"}), or after default_since."""
    if not isinstance(mark, dict):
        mark = {"time": mark or default_since, "id": None}
    since, last_id = mark.get("time") or default_since, mark.get("id")
    new = []
    for message in messages:
        sent = message.get("time_sent", "")
        if sent > since:
            new.append(message)
        elif sent == since and last_id and message.get("id") and message["id"] > last_id:
            new.append(message)  # Same second, but newer (Discord IDs only go up).
    return new


def load_json(path: Path, default: Any) -> Any:
    """Read a JSON file, or return `default` if it's missing or broken."""
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as error:
        print(f"Couldn't read {path}: {error}")
        return default


def save_json(path: Path, data: Any) -> None:
    """Write a JSON file, creating its folder if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=4, ensure_ascii=False)
