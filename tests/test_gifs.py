"""Tests for sending GIFs."""

import asyncio
import random
from types import SimpleNamespace

from classes import agent_tools
from classes.agent_tools import ChatTools
from classes.config import Config
from classes.sleep import SleepState


def test_gifs_have_no_limit_and_count_as_her_own_messages(monkeypatch):
    posted = []

    async def fake_search(*args):
        return "https://giphy.com/gifs/cat"

    async def fake_send(text):
        posted.append(text)
        return SimpleNamespace(id=len(posted))

    monkeypatch.setenv("GIPHY_API_KEY", "test")
    monkeypatch.setattr(agent_tools, "search_gif", fake_search)
    agent = SimpleNamespace(sleep=SimpleNamespace(state=SleepState.AWAKE), rng=random.Random(1), sent_ids=set())
    channel = SimpleNamespace(send=fake_send)
    tools = ChatTools(agent, channel, None, [], Config(system_prompt="hi"), [])

    async def send_ten():
        return [await tools.send_gif("excited cat") for _ in range(10)]

    assert asyncio.run(send_ten()) == ["Sent the GIF."] * 10
    assert len(posted) == 10
    assert agent.sent_ids == set(range(1, 11))
