"""Multi-level memory system with SQLite backend."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Iterator, Optional

FIELDS = ("type", "content", "tags", "created_at", "updated_at", "importance")


class MemoryType(Enum):
    """Memory type classifications."""

    SHORT_TERM = "short_term"  # Temporary, session-specific (3-7 days)
    LONG_TERM = "long_term"  # Persistent, important (indefinite)
    QUICK_NOTE = "quick_note"  # Quick thoughts/reminders (1-3 days)


# Days before each type is auto-purged; 0 means never.
DEFAULT_TTL_DAYS = {
    MemoryType.QUICK_NOTE.value: 3,
    MemoryType.SHORT_TERM.value: 7,
    MemoryType.LONG_TERM.value: 0,
}


def _now() -> str:
    return datetime.now().isoformat()


def _load_tags(raw: Optional[str]) -> list:
    try:
        return json.loads(raw) if raw else []
    except ValueError:
        return []


def _to_dict(row: sqlite3.Row) -> dict:
    memory = dict(row)
    memory["tags"] = _load_tags(memory["tags"])
    return memory


@contextmanager
def _connect(path) -> Iterator[sqlite3.Connection]:
    """Open a connection that commits on success and always closes."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


class MemoryManager:
    """Manages multi-level memories with SQLite persistence."""

    def __init__(self, db_path: str = "memories.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with _connect(self.db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    type TEXT NOT NULL CHECK(type IN ('short_term', 'long_term', 'quick_note')),
                    content TEXT NOT NULL,
                    tags TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    importance INTEGER DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS idx_type ON memories(type);
                CREATE INDEX IF NOT EXISTS idx_created ON memories(created_at);
                CREATE INDEX IF NOT EXISTS idx_importance ON memories(importance);
                """
            )

    # ----- Active memories -------------------------------------------------

    def store_memory(
        self,
        content: str,
        memory_type: MemoryType,
        tags: Optional[list[str]] = None,
        importance: int = 1,
    ) -> int:
        """Store a new memory. Returns memory ID."""
        now = _now()
        with _connect(self.db_path) as conn:
            cursor = conn.execute(
                "INSERT INTO memories (type, content, tags, created_at, updated_at, importance) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (memory_type.value, content, json.dumps(tags or []), now, now, importance),
            )
            return cursor.lastrowid  # type: ignore[return-value]

    def fetch_memories(
        self,
        memory_type: Optional[MemoryType] = None,
        tags: Optional[list[str]] = None,
        limit: Optional[int] = None,
        order_by: str = "updated_at DESC",
    ) -> list[dict]:
        """Fetch memories, optionally filtered by type and tags (all tags must match)."""
        query = "SELECT * FROM memories WHERE 1=1"
        params: list = []
        if memory_type:
            query += " AND type = ?"
            params.append(memory_type.value)
        for tag in tags or []:
            query += " AND tags LIKE ?"
            params.append(f"%{tag}%")
        query += f" ORDER BY {order_by}"  # order_by must come from code, never user input
        if limit:
            query += " LIMIT ?"
            params.append(int(limit))

        with _connect(self.db_path) as conn:
            return [_to_dict(row) for row in conn.execute(query, params)]

    def fetch_all_memories(self) -> list[dict]:
        """Fetch all memories of all types."""
        return self.fetch_memories()

    def get_memory(self, memory_id: int) -> Optional[dict]:
        """Get a specific memory by ID."""
        with _connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()
        return _to_dict(row) if row else None

    def search_memories(self, query: str) -> list[dict]:
        """Search memories by content or tags."""
        pattern = f"%{query}%"
        with _connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM memories WHERE content LIKE ? OR tags LIKE ? "
                "ORDER BY updated_at DESC",
                (pattern, pattern),
            )
            return [_to_dict(row) for row in rows]

    def update_memory(
        self,
        memory_id: int,
        content: Optional[str] = None,
        tags: Optional[list[str]] = None,
        importance: Optional[int] = None,
    ) -> bool:
        """Update a memory. Returns True if successful."""
        changes = {
            "content": content,
            "tags": json.dumps(tags) if tags is not None else None,
            "importance": importance,
        }
        changes = {k: v for k, v in changes.items() if v is not None}
        if not changes:
            return False
        changes["updated_at"] = _now()

        assignments = ", ".join(f"{column} = ?" for column in changes)
        with _connect(self.db_path) as conn:
            cursor = conn.execute(
                f"UPDATE memories SET {assignments} WHERE id = ?",
                (*changes.values(), memory_id),
            )
            return cursor.rowcount > 0

    def delete_memory(
        self, memory_id: int, archive_db_path: Optional[str] = None
    ) -> bool:
        """Archive a memory, then delete it. Returns True if it was deleted.

        Archiving is best-effort: if it fails, the memory is still deleted.
        """
        row = self._get_row(memory_id)
        if row is None:
            return False

        try:
            with _connect(self._archive_path(archive_db_path)) as aconn:
                self._ensure_archive_table(aconn)
                aconn.execute(
                    "INSERT INTO archived_memories (orig_id, type, content, tags, "
                    "created_at, updated_at, importance, deleted_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (row["id"], *(row[f] for f in FIELDS), _now()),
                )
        except sqlite3.Error:
            pass

        with _connect(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cursor.rowcount > 0

    def purge_expired(
        self, ttl_days_map: Optional[dict] = None, archive_db_path: Optional[str] = None
    ) -> list[dict]:
        """Archive and delete memories older than their type's TTL.

        ttl_days_map maps a memory type string to days; missing types use
        DEFAULT_TTL_DAYS, and 0 or less means never purge. Returns the
        id, type, created_at and content of each deleted memory.
        """
        ttl_map = dict(DEFAULT_TTL_DAYS)
        for key, days in (ttl_days_map or {}).items():
            try:
                ttl_map[str(key)] = int(days or 0)
            except (TypeError, ValueError):
                ttl_map[str(key)] = 0

        now = datetime.now()
        with _connect(self.db_path) as conn:
            rows = conn.execute("SELECT * FROM memories").fetchall()

        deleted = []
        for row in rows:
            ttl_days = ttl_map.get(row["type"], 0)
            if ttl_days <= 0:
                continue
            try:
                created = datetime.fromisoformat(row["created_at"])
            except (TypeError, ValueError):
                continue
            if created + timedelta(days=ttl_days) > now:
                continue
            if self.delete_memory(row["id"], archive_db_path):
                deleted.append(
                    {k: row[k] for k in ("id", "type", "created_at", "content")}
                )
        return deleted

    def get_stats(self) -> dict:
        """Get memory counts in total and by type."""
        counts = {t.value: 0 for t in MemoryType}
        with _connect(self.db_path) as conn:
            for row in conn.execute("SELECT type, COUNT(*) FROM memories GROUP BY type"):
                counts[row[0]] = row[1]
        return {"total": sum(counts.values()), "by_type": counts}

    # ----- Archive ---------------------------------------------------------

    def fetch_archived_memories(
        self,
        archive_db_path: Optional[str] = None,
        limit: Optional[int] = None,
        order_by: str = "deleted_at DESC",
    ) -> list[dict]:
        """Fetch archived memories, or [] if there is no archive yet."""
        query = f"SELECT * FROM archived_memories ORDER BY {order_by}"
        params: list = []
        if limit:
            query += " LIMIT ?"
            params.append(int(limit))

        try:
            with _connect(self._archive_path(archive_db_path)) as conn:
                rows = conn.execute(query, params).fetchall()
        except sqlite3.OperationalError:
            return []

        result = []
        for row in rows:
            memory = _to_dict(row)
            memory["archived_id"] = memory.pop("id")
            memory["importance"] = memory["importance"] or 0
            result.append(memory)
        return result

    def restore_archived_memory(
        self, archived_id: int, archive_db_path: Optional[str] = None
    ) -> bool:
        """Move an archived memory back into the main table (gets a new ID)."""
        archive = self._archive_path(archive_db_path)
        with _connect(archive) as aconn:
            row = aconn.execute(
                "SELECT * FROM archived_memories WHERE id = ?", (archived_id,)
            ).fetchone()
        if row is None:
            return False

        with _connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO memories (type, content, tags, created_at, updated_at, importance) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                tuple(row[f] for f in FIELDS),
            )
        return self.delete_archived_memory(archived_id, archive)

    def delete_archived_memory(
        self, archived_id: int, archive_db_path: Optional[str] = None
    ) -> bool:
        """Permanently delete an archived memory."""
        try:
            with _connect(self._archive_path(archive_db_path)) as aconn:
                cursor = aconn.execute(
                    "DELETE FROM archived_memories WHERE id = ?", (archived_id,)
                )
                return cursor.rowcount > 0
        except sqlite3.OperationalError:
            return False

    # ----- Helpers ---------------------------------------------------------

    def _get_row(self, memory_id: int) -> Optional[sqlite3.Row]:
        with _connect(self.db_path) as conn:
            return conn.execute(
                "SELECT * FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()

    def _archive_path(self, archive_db_path: Optional[str] = None) -> str:
        """Resolve the archive DB path; relative paths are next to the main DB."""
        path = Path(archive_db_path or "memories_archive.db")
        if not path.is_absolute():
            path = self.db_path.parent / path
        return str(path)

    def _default_archive_path(self) -> str:
        """Return the default archive DB path next to the main DB."""
        return self._archive_path()

    @staticmethod
    def _ensure_archive_table(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS archived_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                orig_id INTEGER,
                type TEXT,
                content TEXT,
                tags TEXT,
                created_at TEXT,
                updated_at TEXT,
                importance INTEGER,
                deleted_at TEXT
            )
            """
        )
