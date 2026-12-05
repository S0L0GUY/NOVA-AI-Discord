"""Tests for the small helpers the agent uses to build prompts."""

from types import SimpleNamespace

from classes.agent_helpers import (
    can_see_memory,
    dm_partner,
    final_answer,
    load_json,
    looks_like_reply,
    messages_after,
    people_in,
    private_tag,
    save_json,
    split_tags,
)


def test_final_answer_drops_reasoning():
    assert final_answer("<think>hmm what to say</think>hey!") == "hey!"
    assert final_answer("just text") == "just text"


def test_looks_like_reply():
    assert looks_like_reply("lol yeah that's wild")
    assert not looks_like_reply("")


def test_dm_partner():
    dm = SimpleNamespace(recipient=SimpleNamespace(name="Sam"))
    assert dm_partner(dm) == "Sam"
    assert dm_partner(SimpleNamespace(guild=object())) is None


def test_private_memories_only_in_their_dm():
    memory = {"tags": [private_tag("sam")]}
    assert can_see_memory(memory, "sam")
    assert not can_see_memory(memory, None)
    assert not can_see_memory(memory, "alex")
    assert can_see_memory({"tags": ["music"]}, None)


def test_split_tags_trims_and_skips_empty():
    assert split_tags(" a, b ,, ") == ["a", "b"]
    assert not split_tags("")


def test_people_in_skips_nova_and_duplicates():
    messages = [{"username": "@sam"}, {"username": "@nova"}, {"username": "@sam"}, {"username": "@alex"}]
    assert people_in(messages, "nova") == ["sam", "alex"]


def test_messages_after_uses_ids_within_the_same_second():
    messages = [
        {"time_sent": "2026-11-30T10:00:00", "id": 1},
        {"time_sent": "2026-11-30T10:00:00", "id": 2},
        {"time_sent": "2026-11-30T10:00:01", "id": 3},
    ]
    mark = {"time": "2026-11-30T10:00:00", "id": 1}
    assert [m["id"] for m in messages_after(messages, mark, "")] == [2, 3]
    assert [m["id"] for m in messages_after(messages, None, "2026-11-30T09:00:00")] == [1, 2, 3]


def test_json_round_trip_and_broken_files(tmp_path):
    path = tmp_path / "deep" / "data.json"
    save_json(path, {"a": "é"})
    assert load_json(path, None) == {"a": "é"}
    assert load_json(tmp_path / "missing.json", []) == []
    path.write_text("{broken", encoding="utf-8")
    assert load_json(path, "default") == "default"


def test_is_repeat():
    from classes.agent_helpers import is_repeat

    earlier = ["lol she's probably just checking her phone for updates 😂 but hey, 4 minutes is nothing! gotta keep up"]
    assert is_repeat("lol she's probably just checking her phone for updates 😂 but hey, 4 minutes is nothing!", earlier)
    assert is_repeat("LOL shes probably just checking her phone for updates", earlier)
    assert not is_repeat("so what's up? you wanna talk about minecraft or stardew valley?", earlier)
    assert not is_repeat("lol", ["lol"])
