"""NOVA stops abandoned replies by closing the connection."""

import asyncio

import pytest

from classes.ai_agent import NovaAgent


class SlowModel:
    """A model that never finishes."""

    async def act(self, chat, tools, max_prediction_rounds, **kwargs):
        await asyncio.sleep(60)


class FakeAgent:
    """Just enough of NovaAgent for run_model."""

    run_model = NovaAgent.run_model

    def __init__(self):
        self.disconnects = 0

    async def disconnect(self):
        self.disconnects += 1


def test_timeout_disconnects():
    agent = FakeAgent()
    with pytest.raises(TimeoutError):
        asyncio.run(agent.run_model(SlowModel(), None, [], 1, timeout=0.05))
    assert agent.disconnects == 1


def test_cancel_disconnects():
    agent = FakeAgent()

    async def run():
        task = asyncio.create_task(agent.run_model(SlowModel(), None, [], 1, timeout=30))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert agent.disconnects == 1
