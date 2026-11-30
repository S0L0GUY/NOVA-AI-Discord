"""What NOVA knows about each person: nickname, notes, and when she last saw them."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

# Most notes kept per person; the oldest are dropped first.
MAX_NOTES = 12


class People:
    """Per-person profiles, saved to a JSON file.

    Each profile has a nickname, notes anyone can see, private notes (from DMs
    with that person, only shown in those DMs), and when NOVA last saw them and
    last talked with them.
    """

    def __init__(self, path: Path):
        """Load what NOVA knows about people from `path` (a JSON file), if it exists."""
        self.path = Path(path)
        self.profiles: dict[str, dict] = {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.profiles = {str(k).lower(): dict(v) for k, v in data.items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as error:
            print(f"Couldn't read {self.path.name}, starting with no people notes: {error}")

    # ----- Reading ---------------------------------------------------------

    def get(self, username: str) -> Optional[dict]:
        """Return the profile for `username`, or None if she doesn't know them."""
        return self.profiles.get(_key(username))

    def describe(self, usernames: Iterable[str], dm_with: Optional[str], now: datetime, limit: int) -> list[str]:
        """Prompt lines for the people NOVA knows something about, in the given order."""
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
        """Note that someone sent a message (saved at most every few minutes)."""
        profile = self._profile(username)
        last = _parse(profile.get("last_seen"))
        profile["last_seen"] = now.isoformat(timespec="seconds")
        if last is None or now - last > timedelta(minutes=5):
            self._save()

    def talked_with(self, usernames: Iterable[str], now: datetime) -> None:
        """Note that NOVA just talked with these people."""
        for username in set(usernames):
            self._profile(username)["last_talked"] = now.isoformat(timespec="seconds")
        self._save()

    def add_note(self, username: str, note: str, nickname: str = "", private: bool = False) -> str:
        """Add one note (and optionally a nickname). Returns a short result."""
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
        """Replace someone's notes with a tidied-up list."""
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
        key = _key(username)
        if key not in self.profiles:
            self.profiles[key] = {"username": username.lstrip("@"), "nickname": "", "notes": []}
        return self.profiles[key]

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.profiles, indent=4, ensure_ascii=False), encoding="utf-8")


def _key(username: str) -> str:
    return username.strip().lstrip("@").lower()


def _parse(value) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _ago(delta: timedelta) -> str:
    """A rough "how long ago" like "today" or "3 days ago"."""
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
