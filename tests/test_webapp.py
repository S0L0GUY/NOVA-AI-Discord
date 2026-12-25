"""Tests for the web dashboard, against files in a temporary folder."""

import asyncio
import base64
import json
from datetime import datetime, timedelta

import pytest
from aiohttp.test_utils import TestClient, TestServer

import webapp
from classes import dashboard_data
from classes.memory import MemoryManager, MemoryType

CHANGE = {"X-Requested-With": "nova"}
MEMORY = {"content": " likes tea ", "type": "long_term", "tags": ["food", " food", ""], "importance": 3}


@pytest.fixture(name="store")
def fixture_store(tmp_path, monkeypatch):
    """Point the web app at an empty folder."""
    path = tmp_path / "memories.db"
    for module in (webapp, dashboard_data):
        monkeypatch.setattr(module, "MEMORY_DB_PATH", path)
    monkeypatch.setattr(dashboard_data, "SLEEP_CHANGES_PATH", tmp_path / "sleep.json")
    for name, default in (("STATUS", {}), ("STORE", {}), ("FOLLOW_UPS", []), ("PEOPLE", {})):
        monkeypatch.setattr(webapp, name, webapp.JsonFile(tmp_path / f"{name}.json", default))
    return MemoryManager(path)


def sign_in(password):
    """Make the header a browser sends after asking for the password."""
    return {"Authorization": "Basic " + base64.b64encode(f"me:{password}".encode()).decode()}


def browse(steps, password=""):
    """Run steps(client) against the web app."""

    async def run():
        async with TestClient(TestServer(webapp.make_app(password))) as client:
            return await steps(client)

    return asyncio.run(run())


def test_pages_work_before_the_bot_ever_ran(store):
    async def steps(client):
        assert (await client.get("/")).status == 200
        assert (await client.get("/static/app.js")).status == 200
        return await (await client.get("/api/state")).json()

    state = browse(steps)
    assert state["connection"]["label"] == "Not started"
    assert state["pages"]["memories"]["count"] == 0


def test_shows_what_the_bot_saved(store):
    now = datetime.now().isoformat()
    webapp.STATUS.path.write_text(json.dumps({"updated": now, "username": "nova", "state": "awake"}))
    said = {"username": "@nova", "time_sent": "2026-12-01T10:00:00", "content": "hiii"}
    webapp.STORE.path.write_text(json.dumps({"Direct Messages": {"@sam": [said]}, "Home": {"general": []}}))
    webapp.FOLLOW_UPS.path.write_text(json.dumps([{"username": "sam", "about": "test", "due": "2026-01-01T10:00"}]))
    webapp.PEOPLE.path.write_text(json.dumps({"sam": {"username": "sam", "notes": ["tall"]}}))
    state = webapp.build_state()
    pages = state["pages"]
    assert state["connection"]["online"] is True
    assert pages["messages"]["groups"][0]["rows"][0]["title"] == "DM with @sam"
    assert [group["title"] for group in pages["servers"]["groups"]] == ["Home", "Direct Messages"]
    assert pages["followups"]["items"][0]["late"] is True
    assert pages["people"]["items"][0]["notes"] == ["tall"]


def test_counts_down_to_when_she_is_back():
    now = datetime.now()
    status = {"updated": now.isoformat(), "state": "awake", "away_until": (now + timedelta(minutes=4)).isoformat()}
    tile = webapp.activity_tile(status)
    assert tile["value"] == "Away" and tile["countdown"]["label"] == "Back in"
    assert abs(tile["countdown"]["until"] / 1000 - now.timestamp() - 240) < 1
    status["away_until"] = (now - timedelta(seconds=1)).isoformat()  # Back, but status.json isn't updated yet.
    assert webapp.activity_tile(status)["value"] == "Idle"
    asleep = {"updated": now.isoformat(), "state": "asleep", "wake_up": (now + timedelta(hours=5)).isoformat()}
    assert webapp.sleep_tile(asleep)["countdown"]["label"] == "Wakes up in"
    asleep["updated"] = (now - timedelta(hours=1)).isoformat()  # The bot isn't running.
    assert "countdown" not in webapp.sleep_tile(asleep)


def test_half_written_file_keeps_the_last_contents(tmp_path):
    path = tmp_path / "status.json"
    file = webapp.JsonFile(path, {})
    path.write_text('{"mood": "happy"}')
    assert file.read() == {"mood": "happy"}
    path.write_text('{"mood": "ha')
    assert file.read() == {"mood": "happy"}
    path.unlink()
    assert file.read() == {}


def test_add_edit_and_delete_a_memory(store):
    async def steps(client):
        new = await client.post("/api/memories", json=MEMORY, headers=CHANGE)
        assert new.status == 201
        path = f"/api/memories/{(await new.json())['id']}"
        saved = store.fetch_all_memories()[0]
        assert (saved["content"], saved["tags"], saved["importance"]) == ("likes tea", ["food"], 3)

        changed = {**MEMORY, "content": "hates tea", "updated_at": saved["updated_at"]}
        assert (await client.put(path, json=changed, headers=CHANGE)).status == 200
        conflict = await client.put(path, json=changed, headers=CHANGE)
        assert conflict.status == 409 and (await conflict.json())["current"] == "hates tea"

        assert (await client.delete(path, headers=CHANGE)).status == 200
        assert (await client.put(path, json=changed, headers=CHANGE)).status == 404

    browse(steps)
    assert store.fetch_all_memories() == []
    assert store.fetch_archived_memories()[0]["content"] == "hates tea"


@pytest.mark.parametrize(
    "change", [{"content": " "}, {"type": "forever"}, {"importance": 9}, {"importance": True}, {"tags": "food"}]
)
def test_bad_memories_are_refused(store, change):
    async def steps(client):
        return (await client.post("/api/memories", json={**MEMORY, **change}, headers=CHANGE)).status

    assert browse(steps) == 400
    assert store.fetch_all_memories() == []


def test_other_websites_cannot_read_or_change_anything(store):
    store.store_memory("secret", MemoryType.LONG_TERM)

    async def steps(client):
        assert (await client.get("/api/state", headers={"Host": "evil.example"})).status == 403
        assert (await client.post("/api/memories", json=MEMORY)).status == 403
        assert (await client.delete("/api/memories/1")).status == 403

    browse(steps)
    assert len(store.fetch_all_memories()) == 1


def test_password(store):
    async def steps(client):
        lan = {"Host": "192.168.1.5:8080"}
        assert (await client.get("/healthz")).status == 200
        for path in ("/", "/static/app.js", "/api/state"):
            assert (await client.get(path)).status == 401
        assert (await client.get("/", headers=sign_in("wrong"))).status == 401
        assert (await client.get("/", headers={"Authorization": "Basic ???"})).status == 401
        assert (await client.get("/api/state", headers={**lan, **sign_in("pässword")})).status == 200

    browse(steps, "pässword")


@pytest.mark.parametrize("in_docker, bind", [(False, "0.0.0.0"), (True, ""), (True, "192.168.1.5")])
def test_refuses_to_open_to_the_network_without_a_password(monkeypatch, in_docker, bind):
    monkeypatch.setattr(webapp, "load_dotenv", lambda path: None)
    monkeypatch.setattr(webapp, "IN_DOCKER", in_docker)
    monkeypatch.setenv("DASHBOARD_BIND", bind)
    monkeypatch.setenv("DASHBOARD_PASSWORD", "")
    monkeypatch.setattr(webapp.web, "run_app", lambda *args, **kwargs: pytest.fail("It started."))
    with pytest.raises(SystemExit):
        webapp.main()
