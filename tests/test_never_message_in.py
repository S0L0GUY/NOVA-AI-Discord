"""Tests for never_message_in: the channels NOVA never posts in."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from classes.agent_helpers import utc_now
from classes.ai_agent import NovaAgent
from classes.config import Config, parse_config
from classes.memory import MemoryManager
from classes.sleep import SleepState

RULES = Config(never_message_in=("rules",))


class Channel:
    """A text channel that writes down everything NOVA does in it."""

    def __init__(self, name, channel_id=1, **extra):
        self.name, self.id, self.posts = name, channel_id, []
        self.guild = SimpleNamespace(id=9, name="Server", me=SimpleNamespace(id=99, name="nova"))
        self.permissions_for = lambda me: SimpleNamespace(send_messages=True)
        self.__dict__.update(extra)

    async def send(self, text):
        self.posts.append(text)


def make_agent(tmp_path, config, history=()):
    """A real NovaAgent whose model always tries to post."""
    agent = NovaAgent(MemoryManager(tmp_path / "m.db"), lambda channel: list(history), SimpleNamespace(get=lambda: config))
    agent.people = SimpleNamespace(seen=lambda *args: None)
    agent.follow_ups = SimpleNamespace(items=[], pop_due=lambda now: {"username": "sam", "about": "the test", "channel_id": 1})

    async def respond(channel, *args):
        await channel.send("hi")
        return True

    agent._respond_once = respond
    return agent


@pytest.mark.parametrize("listed", ["rules", ["#Rules"], [" rules "], [1], ["1"]])
def test_channels_are_matched_by_name_or_id(listed):
    config = parse_config({"never_message_in": listed})
    assert not config.may_message_in(Channel("rules"))
    assert not config.may_message_in(Channel("a thread", 5, parent=Channel("rules"), parent_id=1))
    assert config.may_message_in(Channel("rules-chat", 2))
    assert config.may_message_in(SimpleNamespace(id=3, recipient=SimpleNamespace(name="rules")))  # A DM.


def test_nothing_is_listed_by_default():
    for data in ({}, {"never_message_in": None}, {"never_message_in": []}):
        assert parse_config(data).may_message_in(Channel("rules"))


@pytest.mark.parametrize("listed", [[None], [""], ["#"], [True], {"rules": 1}, 1.5])
def test_mistakes_are_explained_instead_of_letting_her_post(listed):
    with pytest.raises(ValueError, match="never_message_in"):
        parse_config({"never_message_in": listed})


@pytest.mark.parametrize("name, answers", [("rules", False), ("general", True)])
def test_pings_there_are_not_answered_and_do_not_wake_her(tmp_path, name, answers):
    async def run():
        agent, channel = make_agent(tmp_path, RULES), Channel(name)
        agent.sleep.state = SleepState.ASLEEP
        author = SimpleNamespace(id=1, name="sam")
        agent.notify(SimpleNamespace(id=5, author=author, channel=channel, content="nova?"), pinged=True, addressed=True)
        assert (agent.sleep.state != SleepState.ASLEEP) == answers
        assert bool(agent._waiting) == answers and (agent._last_channel is not None) == answers
        for task in agent._waiting.values():
            task.cancel()

    asyncio.run(run())


@pytest.mark.parametrize("name, posts", [("rules", []), ("general", ["hi"])])
def test_nothing_she_starts_herself_gets_posted_there(tmp_path, name, posts):
    now = utc_now()
    history = [
        {"id": 1, "username": "@nova", "time_sent": (now - timedelta(minutes=80)).isoformat(), "content": "yo"},
        {"id": 2, "username": "@sam", "time_sent": (now - timedelta(minutes=70)).isoformat(), "content": "hi"},
    ]

    async def run(what):
        agent, channel = make_agent(tmp_path, RULES, history), Channel(name)

        async def resolve(channel_id, user_id):
            return channel

        agent.resolve_channel = resolve
        if what == "bedtime":
            agent._last_channel = channel  # Listed after she talked there.
            await agent._bedtime_reminder(datetime.now())
        elif what == "good morning":
            await agent._say_good_morning([channel])
        elif what == "quiet":
            await agent.check_quiet_channels([channel])
        elif what == "follow-up":
            await agent._send_follow_up(RULES, datetime.now())
        else:  # Chess games talk like this.
            await agent.speak_up(channel, "(You won.)")
        return channel.posts

    for what in ("bedtime", "good morning", "quiet", "follow-up", "speak up"):
        assert asyncio.run(run(what)) == posts, what


def test_good_morning_goes_to_another_channel(tmp_path):
    recent = [{"id": 2, "username": "@sam", "time_sent": utc_now().isoformat(), "content": "hi"}]
    agent, rules, general = make_agent(tmp_path, RULES, recent), Channel("rules"), Channel("general", 2)
    asyncio.run(agent._say_good_morning([rules, general]))
    assert (rules.posts, general.posts) == ([], ["hi"])
