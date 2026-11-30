"""Tests for planned follow-ups and reading times like "friday"."""

from datetime import datetime, timedelta

import pytest

from classes.followups import FollowUps, parse_when

NOW = datetime(2026, 11, 29, 15, 30)  # A Sunday afternoon.


@pytest.mark.parametrize(
    "text, expected",
    [
        ("tomorrow", datetime(2026, 11, 30, 17, 0)),
        ("friday", datetime(2026, 12, 4, 17, 0)),
        ("next friday", datetime(2026, 12, 4, 17, 0)),
        ("sunday", datetime(2026, 12, 6, 17, 0)),  # Today's weekday means next week.
        ("in 3 days", datetime(2026, 12, 2, 17, 0)),
        ("in 2 hours", datetime(2026, 11, 29, 17, 30)),
        ("in an hour", datetime(2026, 11, 29, 16, 30)),
        ("tonight", datetime(2026, 11, 29, 20, 0)),
        ("today", datetime(2026, 11, 29, 17, 0)),
        ("18:00", datetime(2026, 11, 29, 18, 0)),
        ("09:00", datetime(2026, 11, 30, 9, 0)),  # Already past today, so tomorrow.
        ("tomorrow at 9:30", datetime(2026, 11, 30, 9, 30)),
        ("friday 09:00", datetime(2026, 12, 4, 9, 0)),
        ("2026-12-04", datetime(2026, 12, 4, 17, 0)),
        ("2026-12-04 18:00", datetime(2026, 12, 4, 18, 0)),
    ],
)
def test_parse_when(text, expected):
    assert parse_when(text, NOW) == expected


def test_later_today_late_at_night_still_in_the_future():
    late = datetime(2026, 11, 29, 22, 0)
    assert parse_when("later today", late) > late


@pytest.mark.parametrize("text", ["whenever", "2020-01-01", "today 08:00"])
def test_parse_when_rejects_nonsense_and_the_past(text):
    with pytest.raises(ValueError):
        parse_when(text, NOW)


def test_add_dedupes_and_pops_when_due(tmp_path):
    follow_ups = FollowUps(tmp_path / "follow_ups.json")
    due = NOW + timedelta(hours=1)
    assert "Friday" not in follow_ups.add("@sam", "their exam", due, 1, None, 42, NOW)
    assert "already" in follow_ups.add("sam", "Their exam", due, 1, None, 42, NOW)
    assert follow_ups.pop_due(NOW) is None

    # Saved to disk.
    reloaded = FollowUps(tmp_path / "follow_ups.json")
    item = reloaded.pop_due(due + timedelta(minutes=1))
    assert item is not None and item["username"] == "sam" and item["user_id"] == 42
    assert reloaded.pop_due(due + timedelta(minutes=1)) is None


def test_very_late_follow_ups_are_dropped(tmp_path):
    follow_ups = FollowUps(tmp_path / "follow_ups.json")
    follow_ups.add("sam", "their exam", NOW, 1, None, None, NOW)
    assert follow_ups.pop_due(NOW + timedelta(days=3)) is None
    assert not follow_ups.items


def test_add_needs_a_name_and_topic(tmp_path):
    follow_ups = FollowUps(tmp_path / "follow_ups.json")
    assert follow_ups.add("", "x", NOW, 1, None, None, NOW).startswith("Not saved")
