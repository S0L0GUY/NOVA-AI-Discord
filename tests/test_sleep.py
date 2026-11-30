"""Tests for NOVA's sleep schedule and sleep states."""

from datetime import date, datetime, time, timedelta

import pytest

from classes.sleep import SleepCycle, SleepPlan, SleepState, parse_clock, sleep_window

BASE = {
    day: (time(0, 0), time(8, 0)) for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
}


def test_parse_clock_reads_text_and_yaml_minutes():
    assert parse_clock("23:30") == time(23, 30)
    assert parse_clock(360) == time(6, 0)  # YAML reads 06:00 as 360 minutes.


@pytest.mark.parametrize("bad", ["25:00", "noon", "12:75"])
def test_parse_clock_rejects_bad_times(bad):
    with pytest.raises(ValueError):
        parse_clock(bad)


def test_plan_change_and_reset(tmp_path):
    plan = SleepPlan(tmp_path / "changes.json")
    now = datetime(2026, 11, 30, 15, 0)  # A Monday.
    result = plan.change("friday", "02:00", "10:00", now, None)
    assert "02:00" in result
    assert plan.night_for(date(2026, 12, 4), BASE) == (time(2, 0), time(10, 0))

    # Saved to disk, so a new plan sees it.
    assert SleepPlan(tmp_path / "changes.json").night_for(date(2026, 12, 4), BASE) == (time(2, 0), time(10, 0))

    plan.change("friday", "default", "default", now, None)
    assert plan.night_for(date(2026, 12, 4), BASE) == BASE["friday"]


def test_plan_no_bedtime_and_bad_nights(tmp_path):
    plan = SleepPlan(tmp_path / "changes.json")
    now = datetime(2026, 11, 30, 15, 0)
    plan.change("weekends", "none", "", now, None)
    assert plan.night_for(date(2026, 12, 5), BASE) is None  # Saturday
    with pytest.raises(ValueError):
        plan.change("someday", "01:00", "09:00", now, None)


def test_sleep_window_finds_the_night():
    now = datetime(2026, 11, 30, 3, 0)
    window = sleep_window(lambda day: BASE["monday"], now)
    assert window is not None
    assert window[0] <= now < window[1]
    assert sleep_window(lambda day: BASE["monday"], datetime(2026, 11, 30, 12, 0)) is None


def test_cycle_bedtime_then_falls_asleep_then_wakes():
    cycle = SleepCycle()
    day = datetime(2026, 11, 30, 23, 0)
    assert cycle.update(day, None, 30, 20) is None  # Awake in the evening.

    night = (datetime(2026, 12, 1, 0, 0), datetime(2026, 12, 1, 8, 0))
    assert cycle.update(night[0], night, 30, 20) == "bedtime"
    assert cycle.state == SleepState.BEDTIME
    assert cycle.update(night[0] + timedelta(minutes=31), night, 30, 20) == "fell_asleep"
    assert cycle.on_message(night[0] + timedelta(hours=1), pinged=False) == "ignore"
    assert cycle.update(night[1], None, 30, 20) == "woke_up"
    assert cycle.state == SleepState.AWAKE


def test_cycle_starts_asleep_at_night_and_ping_wakes_her():
    cycle = SleepCycle()
    night = (datetime(2026, 12, 1, 0, 0), datetime(2026, 12, 1, 8, 0))
    assert cycle.update(night[0] + timedelta(hours=2), night, 30, 20) == "asleep_on_start"
    assert cycle.on_message(night[0] + timedelta(hours=2), pinged=True) == "woken"
    assert cycle.state == SleepState.WOKEN
    later = night[0] + timedelta(hours=2, minutes=21)
    assert cycle.update(later, night, 30, 20) == "dozed_off"


def test_cycle_bedtime_moved_is_not_a_morning():
    cycle = SleepCycle()
    cycle.update(datetime(2026, 11, 30, 22, 0), None, 30, 20)
    night = (datetime(2026, 12, 1, 0, 0), datetime(2026, 12, 1, 8, 0))
    cycle.update(night[0], night, 30, 20)
    assert cycle.update(night[0] + timedelta(minutes=5), None, 30, 20) == "bedtime_moved"
