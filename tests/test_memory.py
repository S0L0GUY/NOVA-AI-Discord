"""Tests for the SQLite memory store."""

import sqlite3

from classes.memory import MemoryManager, MemoryType


def test_store_search_update_and_archive(tmp_path):
    memory = MemoryManager(tmp_path / "memories.db")
    first = memory.store_memory("sam plays bass", MemoryType.LONG_TERM, ["sam", "music"], importance=4)
    memory.store_memory("pizza on friday", MemoryType.SHORT_TERM, ["plans"])

    assert [m["content"] for m in memory.search_memories("bass")] == ["sam plays bass"]
    assert len(memory.fetch_memories(memory_type=MemoryType.LONG_TERM)) == 1
    assert len(memory.fetch_memories(tags=["music"])) == 1

    assert memory.update_memory(first, content="sam plays bass and guitar")
    assert memory.get_memory(first)["content"] == "sam plays bass and guitar"

    archive = str(tmp_path / "archive.db")
    assert memory.delete_memory(first, archive_db_path=archive)
    assert memory.get_memory(first) is None
    archived = memory.fetch_archived_memories(archive_db_path=archive)
    assert [m["content"] for m in archived] == ["sam plays bass and guitar"]
    assert memory.restore_archived_memory(archived[0]["archived_id"], archive_db_path=archive)
    assert memory.search_memories("guitar")


def test_purge_keeps_long_term_memories(tmp_path):
    memory = MemoryManager(tmp_path / "memories.db")
    memory.store_memory("forever", MemoryType.LONG_TERM)
    memory.store_memory("brief", MemoryType.QUICK_NOTE)
    with sqlite3.connect(tmp_path / "memories.db") as conn:  # Make both a year old.
        conn.execute("UPDATE memories SET created_at = '2025-01-01T00:00:00'")
    purged = memory.purge_expired({"quick_note": 1}, archive_db_path=str(tmp_path / "archive.db"))
    assert [m["content"] for m in purged] == ["brief"]
    assert [m["content"] for m in memory.fetch_all_memories()] == ["forever"]
