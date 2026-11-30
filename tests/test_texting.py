"""Tests for texting like a person: split messages, typos and pings."""

import random

from classes.texting import add_typo, mentions_to_pings, split_into_texts


def test_lines_become_separate_texts():
    assert split_into_texts("omg\nthat's so good\nwait really?", random.Random(1), 0.0) == [
        "omg",
        "that's so good",
        "wait really?",
    ]


def test_lists_and_code_stay_together():
    listing = "things:\n- one\n- two"
    assert split_into_texts(listing, random.Random(1), 1.0) == [listing]
    code = "```\nprint(1)\nprint(2)\n```"
    assert split_into_texts(code, random.Random(1), 1.0) == [code]


def test_no_split_chance_keeps_one_message():
    text = "That sounds really fun. I wish I could have gone too, honestly."
    assert split_into_texts(text, random.Random(1), 0.0) == [text]


def test_typo_swaps_letters_in_one_word():
    result = add_typo("honestly that sounds amazing", random.Random(4))
    assert result is not None
    typo_text, word = result
    assert typo_text != "honestly that sounds amazing"
    assert word in "honestly that sounds amazing"
    assert sorted(typo_text) == sorted("honestly that sounds amazing")


def test_no_typos_in_links_or_code():
    assert add_typo("look at https://example.com/page", random.Random(1)) is None
    assert add_typo("ok", random.Random(1)) is None


def test_mentions_become_pings_for_known_people_only():
    ids = {"sam": 123}
    assert mentions_to_pings("hey @Sam and @nobody", ids) == "hey <@123> and @nobody"
    assert mentions_to_pings("mail me at a@sam.com", ids) == "mail me at a@sam.com"
