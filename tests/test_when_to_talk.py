"""Tests for when NOVA talks: not on every text message, always when she's asked, and joining voice when invited."""

import asyncio
from types import SimpleNamespace

import pytest

from classes.agent_helpers import wants_me_in_voice
from tests.test_leaving import Calls, arrive, fixture_nova, place, run, say  # noqa: F401  # pylint: disable=unused-import


def message(channel, who="sam", text="hi", message_id=5, **extra):
    fields = {"mentions": [], "reference": None, **extra}
    return SimpleNamespace(id=message_id, author=SimpleNamespace(id=1, name=who), channel=channel, content=text, **fields)


@pytest.fixture(name="dice")
def fixture_dice(nova):
    """NOVA stays at her phone, and every roll of the dice is `dice.value`."""
    dice = SimpleNamespace(value=0.99, random=lambda: dice.value, uniform=lambda low, high: low)
    nova._maybe_go_afk = lambda config, now: None
    nova.rng = dice
    return dice


def heard(nova, *texts, **kwargs):
    """Someone writes messages in a channel; returns (situation, may send) for each time she looked."""
    channel, seen, old = kwargs.pop("channel", None) or place(1), [], nova._respond_once

    async def respond(where, msg, situation, actions, config, allow_send, reply_only):
        seen.append((situation, allow_send))
        return allow_send and await old(where, msg, situation, actions, config, allow_send, reply_only)

    nova._respond_once = respond

    async def scenario():
        for number, text in enumerate(texts, start=5 + len(nova.get_history(channel))):
            say(nova, channel, kwargs.get("who", "sam"), number)
            nova.notify(message(channel, text=text, message_id=number, **kwargs))
            await asyncio.sleep(0.05)

    run(nova, scenario)
    return seen


def test_only_reads_along_most_of_the_time(nova, dice):
    ((situation, may_send),) = heard(nova, "lol same")
    assert not may_send and "reading along" in situation and "save_memory" in situation


def test_sometimes_chimes_in(nova, dice):
    dice.value = 0.1
    assert [may_send for _, may_send in heard(nova, "lol same")] == [True]


def test_keeps_talking_with_someone_but_not_forever(nova, dice):
    channel = place(1)
    say(nova, channel, "sam", 1)
    say(nova, channel, "nova", 2)
    dice.value = 0.5
    assert [may for _, may in heard(nova, "haha yeah", channel=channel)] == [True]
    dice.value = 0.7
    assert [may for _, may in heard(nova, "ok", channel=channel)] == [False]
    assert [may for _, may in heard(nova, "wait why?", channel=channel)] == [True]


@pytest.mark.parametrize("case", ["long ago", "for someone else", "other people talking"])
def test_does_not_take_every_question_for_hers(nova, dice, case):
    channel, extra = place(1), {}
    say(nova, channel, "sam", 1, minutes_ago=20)
    say(nova, channel, "nova", 2, minutes_ago=20 if case == "long ago" else 0)
    if case == "for someone else":
        extra["mentions"] = [object()]
    if case == "other people talking":
        say(nova, channel, "alex", 3)
        extra["who"] = "kim"
    assert [may for _, may in heard(nova, "wait why?", channel=channel, **extra)] == [False]


def test_always_answers_when_addressed_and_in_dms(nova, dice):
    async def scenario():
        arrive(nova, place(1), 5)
        await asyncio.sleep(0.05)

    nova.notify = lambda msg, addressed, notify=nova.notify: notify(message(msg.channel), addressed=addressed)
    run(nova, scenario)
    assert "@sam is talking to you" in nova.told[0][1]
    dm = SimpleNamespace(id=2, guild=None, recipient=SimpleNamespace(name="sam"), me=SimpleNamespace(name="nova"))
    assert nova._wants_to_talk(dm, message(dm))


@pytest.mark.parametrize(
    "text",
    [
        "Can you join the VC?",
        "Nova join vc",
        "nova join back plz",
        "hop on call",
        "join VC nova",
        "get in voice bro",
        "come to vc",
    ],
)
def test_notices_being_asked_into_voice(text):
    assert wants_me_in_voice(text)


@pytest.mark.parametrize(
    "text", ["the tts voice is broken", "join my server", "I joined the vc", "were you in VC?", "call me"]
)
def test_other_messages_are_not_invitations(text):
    assert not wants_me_in_voice(text)


@pytest.mark.parametrize("already_in", [False, True])
def test_is_told_to_join_when_asked_even_without_her_name(nova, dice, already_in):
    channel = place(1)
    channel.guild.id = 9
    nova.voice_chats = Calls()
    nova.voice_chats.calls = {9: object()} if already_in else {}
    ((situation, may_send),) = heard(nova, "can you join the vc?", channel=channel)
    assert may_send and ("call join_voice now" in situation) == (not already_in)


def test_picks_up_her_phone_when_asked_into_voice(nova, dice):
    channel = place(1)
    channel.guild.id = 9
    nova.voice_chats = Calls()
    nova.voice_chats.calls = {}
    nova._go_away(5)

    async def scenario():
        say(nova, channel, "sam", 5)
        nova.notify(message(channel, text="nova join vc"), pinged=False, addressed=True)
        await asyncio.sleep(0.05)
        assert not nova.away and "call join_voice now" in nova.told[0][1]

    run(nova, scenario)
