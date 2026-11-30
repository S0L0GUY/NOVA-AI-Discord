"""Tests for NOVA's notes about people."""

from datetime import datetime, timedelta

from classes.people import MAX_NOTES, People

NOW = datetime(2026, 11, 30, 12, 0)


def test_notes_are_saved_and_described(tmp_path):
    people = People(tmp_path / "people.json")
    people.add_note("@Sam", "plays bass", nickname="Sammy")
    people.add_note("sam", "plays bass")  # Duplicate, ignored.
    people.talked_with(["sam"], NOW - timedelta(days=2))

    reloaded = People(tmp_path / "people.json")
    profile = reloaded.get("SAM")
    assert profile is not None
    assert profile["notes"] == ["plays bass"]
    lines = reloaded.describe(["sam"], None, NOW, 5)
    assert len(lines) == 1 and "Sammy" in lines[0] and "plays bass" in lines[0]


def test_private_notes_only_in_their_dm(tmp_path):
    people = People(tmp_path / "people.json")
    people.add_note("sam", "is nervous about the exam", private=True)
    assert "nervous" not in " ".join(people.describe(["sam"], None, NOW, 5))
    assert "nervous" not in " ".join(people.describe(["sam"], "alex", NOW, 5))
    assert "nervous" in " ".join(people.describe(["sam"], "sam", NOW, 5))


def test_notes_are_capped_and_rewritable(tmp_path):
    people = People(tmp_path / "people.json")
    for number in range(MAX_NOTES + 5):
        people.add_note("sam", f"fact {number}")
    profile = people.get("sam")
    assert profile is not None and len(profile["notes"]) == MAX_NOTES
    people.rewrite("sam", ["just one fact"])
    assert people.get("sam")["notes"] == ["just one fact"]


def test_unknown_people_are_not_described(tmp_path):
    people = People(tmp_path / "people.json")
    assert people.get("nobody") is None
    assert not people.describe(["nobody"], None, NOW, 5)
