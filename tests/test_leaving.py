"""Tests for saying bye before NOVA puts her phone down or goes to sleep."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from classes import ai_agent
from classes.agent_helpers import utc_now
from classes.ai_agent import NovaAgent
from classes.config import Config
from classes.memory import MemoryManager
from classes.sleep import SleepState


class Calls:
    """Stands in for VoiceChats: she's in a call, and people hear her bye or not."""

    def __init__(self, heard=True):
        self.heard, self.notes = heard, []

    def has_company(self):
        return True

    async def say_goodbye(self, note):
        self.notes.append(note)
        return self.heard


@pytest.fixture(name="nova")
def fixture_nova(tmp_path, monkeypatch):
    """NOVA, always about to go away, with a model that writes down what it's told."""
    for name in ("SLEEP_CHANGES_PATH", "PEOPLE_PATH", "FOLLOW_UPS_PATH", "STATUS_PATH"):
        monkeypatch.setattr(ai_agent, name, tmp_path / f"{name}.json")
    history = {}
    config = Config(
        texting_afk_chance=1,
        texting_afk_minutes_min=5,
        texting_afk_minutes_max=5,
        mood_enabled=False,
        reading_pause_seconds=0,
    )
    nova = NovaAgent(
        MemoryManager(tmp_path / "m.db"),
        lambda channel: history.setdefault(channel.id, []),
        SimpleNamespace(get=lambda: config),
    )
    nova.told, nova.works = [], True

    async def respond(channel, message, situation, actions, config, allow_send, reply_only):
        nova.told.append((channel.id, situation, nova.away))
        if nova.works:
            nova.sent_ids.add(10_000 + len(nova.told))
            say(nova, channel, "nova", 10_000 + len(nova.told))
        return nova.works

    nova._respond_once = respond
    return nova


def place(channel_id):
    """Make a text channel."""
    guild = SimpleNamespace(me=SimpleNamespace(name="nova", id=99), name="Home")
    return SimpleNamespace(id=channel_id, name=f"c{channel_id}", guild=guild)


def say(nova, channel, who, message_id=1, minutes_ago=0):
    """Add a message to the chat log."""
    sent = (utc_now() - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")
    nova.get_history(channel).append({"id": message_id, "username": f"@{who}", "time_sent": sent, "content": "hi"})


def arrive(nova, channel, message_id):
    """Someone sends a message aimed at her."""
    say(nova, channel, "sam", message_id)
    author = SimpleNamespace(id=1, name="sam")
    nova.notify(SimpleNamespace(id=message_id, author=author, channel=channel, content="hi"), addressed=True)


def run(nova, scenario):
    """Run a scenario and stop whatever she's still waiting for."""

    async def go():
        await scenario()
        for task in asyncio.all_tasks() - {asyncio.current_task()}:
            task.cancel()

    asyncio.run(go())


def test_says_brb_and_for_how_long_in_the_middle_of_a_chat(nova):
    channel = place(1)
    say(nova, channel, "nova", minutes_ago=2)

    async def scenario():
        arrive(nova, channel, 5)
        await asyncio.sleep(0.1)
        assert len(nova.told) == 1 and nova.away
        where, situation, was_away = nova.told[0]
        assert where == 1 and "about 5 minutes" in situation and "@sam is talking to you" in situation and not was_away
        assert timedelta(minutes=4.9) < nova._away_until - datetime.now() <= timedelta(minutes=5)
        arrive(nova, channel, 6)
        await asyncio.sleep(0.1)
        assert len(nova.told) == 1  # She doesn't see it until she's back.
        nova._away_until = None
        await asyncio.sleep(1.2)
        assert len(nova.told) == 2 and "You were away" in nova.told[1][1]

    run(nova, scenario)


def test_just_goes_when_she_is_not_talking_with_anyone(nova):
    channel = place(1)
    say(nova, channel, "nova", minutes_ago=30)

    async def scenario():
        arrive(nova, channel, 5)
        await asyncio.sleep(0.1)
        assert nova.away and not nova.told

    run(nova, scenario)


def test_tells_the_call_too_and_answers_other_messages_later(nova):
    nova.voice_chats = Calls()

    async def scenario():
        arrive(nova, place(1), 5)
        await asyncio.sleep(0.1)
        assert nova.away and "about 5 minutes" in nova.voice_chats.notes[0]
        assert not nova.told  # She wasn't talking in that text channel.

    run(nova, scenario)


def test_stays_if_she_could_not_tell_anyone(nova):
    channel, nova.works = place(1), False
    say(nova, channel, "nova", minutes_ago=2)

    async def scenario():
        arrive(nova, channel, 5)
        await asyncio.sleep(0.1)
        assert not nova.away and len(nova.told) > 1  # It answers the normal way instead.

    run(nova, scenario)


@pytest.mark.parametrize("already_said", [False, True])
def test_says_goodnight_before_falling_asleep(nova, already_said):
    channel, nova.voice_chats = place(1), Calls()
    say(nova, channel, "nova", minutes_ago=1)
    say(nova, channel, "sam", 5)
    nova._latest[1] = SimpleNamespace(id=5, author=SimpleNamespace(name="sam"), channel=channel)
    nova.sleep.state = SleepState.BEDTIME
    nova.sleep.window = (datetime(2026, 1, 1, 0), datetime(2026, 1, 1, 6))

    async def scenario():
        nova.start_going_to_bed(1, ["message"] if already_said else [])
        await asyncio.sleep(0.1)
        assert nova.sleep.state == SleepState.ASLEEP
        assert len(nova.told) == (0 if already_said else 1)
        assert "6:00 AM" in nova.voice_chats.notes[0]
        assert already_said or "6:00 AM" in nova.told[0][1]

    run(nova, scenario)


def test_says_goodnight_when_she_stayed_up_too_long(nova, monkeypatch):
    now, channel = datetime.now(), place(1)
    say(nova, channel, "nova", minutes_ago=1)
    say(nova, channel, "sam", 5)
    nova._latest[1] = SimpleNamespace(id=5, author=SimpleNamespace(name="sam"), channel=channel)
    window = (now - timedelta(hours=2), now + timedelta(hours=4))
    monkeypatch.setattr(nova, "_sleep_window", lambda config, now: window)
    nova.sleep.update(now - timedelta(hours=2), None, 90, 15)
    nova.sleep.update(now - timedelta(hours=2), window, 90, 15)

    async def scenario():
        await nova.tick([])
        assert len(nova.told) == 1 and "goodnight" in nova.told[0][1]
        assert nova.sleep.state == SleepState.ASLEEP

    run(nova, scenario)
