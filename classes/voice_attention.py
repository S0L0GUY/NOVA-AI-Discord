"""Hears whether somebody in a voice chat said NOVA's name.

She decides herself when to speak, by calling a tool (see VoiceCall.respond).
This is for when she answers someone who said her name but forgets the tool.
"""

import difflib
import re
from typing import Iterable

# How her name gets written when people speak other languages.
_NAME_ELSEWHERE = ("노바", "ノバ", "ノヴァ", "нова", "诺瓦", "诺娃")


def _words(text: str) -> list[str]:
    """Split text into lowercase words.

    Args:
        text (str): The text.

    Returns:
        list[str]: The words.
    """
    return re.findall(r"\w+", text.lower())


def has_words(text: str) -> bool:
    """Check whether a transcript has words in it, not only noises.

    Args:
        text (str): What was heard. Gemini writes noises like "<noise>".

    Returns:
        bool: True if someone said something.
    """
    return bool(_words(re.sub(r"<[^<>]*>", " ", text)))


def says_name(text: str, my_names: Iterable[str], other_names: Iterable[str]) -> bool:
    """Check whether NOVA's name was said, allowing for small mistakes in the transcript.

    Args:
        text (str): What was said.
        my_names (Iterable[str]): What she's called.
        other_names (Iterable[str]): What others in the call are called, so "Noma" isn't taken for "Nova".

    Returns:
        bool: True if it was.
    """
    mine = {word for name in my_names for word in _words(name) if len(word) >= 4}
    others = {word for name in other_names for word in _words(name)} - mine
    if any(name in text.lower() for name in _NAME_ELSEWHERE):
        return True
    words = _words(text)
    pairs = [first + second for first, second in zip(words, words[1:])]  # "no va"
    if mine.intersection(words) or mine.intersection(pairs):
        return True
    return any(
        word not in others and len(word) > 4 and difflib.SequenceMatcher(None, word, name).ratio() > 0.85
        for word in words
        for name in mine
    )
