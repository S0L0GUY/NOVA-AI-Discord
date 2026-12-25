"""Small helpers shared by NOVA's agent, tools and dreams."""

import difflib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Union

import discord

log = logging.getLogger(__name__)

# A channel NOVA can talk in: a server text channel or a DM.
ChatChannel = Union[discord.TextChannel, discord.DMChannel]

# Markers thinking models put around the model's reasoning.
_REASONING_END = re.compile(r"</think>")
_REASONING_START = re.compile(r"<think>")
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
# A line copied from the chat log format: "[2026-11-30T04:59:05] @name: ..." or "#3 [...".
_LOG_LINE = re.compile(r"^\s*(#\d+\s*)?\[\d{4}-\d{2}-\d{2}[T ][\d:]+\]")


def utc_now() -> datetime:
    """Return the current UTC time without a timezone.

    Returns:
        datetime: The time now in UTC, timezone-naive, matching the server store's times.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def clock(now: datetime) -> str:
    """Return the day and time the way people say them.

    Args:
        now (datetime): The local time.

    Returns:
        str: Like "Wednesday 3:05 PM".
    """
    return f"{now:%A} {now.hour % 12 or 12}:{now:%M} {'AM' if now.hour < 12 else 'PM'}"


def time_line(now: datetime) -> str:
    """Tell NOVA the time, date and time zone, for her prompts.

    Args:
        now (datetime): The local time.

    Returns:
        str: Like "It's now Wednesday 3:05 PM where you are. Date: December 23, 2026. Time zone: UTC-0800."
    """
    zone = f"{now.astimezone():%z}"
    return f"It's now {clock(now)} where you are. Date: {now:%B} {now.day}, {now.year}. Time zone: UTC{zone}."


def _local_time(time_sent: str) -> str:
    """Convert a server store time to NOVA's local time, for the chat log.

    Args:
        time_sent (str): A UTC time without a timezone.

    Returns:
        str: Like "2026-12-23 15:05", or `time_sent` itself if it's broken.
    """
    try:
        sent = datetime.fromisoformat(time_sent).replace(tzinfo=timezone.utc)
        return sent.astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return time_sent


# The model saying that it used its memory tools, like "Saved that to my memories."
_SAVING_TALK = re.compile(r"\b(sav|add|updat|stor)(ed|ing)\b.*\bmemor(y|ies)\b")


def final_answer(text: str) -> str:
    """Return the part of the model's output after its reasoning.

    Args:
        text (str): Everything the model wrote, possibly including its thinking.

    Returns:
        str: The answer with surrounding quotes and spaces removed, or "" if the
        model started thinking and never finished.
    """
    parts = _REASONING_END.split(text)
    if len(parts) > 1:
        answer = parts[-1]
    elif _REASONING_START.search(text):
        return ""
    else:
        answer = text
    return answer.strip().strip('"').strip()


def looks_like_reply(answer: str) -> bool:
    """Check whether plain text from the model looks like a chat message.

    Silence markers like "(quiet)", chat log lines the model made up, and the
    model thinking out loud ("I'll ...", "the user ...") don't count.

    Args:
        answer (str): The model's plain-text output, after its reasoning.

    Returns:
        bool: True if the text could be posted as NOVA's reply.
    """
    lowered = answer.lower()
    if not answer or "(quiet)" in lowered or "<quiet>" in lowered or lowered.strip(".()<>[] ") in ("quiet", ""):
        return False
    if _LOG_LINE.match(answer):
        return False  # The model wrote a chat log line (often pretending to be someone else).
    if _SAVING_TALK.search(lowered):
        return False  # Talking about her memory tools, not to the chat.
    return not lowered.startswith(_THINKING_OPENERS)


def _normalize(text: str) -> str:
    """Simplify text for comparing messages.

    Args:
        text (str): The text to simplify.

    Returns:
        str: The text in lowercase, without apostrophes or punctuation, with
        single spaces between words.
    """
    text = re.sub(r"['’]", "", text.lower())  # "she's" and "shes" match.
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


def same_text(first: str, second: str) -> bool:
    """Check whether two texts are the same apart from capitals, punctuation and spacing.

    Args:
        first (str): One text.
        second (str): The other text.

    Returns:
        bool: True if they say the same thing word for word.
    """
    return _normalize(first) == _normalize(second)


def is_repeat(text: str, earlier: Iterable[str]) -> bool:
    """Check whether a text is (nearly) the same as one of NOVA's earlier messages.

    Very short texts ("lol", "yeah") are never counted as repeats.

    Args:
        text (str): The text NOVA wants to send.
        earlier (Iterable[str]): Her earlier messages.

    Returns:
        bool: True if the text is contained in, contains, or is at least 80%
        similar to an earlier message.
    """
    new = _normalize(text)
    if len(new) < 15:
        return False
    for old_text in earlier:
        old = _normalize(old_text)
        if len(old) < 15:
            continue
        if new in old or (len(old) >= 25 and old in new):
            return True
        if difflib.SequenceMatcher(None, new, old).ratio() >= 0.8:
            return True
    return False


def mentions_self(text: str, my_name: str) -> bool:
    """Check whether text @mentions NOVA herself, which means she'd be talking to herself.

    Args:
        text (str): The text to check.
        my_name (str): NOVA's username, without the @.

    Returns:
        bool: True if the text contains "@" followed by her username.
    """
    return bool(my_name) and re.search(rf"@{re.escape(my_name)}(?![\w.])", text, re.IGNORECASE) is not None


def dm_partner(channel: Any) -> Optional[str]:
    """Return the other person's username in a DM.

    Args:
        channel (Any): A server channel or a DM channel.

    Returns:
        Optional[str]: The other person's username ("someone" if Discord doesn't
        say), or None in a server channel.
    """
    if getattr(channel, "guild", None) is not None:
        return None
    recipient = getattr(channel, "recipient", None)
    return recipient.name if recipient else "someone"


# "join the vc", "hop on call", "get in voice", "join back"...
_JOIN_VOICE = re.compile(
    r"\b(?:join|hop|get|come|jump|pull up)\b[^.!?\n]{0,30}\b(?:vc|voice|call)\b|\bjoin back\b|\bvc with (?:me|us)\b",
    re.IGNORECASE,
)


def wants_me_in_voice(text: str) -> bool:
    """Check whether a message looks like it asks someone to get in a voice chat.

    Args:
        text (str): The message.

    Returns:
        bool: True if it does.
    """
    return bool(_JOIN_VOICE.search(text))


def my_name_in(channel: Any) -> str:
    """Return NOVA's username, in a server channel or a DM.

    Args:
        channel (Any): A server channel or a DM channel.

    Returns:
        str: NOVA's username, without the @.
    """
    guild = getattr(channel, "guild", None)
    return guild.me.name if guild is not None else channel.me.name


def private_tag(username: str) -> str:
    """Return the memory tag that marks a memory as private to one person.

    Args:
        username (str): The person the memory is private to.

    Returns:
        str: The tag, like "private:alice".
    """
    return f"private:{username.lower()}"


def can_see_memory(memory: dict, dm_with: Optional[str]) -> bool:
    """Check whether a memory may be shown in the current conversation.

    Private memories (saved in a DM) only show up in DMs with that person.

    Args:
        memory (dict): A memory, with its "tags".
        dm_with (Optional[str]): The person NOVA is in a DM with, or None in a server.

    Returns:
        bool: True if the memory may be shown.
    """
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
    """Turn a stored message into one line of the chat log.

    Args:
        message (dict): A message from the server store.
        my_name (str): NOVA's username, so her own messages are marked "(you)".
        image_numbers (dict[str, int]): Image paths attached to this prompt,
            mapped to their numbers ([image 1], [image 2], ...).
        can_see (bool): Whether the model can see images.
        number (Optional[int]): The line's number (#1, #2, ...), or None for no number.

    Returns:
        str: The line, like "#3 [2026-11-29 20:30] @alice: hi [image 1]", in local time.
    """
    author = message["username"]
    if author == f"@{my_name}":
        author += " (you)"
    line = f"[{_local_time(message['time_sent'])}] {author}: {message['content']}"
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
    """Split a comma-separated tag list.

    Args:
        tags (str): Tags like "games, minecraft".

    Returns:
        list[str]: The tags without spaces around them, leaving out empty ones.
    """
    return [tag.strip() for tag in tags.split(",") if tag.strip()]


def memory_line(memory: dict) -> str:
    """Format a memory as one line of the prompt.

    Args:
        memory (dict): A memory with its "id", "type", "importance", "content" and "tags".

    Returns:
        str: The line, like "[id 4, long_term, importance 3] likes cats (tags: pets)".
    """
    line = f"[id {memory['id']}, {memory['type']}, importance {memory['importance']}] {memory['content']}"
    if memory["tags"]:
        line += f" (tags: {', '.join(memory['tags'])})"
    return line


def people_in(messages: Iterable[dict], my_name: str) -> list[str]:
    """Return the people who wrote these messages.

    Args:
        messages (Iterable[dict]): Messages from the server store.
        my_name (str): NOVA's username, so she isn't included.

    Returns:
        list[str]: Usernames (without @), in order of first appearance.
    """
    people: list[str] = []
    for message in messages:
        name = message["username"].lstrip("@")
        if name != my_name and name not in people:
            people.append(name)
    return people


def messages_after(messages: list[dict], mark: Any, default_since: str) -> list[dict]:
    """Return the messages after a dream progress mark.

    Args:
        messages (list[dict]): Messages from the server store, oldest first.
        mark (Any): Where NOVA's dreams got up to: a dict with "time" and "id",
            an older plain time string, or None.
        default_since (str): The time to use if there's no mark.

    Returns:
        list[dict]: The messages sent after the mark, oldest first.
    """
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
    """Read a JSON file.

    Args:
        path (Path): The file to read.
        default (Any): What to return if the file is missing or broken.

    Returns:
        Any: The file's contents, or `default`.
    """
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as error:
        log.warning("Couldn't read %s: %s", path, error)
        return default


def save_json(path: Path, data: Any) -> None:
    """Write a JSON file, creating its folder if needed.

    Args:
        path (Path): The file to write.
        data (Any): What to save; must be JSON-serialisable.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=4, ensure_ascii=False)
