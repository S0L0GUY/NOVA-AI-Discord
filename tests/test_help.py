"""Tests for the /help_nova message."""

from classes.config import Config
from classes.help import build_help


def text_of(embed):
    return "\n".join([embed.title, embed.description, *(f"{field.name}\n{field.value}" for field in embed.fields)])


def test_it_lists_what_people_can_do():
    text = text_of(build_help(Config(), voice=True, gifs=True))
    for part in ("DM me", "picture", "GIF", "!join", "!leave", "remember", "who's online", "sleep schedule", "/help_nova"):
        assert part in text
    assert "/nova_stats" in text


def test_things_that_are_turned_off_are_left_out():
    config = Config(
        max_images=0,
        idle_enabled=False,
        sleep_enabled=False,
        dm_memories_private=False,
        follow_ups_enabled=False,
        channel_members_enabled=False,
        status_enabled=False,
    )
    text = text_of(build_help(config, voice=False, gifs=False))
    for part in ("picture", "GIF", "quiet", "sleep", "our DMs", "test or a trip", "who's online", "status", "oice", "!join"):
        assert part not in text


def test_dropping_in_can_be_off_on_its_own():
    assert "drop in" in text_of(build_help(Config(), voice=True, gifs=True))
    assert "drop in" not in text_of(build_help(Config(voice_drop_in_minutes=0), voice=True, gifs=True))


def test_it_fits_in_a_discord_embed():
    embed = build_help(Config(), voice=True, gifs=True)
    assert len(embed) <= 6000
    assert all(len(field.value) <= 1024 for field in embed.fields)


def test_chess_is_only_listed_when_she_can_play():
    assert "/chess_with_nova" in text_of(build_help(Config(), voice=True, gifs=True, chess=True))
    assert "chess" not in text_of(build_help(Config(), voice=True, gifs=True))
