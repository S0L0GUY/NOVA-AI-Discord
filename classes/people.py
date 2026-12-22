"""What NOVA knows about each person: nickname, notes, and when she last saw them."""

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger(__name__)

# Most notes kept per person; the oldest are dropped first.
MAX_NOTES = 12


class People:
    """Per-person profiles, saved to a JSON file.

    Each profile has a nickname, notes anyone can see, private notes (from DMs
    with that person, only shown in those DMs), and when NOVA last saw them and
    last talked with them.
    """

    def __init__(self, path: Path):
        """Load what NOVA knows about people from a JSON file, if it exists.

        Args:
            path (Path): Where the people notes are saved.
        """
        self.path = Path(path)
        self.profiles: dict[str, dict] = {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.profiles = {str(k).lower(): dict(v) for k, v in data.items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as error:
            log.warning("Couldn't read %s, starting with no people notes: %s", self.path.name, error)

    # ----- Reading ---------------------------------------------------------

    def get(self, username: str) -> Optional[dict]:
        """Return what NOVA knows about someone.

        Args:
            username (str): Their username (with or without @, any case).

        Returns:
            Optional[dict]: Their profile, or None if she doesn't know them.
        """
        return self.profiles.get(_key(username))

    def describe(self, usernames: Iterable[str], dm_with: Optional[str], now: datetime, limit: int) -> list[str]:
        """Build prompt lines for the people NOVA knows something about.

        Private notes are only included in a DM with that person.

        Args:
            usernames (Iterable[str]): The people to describe, in order.
            dm_with (Optional[str]): The person NOVA is in a DM with, or None in a server.
            now (datetime): The current local time, for "you last talked ...".
            limit (int): The most people to describe.

        Returns:
            list[str]: One line per person, like "@alice (goes by Al): likes cats".
        """
        lines = []
        for username in usernames:
            profile = self.get(username)
            if not profile:
                continue
            notes = list(profile.get("notes") or [])
            if dm_with and _key(dm_with) == _key(username):
                notes += profile.get("private_notes") or []
            nickname = profile.get("nickname")
            if not notes and not nickname:
                continue
            line = f"@{profile['username']}"
            if nickname:
                line += f" (goes by {nickname})"
            line += ": " + ("; ".join(notes) if notes else "nothing noted yet")
            talked = _parse(profile.get("last_talked"))
            if talked is not None:
                line += f". You last talked {_ago(now - talked)}"
            lines.append(line)
            if len(lines) >= limit:
                break
        return lines

    # ----- Writing ---------------------------------------------------------

    def seen(self, username: str, now: datetime) -> None:
        """Note that someone sent a message. Saved to disk at most every few minutes.

        Args:
            username (str): Who sent it.
            now (datetime): The current local time.
        """
        profile = self._profile(username)
        last = _parse(profile.get("last_seen"))
        profile["last_seen"] = now.isoformat(timespec="seconds")
        if last is None or now - last > timedelta(minutes=5):
            self._save()

    def talked_with(self, usernames: Iterable[str], now: datetime) -> None:
        """Note that NOVA just talked with these people.

        Args:
            usernames (Iterable[str]): Who she talked with.
            now (datetime): The current local time.
        """
        for username in set(usernames):
            self._profile(username)["last_talked"] = now.isoformat(timespec="seconds")
        self._save()

    def add_note(self, username: str, note: str, nickname: str = "", private: bool = False) -> str:
        """Add one note about someone (and optionally their nickname).

        Duplicate notes are skipped, and only the newest MAX_NOTES are kept.

        Args:
            username (str): Who the note is about.
            note (str): What to remember about them.
            nickname (str): What they like to be called, or "" to leave it.
            private (bool): Save it as a private note (only shown in DMs with them).

        Returns:
            str: A short result for NOVA.
        """
        profile = self._profile(username)
        note = note.strip().rstrip(".")
        field = "private_notes" if private else "notes"
        notes = list(profile.get(field) or [])
        if note and note.lower() not in (n.lower() for n in notes):
            notes.append(note)
        profile[field] = notes[-MAX_NOTES:]
        if nickname.strip():
            profile["nickname"] = nickname.strip()
        self._save()
        return f"Noted about @{profile['username']}."

    def rewrite(self, username: str, notes: list[str], nickname: str = "", private: bool = False) -> str:
        """Replace someone's notes with a tidied-up list.

        Args:
            username (str): Who the notes are about.
            notes (list[str]): The new notes; duplicates are removed.
            nickname (str): What they like to be called, or "" to leave it.
            private (bool): Replace their private notes instead of their normal notes.

        Returns:
            str: A short result for NOVA.
        """
        profile = self._profile(username)
        field = "private_notes" if private else "notes"
        cleaned: list[str] = []
        for note in notes:
            note = note.strip().rstrip(".")
            if note and note.lower() not in (n.lower() for n in cleaned):
                cleaned.append(note)
        profile[field] = cleaned[-MAX_NOTES:]
        if nickname.strip():
            profile["nickname"] = nickname.strip()
        self._save()
        return f"Updated your notes on @{profile['username']}."

    def _profile(self, username: str) -> dict:
        """Return someone's profile, creating an empty one if needed.

        Args:
            username (str): Their username (with or without @, any case).

        Returns:
            dict: Their profile (changes to it are saved by _save).
        """
        key = _key(username)
        if key not in self.profiles:
            self.profiles[key] = {"username": username.lstrip("@"), "nickname": "", "notes": []}
        return self.profiles[key]

    def _save(self) -> None:
        """Write the people notes to their JSON file, creating its folder if needed."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.profiles, indent=4, ensure_ascii=False), encoding="utf-8")


def _key(username: str) -> str:
    """Return the key a username is stored under.

    Args:
        username (str): A username, with or without @, any case.

    Returns:
        str: The username in lowercase, without @ or spaces around it.
    """
    return username.strip().lstrip("@").lower()


def _parse(value) -> Optional[datetime]:
    """Read a saved time.

    Args:
        value (Optional[str]): A time in ISO format, or None.

    Returns:
        Optional[datetime]: The time, or None if it's missing or broken.
    """
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _ago(delta: timedelta) -> str:
    """Describe roughly how long ago something was.

    Args:
        delta (timedelta): How long ago it was.

    Returns:
        str: Like "just now", "yesterday" or "3 days ago".
    """
    hours = delta.total_seconds() / 3600
    if hours < 1:
        return "just now"
    if hours < 20:
        return "earlier today"
    days = round(hours / 24)
    if days <= 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    return f"{days // 30} months ago"
