"""Tests for the /nova_stats message, against files in a temporary folder."""

import json
from datetime import datetime, timedelta, timezone

import pytest

import webapp
from classes import dashboard_data
from classes.memory import MemoryManager, MemoryType
from classes.stats import build_stats


@pytest.fixture(name="memory")
def fixture_memory(tmp_path, monkeypatch):
    """Point the stats at an empty folder."""
    path = tmp_path / "memories.db"
    for module in (webapp, dashboard_data):
        monkeypatch.setattr(module, "MEMORY_DB_PATH", path)
    monkeypatch.setattr(dashboard_data, "SLEEP_CHANGES_PATH", tmp_path / "sleep.json")
    for name, default in (("STATUS", {}), ("STORE", {}), ("FOLLOW_UPS", []), ("PEOPLE", {})):
        monkeypatch.setattr(webapp, name, webapp.JsonFile(tmp_path / f"{name}.json", default))
    return MemoryManager(path)


def fields_of(embed):
    return {field.name: field.value for field in embed.fields}


def fill(memory):
    now = datetime.now()
    status = {
        "updated": now.isoformat(),
        "username": "nova",
        "state": "awake",
        "mood": "happy",
        "energy": 70,
        "discord_status": "playing *gta6*",
        "model": "models/gemini-4-live",
    }
    sent = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    mine = {"username": "@nova", "time_sent": sent, "content": "SECRET reply"}
    other = {"username": "@sam", "time_sent": sent, "content": "SECRET question"}
    webapp.STATUS.path.write_text(json.dumps(status))
    store = {"SECRET server": {"SECRET-room": [mine] * 45 + [other]}, "Direct Messages": {"@SECRET": [mine]}}
    webapp.STORE.path.write_text(json.dumps(store))
    due = (now + timedelta(hours=2, minutes=5)).isoformat()
    webapp.FOLLOW_UPS.path.write_text(json.dumps([{"username": "SECRET", "about": "SECRET test", "due": due}]))
    person = {"username": "SECRET", "nickname": "SECRET", "notes": ["SECRET"], "private_notes": ["SECRET"]}
    webapp.PEOPLE.path.write_text(json.dumps({"1": person}))
    memory.store_memory("SECRET memory", MemoryType.LONG_TERM, ["SECRET"])


def test_it_shows_the_dashboards_numbers(memory):
    fill(memory)
    fields = fields_of(build_stats())
    for name, part in {
        "Sleep": "Awake",
        "Mood": "Energy 70/100",
        "Discord Status": r"playing \*gta6\*",
        "Right Now": "Idle",
        "Model": "gemini-4-live",
        "Sent Today": "46 messages",
        "Memories": "1 saved · 0 archived**\nLong-term: 1",
        "People": "1 person",
        "Servers": "1 server**\n1 channel · 1 DM",
        "Follow-ups": "1 planned**\nNext: in 2h",
        "Sleep This Week": "Tonight: ",
    }.items():
        assert part in fields[name]


def test_nothing_private_is_shown(memory):
    fill(memory)
    assert "SECRET" not in json.dumps(build_stats().to_dict())


def test_it_works_before_anything_is_saved(memory):
    embed = build_stats()
    assert embed.footer.text == "Still starting up"
    assert all(field.name and field.value for field in embed.fields)


def test_it_fits_in_a_discord_embed(memory):
    fill(memory)
    status = json.loads(webapp.STATUS.path.read_text())
    webapp.STATUS.path.write_text(json.dumps({**status, "discord_status": "*" * 5000}))
    embed = build_stats()
    assert len(embed) <= 6000
    assert len(embed.fields) <= 25
    assert all(len(field.value) <= 1024 for field in embed.fields)
