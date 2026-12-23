"""Tests for breaking the ice in quiet text channels."""

import asyncio
import random
from datetime import timedelta
from types import SimpleNamespace

import pytest

from classes.agent_helpers import utc_now
from classes.ai_agent import NovaAgent
from classes.config import Config
from classes.sleep import SleepState


class FakeAgent:
    """Just enough of NovaAgent for check_quiet_channels."""

    check_quiet_channels = NovaAgent.check_quiet_channels
    _quiet_for = NovaAgent._quiet_for
    _may_break_silence = NovaAgent._may_break_silence

    def __init__(self, *messages, **config):
        """Each message is (id, username, minutes ago)."""
        self.history = []
        for message in messages:
            self.add(*message)
        self.config = SimpleNamespace(get=lambda: Config(**config))
        self.sleep = SimpleNamespace(state=SleepState.AWAKE)
        self.rng, self.model_lock = random.Random(1), asyncio.Lock()
        self._waiting, self._silence_wait, self._silence_tried, self._silence_posts = {}, {}, {}, []
        self.sent_ids, self.asked = {1, 100}, []

    def add(self, message_id, username, minutes):
        sent = (utc_now() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        self.history.append({"id": message_id, "username": username, "time_sent": sent, "content": "hi"})

    def get_history(self, channel):
        return self.history

    async def _respond_with_retries(self, channel, message, situation):
        self.asked.append(situation)
        self.add(100, "@nova", 0)
        return True

    def check(self):
        """Look for quiet channels; returns how often she has broken the ice so far."""
        allowed = SimpleNamespace(send_messages=True)
        guild = SimpleNamespace(me=SimpleNamespace(name="nova"))
        channel = SimpleNamespace(id=1, name="general", guild=guild, permissions_for=lambda me: allowed)
        asyncio.run(self.check_quiet_channels([channel]))
        return len(self.asked)


def test_breaks_the_ice_once_until_someone_talks():
    agent = FakeAgent((1, "@nova", 80), (2, "@sam", 70))
    assert agent.check() == 1
    assert "70 minutes" in agent.asked[0] and "something new" in agent.asked[0]
    agent.history[-1]["time_sent"] = agent.history[0]["time_sent"]  # Nobody answered for a long time.
    assert agent.check() == 1
    agent.add(3, "@sam", 65)
    assert agent.check() == 2


def test_also_when_she_had_the_last_word():
    assert FakeAgent((2, "@sam", 71), (1, "@nova", 70)).check() == 1
    # Not if that was before a restart: it may have been her breaking the ice.
    assert FakeAgent((2, "@sam", 71), (50, "@nova", 70)).check() == 0


@pytest.mark.parametrize(
    "messages, config",
    [
        ([(1, "@nova", 30), (2, "@sam", 20)], {}),  # Not quiet for long enough.
        ([(1, "@nova", 500), (2, "@sam", 400)], {}),  # Nobody's been around for hours.
        ([(2, "@sam", 400), (1, "@nova", 70)], {}),
        ([(2, "@sam", 70)], {}),  # She doesn't chat there.
        ([(1, "@nova", 80), (2, "@sam", 70)], {"idle_enabled": False}),
        ([(1, "@nova", 80), (2, "@sam", 70)], {"idle_max_per_day": 0}),
        ([(1, "@nova", 80), (2, "@sam", 70)], {"idle_channels": ("games",)}),
    ],
)
def test_stays_quiet(messages, config):
    assert FakeAgent(*messages, **config).check() == 0


def test_stays_quiet_at_bedtime():
    agent = FakeAgent((1, "@nova", 80), (2, "@sam", 70))
    agent.sleep.state = SleepState.BEDTIME
    assert agent.check() == 0
