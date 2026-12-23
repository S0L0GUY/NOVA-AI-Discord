"""Tests for NOVA's mood, energy and Discord status."""

import random
from datetime import datetime, timedelta

from classes.mood import Mood, Status, StatusRotation

NOON = datetime(2026, 11, 30, 12, 0)


def test_woken_makes_her_grumpy_for_a_while():
    mood = Mood(random.Random(1))
    mood.on_woken(NOON)
    assert mood.current(NOON + timedelta(minutes=10), None, False)[0] == "grumpy"
    assert mood.current(NOON + timedelta(hours=2), None, False)[0] != "grumpy"


def test_lots_of_attention_makes_her_hyped():
    mood = Mood(random.Random(1))
    for minute in range(5):
        mood.on_chat(NOON + timedelta(minutes=minute), addressed=True)
    assert mood.current(NOON + timedelta(minutes=6), None, False)[0] == "hyped"
    assert mood.typing_speed(NOON + timedelta(minutes=6), None, False) > 1


def test_sleepy_means_tired_and_low_energy():
    mood_name, energy = Mood(random.Random(1)).current(NOON, 0.0, True)
    assert mood_name == "tired" and energy <= 20


def test_energy_is_in_range_all_day():
    mood = Mood(random.Random(2))
    for hour in range(24):
        _, energy = mood.current(NOON.replace(hour=hour), None, False)
        assert 0 <= energy <= 100
    assert "energy" in mood.prompt_line(NOON, None, False).lower()


def test_status_picks_fitting_options_and_waits():
    status = StatusRotation(random.Random(3))
    options = (Status("gaming", 18, 2), Status("at school", 8, 15))
    assert status.due(NOON)
    assert status.pick(NOON, options, 60, 120) == "at school"
    assert not status.due(NOON + timedelta(minutes=30))
    assert status.due(NOON + timedelta(hours=3))
    assert status.pick(NOON.replace(hour=23), options, 60, 120) == "gaming"  # Wraps past midnight.
    status.clear()
    assert status.text is None and status.due(NOON)
