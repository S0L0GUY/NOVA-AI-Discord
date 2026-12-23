"""Tests for reading config.yaml."""

from pathlib import Path

import pytest

from classes.config import Config, ConfigFile, parse_config
from classes.mood import Status


def test_the_real_config_file_loads():
    config = ConfigFile(Path(__file__).parent.parent / "config.yaml").get()
    assert config.system_prompt.strip()


def test_sections_become_prefixed_settings():
    config = parse_config({"sleep": {"enabled": False, "reminder_minutes": "15"}, "gifs": {"rating": "g"}})
    assert config.sleep_enabled is False
    assert config.sleep_reminder_minutes == 15
    assert config.gifs_rating == "g"


def test_text_booleans_are_read_properly():
    assert parse_config({"mood": {"enabled": "false"}}).mood_enabled is False
    assert parse_config({"mood": {"enabled": "yes"}}).mood_enabled is True


def test_statuses_are_read():
    options = ["brb", {"text": "Minecraft", "type": "playing", "hours": "14-24", "dot": "dnd"}]
    config = parse_config({"status": {"can_set_own": False, "options": options}})
    assert config.status_can_set_own is False
    assert config.status_options == (Status("brb"), Status("Minecraft", 14, 24, "playing", "dnd"))


def test_gemini_model_is_read_and_empty_means_automatic():
    assert parse_config({"gemini": {"model": "gemini-live-1"}}).gemini_model == "gemini-live-1"
    assert parse_config({"gemini": {"model": "  "}}).gemini_model is None
    assert parse_config({}).gemini_model is None


@pytest.mark.parametrize(
    "data",
    [
        {"history_length": "lots"},
        {"sleep": "yes"},
        {"system_prompt": "   "},
        {"mood": {"enabled": "maybe"}},
        {"status": {"options": [{"text": "Minecraft", "type": "gaming"}]}},
        {"status": {"options": [{"text": "brb", "dot": "purple"}]}},
        {"status": {"options": ["a" * 129]}},
    ],
)
def test_bad_values_are_explained(data):
    with pytest.raises(ValueError):
        parse_config(data)


def test_broken_edit_keeps_old_settings(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("history_length: 7\n", encoding="utf-8")
    config_file = ConfigFile(path)
    assert config_file.get().history_length == 7
    path.write_text("history_length: [\n", encoding="utf-8")
    assert config_file.get().history_length == 7
    assert isinstance(config_file.get(), Config)
