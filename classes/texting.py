"""Small things that make NOVA text like a person.

Several short messages, the odd typo she corrects, @mentions that actually
ping, and GIFs.
"""

import random
import re
from typing import Optional

import aiohttp

GIPHY_SEARCH_URL = "https://api.giphy.com/v1/gifs/search"

_LIST_LINE = re.compile(r"^\s*([-*•]|\d+[.)])\s")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=\S)")
_WORD = re.compile(r"(?<![@/:#<\w])[a-zA-Z]{4,}(?![\w/>])")
_MENTION = re.compile(r"(?<![\w<])@([\w.]{2,32})")


def split_into_texts(content: str, rng: random.Random, split_chance: float) -> list[str]:
    """Split a message into a few quick texts, like people send them.

    Separate lines become separate texts (unless it's code or a list). A
    single message is sometimes split at its sentences.

    Args:
        content (str): The message NOVA wants to send.
        rng (random.Random): Random number generator, for the chance of splitting.
        split_chance (float): Chance (0 to 1) of splitting a one-line message at
            its sentences.

    Returns:
        list[str]: The texts to send, in order (just ``[content]`` if it isn't split).
    """
    content = content.strip()
    if "```" in content:
        return [content]
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if 2 <= len(lines) <= 4 and all(len(line) <= 300 for line in lines):
        if not any(_LIST_LINE.match(line) for line in lines):
            return lines
    if len(lines) == 1 and 40 <= len(content) <= 300 and rng.random() < split_chance:
        sentences = [s for s in _SENTENCE_END.split(content) if s.strip()]
        if 2 <= len(sentences) <= 3 and all(len(s) >= 8 for s in sentences):
            return sentences
    return [content]


def add_typo(text: str, rng: random.Random) -> Optional[tuple[str, str]]:
    """Swap two letters in one word.

    Skips links and code, and words that are too short or repetitive to
    misspell convincingly.

    Args:
        text (str): The text to put a typo in.
        rng (random.Random): Random number generator, for picking the word and letters.

    Returns:
        Optional[tuple[str, str]]: The text with the typo and the correctly spelled
        word (for the "*word" correction), or None if there's no good word to misspell.
    """
    if "http" in text or "```" in text:
        return None
    words = [m for m in _WORD.finditer(text) if len(set(m.group().lower())) > 2]
    if not words:
        return None
    match = rng.choice(words)
    word = match.group()
    spots = [i for i in range(1, len(word) - 2) if word[i] != word[i + 1]]
    if not spots:
        return None
    i = rng.choice(spots)
    typo = word[:i] + word[i + 1] + word[i] + word[i + 2 :]
    return text[: match.start()] + typo + text[match.end() :], word


def mentions_to_pings(text: str, user_ids: dict[str, int]) -> str:
    """Turn "@name" into a real Discord mention for people NOVA has seen chatting.

    Args:
        text (str): The message NOVA wants to send.
        user_ids (dict[str, int]): Lowercase usernames mapped to Discord user IDs.

    Returns:
        str: The message with known "@name"s replaced by ``<@id>`` mentions.
    """

    def replace(match: re.Match) -> str:
        """Swap one "@name" match for a mention, if the name is known.

        Args:
            match (re.Match): A match of "@name" in the text.

        Returns:
            str: ``<@id>`` for a known person, otherwise the original "@name".
        """
        user_id = user_ids.get(match.group(1).lower())
        return f"<@{user_id}>" if user_id else match.group()

    return _MENTION.sub(replace, text)


async def search_gif(query: str, api_key: str, rating: str, rng: random.Random) -> Optional[str]:
    """Find a GIF on GIPHY.

    Args:
        query (str): What to search for, e.g. "happy dance".
        api_key (str): The GIPHY API key.
        rating (str): The highest content rating allowed, e.g. "pg-13".
        rng (random.Random): Random number generator, for picking one of the top results.

    Returns:
        Optional[str]: A GIPHY link (Discord shows it as the GIF), or None if
        nothing was found.

    Raises:
        RuntimeError: If GIPHY returns an error status.
        aiohttp.ClientError: If GIPHY can't be reached.
    """
    params = {"api_key": api_key, "q": query, "limit": "10", "rating": rating, "lang": "en"}
    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(GIPHY_SEARCH_URL, params=params) as response:
            if response.status != 200:
                raise RuntimeError(f"GIPHY returned HTTP {response.status}")
            data = await response.json()
    results = [gif.get("url") for gif in data.get("data") or [] if gif.get("url")]
    return rng.choice(results[:5]) if results else None


# Things small models write that no teenager texts. A sentence that starts
# with one of these is dropped from her message.
_FILLER = re.compile(
    r"^(hope (you|your|ur|everyone|the|it)|i hope|let me know|feel free|"
    r"(thanks|thank you) for (checking|welcoming|asking|reaching|sharing|the)|"
    r"i'?m (glad|happy) (to|that)|happy to help|no worries! just|"
    r"let'?s keep the|keep the (fun|vibes|good)|just dropping (a|in)|"
    r"checking (in|out)|is there anything|how can i help|great question)",
    re.IGNORECASE,
)
_SENTENCES = re.compile(r"[^.!?\n]+[.!?]*\s*")
# Emoji ranges; 💀 is put back afterwards because it's the one she's allowed.
_EMOJI = re.compile("[\U0001f000-\U0001faff☀-➿⬀-⯿️‍\U0001f1e6-\U0001f1ff]")
_CONTRACTIONS = {
    "i'm": "im",
    "don't": "dont",
    "can't": "cant",
    "won't": "wont",
    "that's": "thats",
    "it's": "its",
    "didn't": "didnt",
    "doesn't": "doesnt",
    "isn't": "isnt",
    "i've": "ive",
    "i'll": "ill",
    "what's": "whats",
    "there's": "theres",
    "wasn't": "wasnt",
    "haven't": "havent",
    "you're": "ur",
    "going to": "gonna",
    "want to": "wanna",
    "kind of": "kinda",
    "got to": "gotta",
}
_CONTRACTION = re.compile(r"\b(" + "|".join(re.escape(k) for k in _CONTRACTIONS) + r")\b", re.IGNORECASE)


def text_like_a_teen(text: str) -> str:
    """Rewrite a message so it reads like a teen texting, not a chatbot.

    Drops chatbot filler sentences ("Hope you're having a great day!"),
    markdown headings, and every emoji except 💀; then lowercases sentence
    starts, drops apostrophes ("im", "dont") and trailing periods, and swaps
    em dashes for commas. Words in ALL CAPS, links, code and mentions are left
    alone.

    Args:
        text (str): The message the model wrote.

    Returns:
        str: The rewritten message, or "" if it was nothing but filler.
    """
    if "```" in text or "http" in text:
        return text.strip()
    text = text.replace("’", "'").replace("‘", "'")
    text = re.sub(r"^\s*#+\s+", "", text, flags=re.MULTILINE)  # Markdown headings.
    text = _EMOJI.sub(lambda m: m.group() if m.group() == "\U0001f480" else "", text)
    text = re.sub(r"\s*[—–]\s*", ", ", text)  # Em and en dashes.
    lines = []
    for line in text.splitlines():
        kept = [s for s in _SENTENCES.findall(line) if s.strip() and not _FILLER.match(s.strip())]
        line = "".join(kept).strip()
        if not line:
            continue
        line = _CONTRACTION.sub(lambda m: _CONTRACTIONS[m.group().lower()], line)
        # Lowercase the first letter of each sentence, unless the word is ALL CAPS or "I".
        line = re.sub(
            r"(^|[.!?]\s+)([A-Z])([a-z])",
            lambda m: m.group(1) + m.group(2).lower() + m.group(3),
            line,
        )
        if not line.isupper():
            line = re.sub(r"\bI\b", "i", line)
        line = re.sub(r"(?<![.])\.$", "", line)  # Trailing period, but keep "...".
        line = re.sub(r"(?<=\w)!$", "", line)  # A single polite "!" at the end.
        lines.append(re.sub(r" {2,}", " ", line).strip(" ,"))
    return "\n".join(lines)
