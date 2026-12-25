"""Tests for /nova_channels: choosing in Discord where NOVA stays quiet."""

import asyncio
from types import SimpleNamespace

import discord
import pytest

from classes.channel_commands import ChannelCommands
from classes.config import ConfigFile

TEXT = discord.ChannelType.text


def channel(name, channel_id, kind=TEXT, **extra):
    made = SimpleNamespace(name=name, id=channel_id, type=kind, **extra)
    made.resolve = lambda: made
    return made


GENERAL, RULES = channel("general", 1), channel("rules", 2)


@pytest.fixture(name="config")
def config_file(tmp_path):
    (tmp_path / "config.yaml").write_text('never_message_in: ["rules"]\n', encoding="utf-8")
    return ConfigFile(tmp_path / "config.yaml", tmp_path / "data" / "quiet.json")


def use(config, command, *args, manager=True, threads=(), channels=(GENERAL, RULES)):
    """Use a command in #general; returns her answer."""
    answers = []

    async def send_message(text, ephemeral):
        assert ephemeral
        answers.append(text)

    interaction = SimpleNamespace(
        channel=GENERAL,
        guild=SimpleNamespace(channels=list(channels), threads=list(threads)),
        user=SimpleNamespace(name="sam"),
        permissions=discord.Permissions(manage_guild=manager),
        response=SimpleNamespace(send_message=send_message),
    )

    async def run():
        group = ChannelCommands(config)
        if await group.interaction_check(interaction):
            await group.get_command(command).callback(group, interaction, *args)

    asyncio.run(run())
    assert len(answers) == 1
    return answers[0]


def test_mute_and_unmute_apply_right_away_and_survive_a_restart(config):
    other = channel("memes", 3)
    assert "won't message in <#1>" in use(config, "mute")  # The channel it's used in.
    assert "already stay quiet" in use(config, "mute", GENERAL)
    use(config, "mute", other)
    restarted = ConfigFile(config.path, config.quiet_path)
    for settings in (config, restarted):
        assert not settings.get().may_message_in(GENERAL) and not settings.get().may_message_in(other)
    assert "again" in use(config, "unmute")
    assert config.get().may_message_in(GENERAL) and not config.get().may_message_in(other)
    assert "already message" in use(config, "unmute")


def test_editing_config_yaml_keeps_muted_channels(config):
    use(config, "mute")
    config.path.write_text("never_message_in: []\nhistory_length: 7\n", encoding="utf-8")
    config._mtime = 0  # In case both edits happen in the same instant.
    assert config.get().history_length == 7
    assert config.get().may_message_in(RULES) and not config.get().may_message_in(GENERAL)


def test_unmute_explains_what_it_cannot_undo(config):
    assert "config.yaml" in use(config, "unmute", RULES)
    assert not config.get().may_message_in(RULES)


def test_only_managers_can_use_it(config):
    for command in ("mute", "unmute", "list"):
        assert "manage the server" in use(config, command, manager=False)
    assert config.get().may_message_in(GENERAL)


def test_categories_are_refused(config):
    assert "category" in use(config, "mute", channel("Games", 8, discord.ChannelType.category))
    assert not config.quiet_path.exists()


def test_list(config):
    inside = channel("a", 5, parent=RULES, parent_id=2)
    alone = channel("b", 6, parent=GENERAL, parent_id=1)
    use(config, "mute", alone)
    assert use(config, "list", threads=(inside, alone)) == "i stay quiet in:\n- <#2>\n- <#6>"
    assert "nowhere" in use(config, "list", channels=(GENERAL,))
    many = use(config, "list", channels=[channel("rules", 10**18 + i) for i in range(100)])
    assert "and 40 more" in many and len(many) <= 2000


def test_a_failed_save_changes_nothing(config, monkeypatch):
    def fail(*args):
        raise PermissionError("locked")

    monkeypatch.setattr("classes.config.os.replace", fail)
    assert "nothing changed" in use(config, "mute")
    assert config.get().may_message_in(GENERAL)


def test_a_broken_file_is_not_ignored(config):
    use(config, "mute")
    config.quiet_path.write_text("[", encoding="utf-8")
    with pytest.raises(RuntimeError, match="fix or delete"):
        ConfigFile(config.path, config.quiet_path)
