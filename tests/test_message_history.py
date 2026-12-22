"""Tests for the server store (servers, channels and messages in a JSON file)."""

import json

import pytest

from classes.message_history import LocalServerManager, LocalServerReader

MESSAGE = {"username": "@sam", "time_sent": "2026-11-30T10:00:00", "content": "hi"}


@pytest.fixture(name="store")
def fixture_store(tmp_path):
    path = tmp_path / "server_store.json"
    path.write_text(json.dumps({"My Server": {"general": [MESSAGE]}}), encoding="utf-8")
    return path


def test_reader_lists_servers_channels_and_messages(store):
    reader = LocalServerReader(str(store))
    assert reader.get_servers() == ["My Server"]
    assert reader.get_server_channels("My Server") == ["general"]
    assert reader.get_channel_message_count("My Server", "general") == 1
    assert reader.get_channel_message("My Server", "general", 0)["content"] == "hi"
    assert reader.check_presence("My Server", "general")
    assert not reader.check_presence("Other")


def test_manager_adds_and_deletes(store):
    manager = LocalServerManager(str(store))
    manager.add_server_channel("My Server", "memes")
    manager.add_server({"Second": {"chat": [MESSAGE]}})
    data = json.loads(store.read_text(encoding="utf-8"))
    assert set(data) == {"My Server", "Second"}
    assert data["My Server"]["memes"] == []

    manager.delete_server("Second")
    assert set(json.loads(store.read_text(encoding="utf-8"))) == {"My Server"}
    manager.delete_database()
    assert not json.loads(store.read_text(encoding="utf-8"))


def test_manager_rejects_bad_servers(store):
    manager = LocalServerManager(str(store))
    with pytest.raises(RuntimeError):
        manager.add_server({"Bad": {"general": [{"username": 1}]}})


def test_first_start_makes_an_empty_store(tmp_path):
    path = tmp_path / "json" / "server_store.json"
    assert LocalServerManager(path).get_server_copy() == {}
    assert path.exists()
