"""Tests for working out who NOVA's DMs are with."""

import asyncio
from types import SimpleNamespace

import discord
import pytest

from classes.agent_helpers import dm_partner
from classes.direct_messages import DirectMessages

NOVA = SimpleNamespace(id=1, name="NOVA-AI")
SAM = SimpleNamespace(id=2, name="sam")


def new_dm(channel_id=10):
    """Make a DM the way discord.py does for a new message: without the person."""
    return discord.DMChannel._from_message(SimpleNamespace(user=NOVA), channel_id)


class FakeBot:
    """Knows one server channel (20), and can ask Discord about one DM (10)."""

    user = NOVA

    def __init__(self):
        self.asked = []

    def get_channel(self, channel_id):
        return SimpleNamespace(guild=object()) if channel_id == 20 else None

    async def fetch_channel(self, channel_id):
        self.asked.append(channel_id)
        if channel_id != 10:
            raise discord.DiscordException("Unknown Channel")
        channel = new_dm()
        channel.recipients = [SAM]
        return channel


def message(author, channel, ephemeral=False):
    return SimpleNamespace(author=author, channel=channel, flags=SimpleNamespace(ephemeral=ephemeral))


def saved(time):
    return {"username": "@sam", "time_sent": time, "content": "hi"}


def test_the_person_who_wrote_is_filled_in():
    bot = FakeBot()
    dms = DirectMessages(bot)
    theirs, hers = message(SAM, new_dm()), message(NOVA, new_dm())
    asyncio.run(dms.add_person(theirs))
    asyncio.run(dms.add_person(hers))
    assert dm_partner(theirs.channel) == dm_partner(hers.channel) == "sam"
    assert bot.asked == []


def test_discord_is_asked_once_when_nova_writes_first():
    bot = FakeBot()
    dms = DirectMessages(bot)
    for _ in range(2):
        hers = message(NOVA, new_dm())
        asyncio.run(dms.add_person(hers))
        assert dm_partner(hers.channel) == "sam"
    assert bot.asked == [10]


def test_a_dm_discord_cannot_find_stays_unnamed():
    hers = message(NOVA, new_dm(30))
    asyncio.run(DirectMessages(FakeBot()).add_person(hers))
    assert hers.channel.recipient is None


@pytest.mark.parametrize(
    "channel, ephemeral, expected",
    [
        (new_dm(10), False, False),
        (new_dm(10), True, True),
        (new_dm(20), False, True),
        (SimpleNamespace(id=20, guild=object()), False, False),
    ],
)
def test_command_replies_are_told_apart_from_chats(channel, ephemeral, expected):
    assert DirectMessages(FakeBot()).is_command_reply(message(NOVA, channel, ephemeral)) is expected


def test_saved_dms_get_usernames():
    old = {"dm-10": [saved("2026-12-02")], "@sam": [saved("2026-12-01")], "dm-20": [saved("2026-12-03")], "dm-30": []}
    named = asyncio.run(DirectMessages(FakeBot()).name_saved(old))
    assert named == {"@sam": [saved("2026-12-01"), saved("2026-12-02")], "dm-30": []}
