"""Tests for the SQLite memory store."""

import sqlite3

from types import SimpleNamespace

from classes.agent_helpers import looks_like_reply
from classes.agent_tools import MemoryTools
from classes.ai_agent import NovaAgent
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


def test_save_memory_is_forgiving_and_skips_duplicates(tmp_path):
    memory = MemoryManager(tmp_path / "memories.db")
    tools = MemoryTools(memory, None, False)
    assert tools.save_memory("@sam is building a castle").startswith("Saved")
    assert tools.save_memory("@alex hates olives", memory_type="permanent").startswith("Saved")
    assert {m["type"] for m in memory.fetch_all_memories()} == {"short_term"}

    # The same thing again isn't saved twice, but can be kept for longer.
    assert tools.save_memory("@Sam is building a castle!", memory_type="Long Term").startswith("You already")
    assert tools.save_memory("  ").startswith("Not saved")
    assert {m["content"]: m["type"] for m in memory.fetch_all_memories()} == {
        "@sam is building a castle": "long_term",
        "@alex hates olives": "short_term",
    }


def test_duplicate_check_does_not_reveal_private_memories(tmp_path):
    memory = MemoryManager(tmp_path / "memories.db")
    MemoryTools(memory, "sam", True).save_memory("sam is moving")
    assert MemoryTools(memory, None, False).save_memory("sam is moving").startswith("Saved")
    assert MemoryTools(memory, "alex", True).save_memory("sam is moving").startswith("You already")


def test_prompt_has_room_for_new_memories(tmp_path):
    memory = MemoryManager(tmp_path / "memories.db")
    for number in range(10):
        memory.store_memory(f"important {number}", MemoryType.LONG_TERM, importance=5)
    memory.store_memory("just happened", MemoryType.SHORT_TERM, importance=1)
    agent = SimpleNamespace(memory=memory)

    def lines(limit):
        return NovaAgent._memory_lines(agent, SimpleNamespace(memories_in_prompt=limit), None)

    assert len(lines(4)) == 4
    assert any("just happened" in line for line in lines(4))
    assert len(lines(40)) == 11
    assert lines(0) == ["(no memories yet)"]


def test_talk_about_saving_is_not_posted():
    assert not looks_like_reply("Saved that to my memories.")
    assert looks_like_reply("did you save the game")
