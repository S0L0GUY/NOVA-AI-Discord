"""Tests for the statuses NOVA sets herself, and how they're shown on Discord."""

import random
from types import SimpleNamespace

import discord
import pytest

from classes.agent_tools import StatusTools
from classes.config import Config
from classes.mood import STATUS_DOTS, STATUS_KINDS, Status, StatusRotation
from classes.sleep import SleepState


def make_tools(state=SleepState.AWAKE):
    updates = []
    agent = SimpleNamespace(
        status=StatusRotation(random.Random(1)),
        sleep=SimpleNamespace(state=state),
        update_presence=lambda: updates.append(True),
    )
    return StatusTools(agent, Config()), agent, updates


def test_she_can_set_her_own_status():
    tools, agent, updates = make_tools()
    assert "playing Stardew Valley" in tools.set_status(" Stardew\nValley ", "Playing", "dnd")
    assert agent.status.current == Status("Stardew Valley", kind="playing", dot="dnd")
    assert agent.status.text == "playing Stardew Valley"
    assert updates


@pytest.mark.parametrize("args", [("",), ("a" * 129,), ("x", "sleeping"), ("x", "custom", "invisible")])
def test_bad_statuses_are_refused(args):
    tools, agent, updates = make_tools()
    assert tools.set_status(*args).startswith("Not changed")
    assert agent.status.current is None and not updates


def test_the_tool_can_be_turned_off():
    tools, agent, _ = make_tools()
    assert tools.tools() == [tools.set_status]
    assert StatusTools(agent, Config(status_can_set_own=False)).tools() == []


def test_no_new_status_while_asleep():
    tools, agent, _ = make_tools(SleepState.ASLEEP)
    assert tools.set_status("hi").startswith("Not changed")
    assert agent.status.current is None


def test_discord_knows_every_kind_and_dot():
    assert all(kind in discord.ActivityType.__members__ for kind in STATUS_KINDS)
    assert all(dot in discord.Status.__members__ for dot in STATUS_DOTS)
