"""The tools NOVA's model can call: talking, reacting, GIFs, memories, people, voice, sleep and her status.

Each group of tools is a small class; its public methods are the tools themselves
(Gemini gets their names, type hints and docstrings).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, Optional

import discord

from classes.agent_helpers import (
    ChatChannel,
    can_see_memory,
    is_repeat,
    mentions_self,
    my_name_in,
    people_in,
    private_tag,
    same_text,
    split_tags,
)
from classes.config import Config
from classes.followups import FollowUps, parse_when
from classes.memory import MemoryManager, MemoryType
from classes.mood import MAX_STATUS_LENGTH, STATUS_DOTS, STATUS_KINDS, Status
from classes.people import People
from classes.presence import describe_channel, find_channel, match_channels, shared_channels
from classes.sleep import SleepState
from classes.texting import add_typo, mentions_to_pings, search_gif, split_into_texts, text_like_a_teen
from constants import DISCORD_MESSAGE_LIMIT

if TYPE_CHECKING:
    from classes.ai_agent import NovaAgent

log = logging.getLogger(__name__)

# Tool results that mean nothing changed (not counted in dream summaries).
_FAILED_PREFIXES = ("Not ", "No ", "In a DM", "You already")


class ChatTools:
    """Talking in the channel: send_message, react and send_gif."""

    def __init__(
        self,
        agent: NovaAgent,
        channel: ChatChannel,
        message: Optional[discord.Message],
        actions: list[str],
        config: Config,
        history: list[dict],
        can_save: bool = False,
    ):
        """Set up the tools for one response in one channel.

        Args:
            agent (NovaAgent): NOVA, for her sleep state, mood, people notes and limits.
            channel (ChatChannel): Where she's talking.
            message (Optional[discord.Message]): The newest message (what react reacts to), if any.
            actions (list[str]): Filled with "message", "reaction" or "gif" as she does things.
            config (Config): The current settings.
            history (list[dict]): The chat log shown to the model, for message numbers.
            can_save (bool): Whether she has her memory tools this time, so she's reminded of them.
        """
        self.agent = agent
        self.channel = channel
        self.message = message
        self.actions = actions
        self.config = config
        self.history = history
        self.can_save = can_save

    async def send_message(self, content: str, reply_to: int = 0) -> str:
        """Post your message in the channel.

        Call this at most once, with everything you want to say (put separate texts on separate lines).

        Args:
            content (str): The message.
            reply_to (int): The #number of a message to reply to, or 0 for a normal message.

        Returns:
            str: Whether it was sent, or why not.
        """
        if "message" in self.actions:
            return "Not sent: you already sent your message. You're done."
        if self.agent.sleep.state == SleepState.ASLEEP:
            return "Not sent: you're asleep."
        content = re.sub(r"(?<!\w)#\d+\s*", "", content).strip()  # Stray log numbers.
        if not content:
            return "Not sent: the message was empty."
        content = text_like_a_teen(content)
        if not content:
            return (
                "Not sent: that sounded like a customer service bot, not you. Text it the way "
                "you'd text a friend (short, lowercase, slang), or stay quiet."
            )
        my_name = my_name_in(self.channel)
        me = getattr(getattr(self.channel, "guild", None), "me", None) or getattr(self.channel, "me", None)
        if mentions_self(content, my_name) or (me is not None and f"<@{me.id}>" in content):
            return f"Not sent: @{my_name} is you. Write your own reply to the others, not a message to yourself."
        if self.message is not None and self.agent.answered_since(self.channel, self.message.id):
            return "Not sent: you already replied to this. You're done."
        if getattr(self.channel, "guild", None) is not None:
            content = mentions_to_pings(content, self.agent.user_ids)

        texts = self._split(content)
        # Small models often copy one of their earlier messages; drop those texts.
        mine = [m["content"] for m in self.agent.get_history(self.channel)[-40:] if m["username"] == f"@{my_name}"]
        new_texts = [text for text in texts if not is_repeat(text, mine)]
        if not new_texts:
            log.info("NOVA tried to repeat an earlier message in #%s; blocked it.", self.channel)
            return (
                "Not sent: you already said that earlier. Don't repeat yourself. Reply to the "
                "newest message with something new, or stay quiet."
            )
        texts = new_texts
        rng = self.agent.rng
        typo_at = rng.randrange(len(texts)) if rng.random() < self.config.texting_typo_chance else -1
        target = self._message_for(reply_to) if reply_to else None
        for index, text in enumerate(texts):
            typo = add_typo(text, rng) if index == typo_at else None
            await self._send_text(typo[0] if typo else text, target if index == 0 else None)
            if "message" not in self.actions:
                # Mark it straight away, so an error now can't make a retry post it again.
                self.actions.append("message")
            if typo:
                await asyncio.sleep(rng.uniform(0.5, 1.5))
                await self._send_text(f"*{typo[1]}")

        log.info("NOVA sent a message in #%s: %s", self.channel, " | ".join(texts))
        if self.config.people_enabled:
            recent = people_in(self.history[-8:], my_name_in(self.channel))
            self.agent.people.talked_with(recent, datetime.now())
        if self.can_save:
            return (
                "Sent. Don't send anything else. If there was anything new in the chat worth remembering "
                "and you haven't saved it yet, save it now. Then you're done."
            )
        return "Sent. You're done; don't send anything else."

    async def react(self, emoji: str, message_number: int = 0) -> str:
        """React to a message with a single emoji (e.g. 😂 or 👍) instead of, or as well as, replying.

        Args:
            emoji (str): One emoji.
            message_number (int): The #number of the message, or 0 for the newest.

        Returns:
            str: Whether it worked.
        """
        target = self._message_for(message_number) if message_number else self.message
        if target is None:
            return "There's no message with that number."
        try:
            await target.add_reaction(emoji.strip())
        except discord.HTTPException:
            return "Couldn't react with that. Use one standard emoji character like 👍."
        self.actions.append("reaction")
        log.info("NOVA reacted with %s in #%s", emoji.strip(), self.channel)
        return "Reacted."

    async def send_gif(self, search: str) -> str:
        """Post a reaction GIF found by searching for it, e.g. "excited cat" or "facepalm".

        Args:
            search (str): What to search for.

        Returns:
            str: Whether a GIF was sent, or why not.
        """
        if self.agent.sleep.state == SleepState.ASLEEP:
            return "Not sent: you're asleep."
        try:
            url = await search_gif(search, os.environ["GIPHY_API_KEY"], self.config.gifs_rating, self.agent.rng)
        except Exception as error:
            log.warning("GIF search failed: %r", error, exc_info=True)
            return "Couldn't get a GIF right now."
        if url is None:
            return "No GIF found for that. Try other words, or skip it."
        sent = await self.channel.send(url)
        self.agent.sent_ids.add(sent.id)  # So it isn't mistaken for another copy of NOVA replying.
        self.actions.append("gif")
        log.info("NOVA sent a GIF (%s) in #%s", search, self.channel)
        return "Sent the GIF."

    def _split(self, content: str) -> list[str]:
        """Split a message into quick texts (if turned on) and to Discord's length limit.

        Args:
            content (str): The whole message.

        Returns:
            list[str]: The texts to send, each at most DISCORD_MESSAGE_LIMIT characters.
        """
        texts = [content]
        if self.config.texting_split_messages:
            texts = split_into_texts(content, self.agent.rng, self.config.texting_split_chance)
        return [
            text[start : start + DISCORD_MESSAGE_LIMIT]
            for text in texts
            for start in range(0, len(text), DISCORD_MESSAGE_LIMIT)
        ]

    def _message_for(self, number: int) -> Any:
        """Return the Discord message for a chat log number.

        Args:
            number (int): The message's #number in the chat log shown to the model.

        Returns:
            Any: The ``discord.Message`` (or a ``PartialMessage``), or None if there's
            no message with that number.
        """
        if not 1 <= number <= len(self.history):
            return None
        message_id = self.history[number - 1].get("id")
        if self.message is not None and message_id == self.message.id:
            return self.message
        return self.channel.get_partial_message(message_id) if message_id else None

    async def _send_text(self, text: str, reply_to: Any = None) -> None:
        """Show "typing..." for about as long as a person would take, then send.

        Args:
            text (str): The text to send.
            reply_to (Any): A message to reply to, or None for a normal message.
        """
        config = self.config
        speed = config.typing_chars_per_second * self.agent.typing_speed_factor()
        jitter = self.agent.rng.uniform(0.8, 1.2)
        typing_time = min(config.max_typing_seconds, 0.8 + len(text) / max(speed, 1.0) * jitter)
        async with self.channel.typing():
            await asyncio.sleep(typing_time)
        if reply_to is not None:
            sent = await reply_to.reply(text, mention_author=False)
        else:
            sent = await self.channel.send(text)
        self.agent.sent_ids.add(sent.id)


class MemoryTools:
    """Saving, searching, updating and (in dreams) deleting memories."""

    def __init__(self, memory: MemoryManager, dm_with: Optional[str], private: bool):
        """Set up memory tools.

        Args:
            memory (MemoryManager): The memory store.
            dm_with (Optional[str]): The person NOVA is in a DM with, or None in a server.
            private (bool): Tag memories saved here as private to `dm_with`.
        """
        self.memory = memory
        self.dm_with = dm_with
        self.private_tag = private_tag(dm_with) if dm_with and private else None

    def tools(self, can_delete: bool) -> list[Callable]:
        """Return the memory tools.

        Args:
            can_delete (bool): Include delete_memory (only while dreaming).

        Returns:
            list[Callable]: The tool functions.
        """
        tools: list[Callable] = [self.save_memory, self.search_memories, self.update_memory]
        if can_delete:
            tools.append(self.delete_memory)
        return tools

    def save_memory(self, content: str, memory_type: str = "short_term", tags: str = "", importance: int = 2) -> str:
        """Save something to your memories. Use it often, without being asked, whenever you learn something new.

        Good for plans, stories, opinions, running jokes, events and things people tell you. If you're not sure, save it.

        Args:
            content (str): What to remember, in one sentence that makes sense on its own, with the usernames of who it's about.
            memory_type (str): quick_note (a few days), short_term (a week) or long_term (forever).
            tags (str): A comma-separated list.
            importance (int): 1 (low) to 5 (high).

        Returns:
            str: The new memory's ID, or why it wasn't saved.
        """
        content = content.strip()
        if not content:
            return "Not saved: the memory was empty."
        try:
            kind = MemoryType(memory_type.strip().lower().replace(" ", "_").replace("-", "_"))
        except ValueError:
            kind = MemoryType.SHORT_TERM  # Better kept for a week than lost.
        for old in self.memory.fetch_all_memories():
            if can_see_memory(old, self.dm_with) and same_text(old["content"], content):
                if kind == MemoryType.LONG_TERM and old["type"] != kind.value:
                    self.memory.update_memory(old["id"], memory_type=kind)
                return f"You already have that, as memory {old['id']}."
        memory_id = self.memory.store_memory(content, kind, self._tagged(split_tags(tags)), importance)
        log.info("NOVA saved memory %d (%s): %s", memory_id, kind.value, content)
        return f"Saved as memory {memory_id}."

    def search_memories(self, query: str) -> list[dict]:
        """Search saved memories by words in their content or tags.

        Args:
            query (str): Words to look for.

        Returns:
            list[dict]: Up to 20 matching memories, with their id, type, content, tags and importance.
        """
        return [
            {k: m[k] for k in ("id", "type", "content", "tags", "importance")}
            for m in self.memory.search_memories(query)
            if can_see_memory(m, self.dm_with)
        ][:20]

    def update_memory(self, memory_id: int, content: str = "", tags: str = "", importance: int = 0) -> str:
        """Change an existing memory. Leave content or tags empty, or importance 0, to keep the current value.

        Args:
            memory_id (int): The memory's id.
            content (str): The new content, or "" to keep it.
            tags (str): New comma-separated tags, or "" to keep them.
            importance (int): New importance from 1 to 5, or 0 to keep it.

        Returns:
            str: Whether it was updated.
        """
        if not self._visible(memory_id):
            return f"No memory {memory_id} found."
        updated = self.memory.update_memory(
            memory_id,
            content=content or None,
            tags=self._tagged(split_tags(tags)) if tags else None,
            importance=importance or None,
        )
        if updated:
            log.info("NOVA updated memory %d", memory_id)
        return "Updated." if updated else f"No memory {memory_id} found, or nothing to change."

    def delete_memory(self, memory_id: int) -> str:
        """Delete a memory that's a duplicate, wrong, or no longer matters (it's archived).

        Args:
            memory_id (int): The memory's id.

        Returns:
            str: Whether it was deleted.
        """
        if self._visible(memory_id) and self.memory.delete_memory(memory_id):
            log.info("NOVA deleted memory %d", memory_id)
            return "Deleted."
        return f"No memory {memory_id} found."

    def _tagged(self, tags: list[str]) -> list[str]:
        """Add the private tag to a tag list, when saving in a private DM.

        Args:
            tags (list[str]): The tags; changed in place.

        Returns:
            list[str]: The same list, with the private tag added if needed.
        """
        if self.private_tag and self.private_tag not in tags:
            tags.append(self.private_tag)
        return tags

    def _visible(self, memory_id: int) -> bool:
        """Check whether a memory exists and may be seen in this conversation.

        Args:
            memory_id (int): The memory's ID.

        Returns:
            bool: True if NOVA may see and change it here.
        """
        stored = self.memory.get_memory(memory_id)
        return stored is not None and can_see_memory(stored, self.dm_with)


class PlanningTools:
    """Notes on people and follow-ups."""

    def __init__(
        self,
        people: People,
        follow_ups: FollowUps,
        user_ids: dict[str, int],
        channel_id: Optional[int],
        dm_with: Optional[str],
    ):
        """Set up the tools for one channel or DM.

        Args:
            people (People): Per-person notes.
            follow_ups (FollowUps): Planned follow-ups.
            user_ids (dict[str, int]): Discord user IDs by lowercase username.
            channel_id (Optional[int]): Where follow-ups planned here should be asked.
            dm_with (Optional[str]): The person NOVA is in a DM with, or None in a server.
        """
        self.people = people
        self.follow_ups = follow_ups
        self.user_ids = user_ids
        self.channel_id = channel_id
        self.dm_with = dm_with

    def note_about_person(self, username: str, note: str, nickname: str = "") -> str:
        """Remember something about a specific person, e.g. "has a cat named Bean" or "plays valorant".

        Args:
            username (str): Their username.
            note (str): One short fact about them.
            nickname (str): What they like to be called, if you learned it.

        Returns:
            str: Whether it was noted.
        """
        username = username.strip().lstrip("@")
        if not self._allowed(username):
            return "In a DM you can only add notes about the person you're talking to."
        log.info("NOVA noted about @%s: %s", username, note)
        return self.people.add_note(username, note, nickname, private=bool(self.dm_with))

    def rewrite_person(self, username: str, notes: str, nickname: str = "") -> str:
        """Replace your notes on a person with a tidied list.

        Args:
            username (str): Their username.
            notes (str): All their notes (old and new), separated by semicolons, e.g. "plays valorant; has a cat named Bean".
            nickname (str): What they like to be called, if known.

        Returns:
            str: Whether the notes were changed.
        """
        username = username.strip().lstrip("@")
        if not self._allowed(username):
            return "In a DM dream you can only update notes on the person you were talking to."
        split = [n for n in re.split(r";|\n", notes) if n.strip()]
        if not split:
            return "Not changed: give at least one note."
        log.info("NOVA rewrote her notes on @%s", username)
        return self.people.rewrite(username, split, nickname, private=bool(self.dm_with))

    def add_follow_up(self, username: str, about: str, when: str) -> str:
        """Plan to ask someone how something went, e.g. about="their chemistry test", when="friday".

        Pick a time just after the thing happens.

        Args:
            username (str): Who to ask.
            about (str): What to ask about.
            when (str): "tomorrow", a day like "friday", "in 3 days", "tonight", or "2026-12-04 18:00".

        Returns:
            str: When you'll ask, or why it wasn't saved.
        """
        username = username.strip().lstrip("@")
        if not self._allowed(username):
            return "In a DM you can only plan follow-ups with the person you're talking to."
        now = datetime.now()
        try:
            due = parse_when(when, now)
        except ValueError as error:
            return f"Not saved: {error}"
        user_id = self.user_ids.get(username.lower())
        result = self.follow_ups.add(username, about, due, self.channel_id, self.dm_with, user_id, now)
        log.info("NOVA planned a follow-up with @%s about %r for %s: %s", username, about, due, result)
        return result

    def _allowed(self, username: str) -> bool:
        """Check whether NOVA may change notes or follow-ups for someone here.

        In a DM, only the person she's talking to is allowed.

        Args:
            username (str): The person, without @.

        Returns:
            bool: True if allowed.
        """
        return not self.dm_with or username.lower() == self.dm_with.lower()


class SleepTools:
    """Going to sleep and changing her sleep schedule."""

    def __init__(self, agent: NovaAgent, config: Config, chat: ChatTools):
        """Set up the sleep tools.

        Args:
            agent (NovaAgent): NOVA, for her sleep state and schedule.
            config (Config): The current settings.
            chat (ChatTools): Her chat tools for this response, for whether she said goodnight.
        """
        self.agent = agent
        self.config = config
        self.chat = chat

    def go_to_sleep(self) -> str:
        """Go to sleep for the night. If you're talking with people, say goodnight and when you'll be up first.

        Returns:
            str: Whether you're going to sleep.
        """
        if not self.agent.sleepy():
            return "It's not bedtime yet."
        self.agent.start_going_to_bed(self.chat.channel.id, self.chat.actions)
        return "You're going to sleep now. Goodnight! Don't call any more tools."

    def check_sleep_schedule(self) -> str:
        """See your sleep schedule (bedtimes and wake-up times) for the next week.

        Returns:
            str: One line per night.
        """
        agent = self.agent
        return agent.sleep_plan.describe(self.config.sleep_times(), datetime.now(), agent.sleep.window)

    def change_sleep_schedule(self, nights: str, bedtime: str, wake_up: str) -> str:
        """Change your sleep schedule, e.g. to stay up late or sleep in.

        Args:
            nights (str): "tonight" (just this once), a day like "friday" (every week), "weeknights",
                "weekends" or "every night".
            bedtime (str): 24-hour "HH:MM" (before noon means after midnight), or "none" to not go to bed,
                or "default" to go back to your normal schedule.
            wake_up (str): 24-hour "HH:MM", or "default".

        Returns:
            str: What changed, or why it wasn't changed.
        """
        agent = self.agent
        try:
            result = agent.sleep_plan.change(nights, bedtime, wake_up, datetime.now(), agent.sleep.window)
        except ValueError as error:
            return f"Not changed: {error}"
        log.info("NOVA changed her sleep schedule: %s", result)
        return f"Changed. {result}"


class StatusTools:
    """Setting her own Discord status."""

    def __init__(self, agent: NovaAgent, config: Config):
        """Set up the status tool.

        Args:
            agent (NovaAgent): NOVA, for her current status.
            config (Config): The current settings.
        """
        self.agent = agent
        self.config = config

    def tools(self) -> list[Callable]:
        """Return the status tool, if it's turned on in config.yaml.

        Returns:
            list[Callable]: The tool function, or [] if she can't set her own status.
        """
        return [self.set_status] if self.config.status_enabled and self.config.status_can_set_own else []

    def set_status(self, text: str, kind: str = "custom", dot: str = "online") -> str:
        """Change your Discord status, the line under your name that shows what you're up to.

        Use it now and then, when what you're doing changes or you think of a funny one. It isn't a reply:
        nobody gets a message about it. Everyone can see it, so never put anything private in it.

        Args:
            text (str): A few words. For any kind but custom, only the name, like "Minecraft".
            kind (str): "custom" (just your text), "playing", "listening" (to), "watching" or "competing" (in).
            dot (str): "online", "idle" (away) or "dnd" (busy).

        Returns:
            str: Whether it changed, or why not.
        """
        text = " ".join(text.split())
        kind, dot = kind.strip().lower() or "custom", dot.strip().lower() or "online"
        if self.agent.sleep.state == SleepState.ASLEEP:
            return "Not changed: you're asleep."
        if not text or len(text) > MAX_STATUS_LENGTH:
            return f"Not changed: a status needs 1 to {MAX_STATUS_LENGTH} characters."
        if kind not in STATUS_KINDS:
            return f"Not changed: kind must be one of {', '.join(STATUS_KINDS)}."
        if dot not in STATUS_DOTS:
            return f"Not changed: dot must be one of {', '.join(STATUS_DOTS)}."
        status = Status(text, kind=kind, dot=dot)
        config = self.config
        self.agent.status.set(status, datetime.now(), config.status_change_minutes_min, config.status_change_minutes_max)
        self.agent.update_presence()
        log.info("NOVA set her status: %s", status.label)
        return f"Your status is now: {status.label}"


class ChannelTools:
    """Seeing who's in a channel and who's online."""

    def __init__(self, channel: ChatChannel):
        """Set up the channel tools.

        Args:
            channel (ChatChannel): Where she's talking.
        """
        self.channel = channel

    def check_channel(self, channel_name: str = "") -> str:
        """See who's in a channel of this server and who's online. For a voice channel, see who's connected.

        Args:
            channel_name (str): The channel's name, like "general" or "Gaming VC". Leave empty for this channel.

        Returns:
            str: Everyone in it, with their status and what they're doing.
        """
        guild = getattr(self.channel, "guild", None)
        if guild is None:
            return "In a DM there's no channel list; it's just you and them."
        target = find_channel(guild, channel_name) if channel_name.strip() else self.channel
        if target is None:
            names = ", ".join(c.name for c in [*guild.text_channels, *guild.voice_channels])
            return f"No channel called {channel_name!r}. Channels here: {names}"
        return describe_channel(target)


class CallChannelTools:
    """Looking at the server's channels during a voice chat.

    What she sees may be said out loud, so she only gets channels that everyone
    in the call is allowed to read.
    """

    def __init__(self, voice_channel: Any):
        """Set up the tools for one call.

        Args:
            voice_channel (Any): The voice channel she's in.
        """
        self.voice_channel = voice_channel

    async def read_channel(self, channel_name: str, messages: int = 25) -> str:
        """Read the newest messages in a text channel.

        Use it when someone in the call asks what's going on in a channel, or about something posted there.
        Look again if they ask later, because there can be new messages.

        Args:
            channel_name (str): The channel's name, like "general".
            messages (int): How many messages, up to 50.

        Returns:
            str: The messages, oldest first, or which channels you can read.
        """
        channel, problem = self._find(channel_name)
        if channel is None:
            return problem
        limit = min(max(messages, 1), 50)
        try:
            async with asyncio.timeout(10):
                found = [message async for message in channel.history(limit=limit)]
        except (discord.HTTPException, asyncio.TimeoutError) as error:
            log.warning("Couldn't read #%s during a call: %r", channel.name, error)
            return f"Couldn't load #{channel.name} right now."
        log.info("NOVA read #%s during a call (%d messages).", channel.name, len(found))
        if not found:
            return f"#{channel.name} is empty."
        now = discord.utils.utcnow()
        lines = [_spoken_line(message, now) for message in reversed(found)]
        return "\n".join([f"Newest messages in #{channel.name}, oldest first:", *lines])

    def check_channel(self, channel_name: str = "") -> str:
        """See who's in a channel and who's online (not what they wrote). For a voice channel, see who's connected.

        Args:
            channel_name (str): The channel's name, like "general" or "Gaming VC". Leave empty for this call.

        Returns:
            str: Everyone in it, with their status and what they're doing.
        """
        if not channel_name.strip():
            return describe_channel(self.voice_channel)
        channel, problem = self._find(channel_name, voice=True)
        return problem if channel is None else describe_channel(channel)

    def _find(self, name: str, voice: bool = False) -> tuple[Any, str]:
        """Find a channel that everyone in the call may read.

        Channels somebody can't see are treated as if they don't exist, so she can't give them away.

        Args:
            name (str): What they called it.
            voice (bool): Also look for voice and stage channels.

        Returns:
            tuple[Any, str]: The channel, or None and what to tell the model.
        """
        guild = self.voice_channel.guild
        people = [member for member in self.voice_channel.members if not member.bot]
        channels = list(guild.text_channels)
        if voice:
            channels += [*guild.voice_channels, *guild.stage_channels]
        elif self.voice_channel not in channels:
            channels.append(self.voice_channel)  # A voice channel has its own text chat.
        channels = shared_channels(channels, [*people, guild.me]) if people else []
        matches = match_channels(channels, name)
        if len(matches) == 1:
            return matches[0], ""
        if matches:
            return None, f"Which one do they mean? {', '.join(channel.name for channel in matches)}"
        names = ", ".join(channel.name for channel in channels) or "none"
        return None, f"There's no channel like {name!r} that everyone in the call can see. Channels you can look at: {names}"


def _spoken_line(message: discord.Message, now: datetime) -> str:
    """Turn a Discord message into one line for her to talk about.

    Args:
        message (discord.Message): The message.
        now (datetime): The current time (with a time zone).

    Returns:
        str: The line, like "Sam (5 min ago): look at this [picture]".
    """
    minutes = int((now - message.created_at).total_seconds() // 60)
    if minutes < 60:
        ago = f"{max(minutes, 0)} min ago"
    elif minutes < 48 * 60:
        ago = f"{minutes // 60} h ago"
    else:
        ago = f"{minutes // (24 * 60)} days ago"
    me = message.guild.me if message.guild else None
    author = "You" if me is not None and message.author.id == me.id else message.author.display_name
    parts = [" ".join(message.clean_content.split())[:400]]
    for attachment in message.attachments:
        parts.append("[picture]" if (attachment.content_type or "").startswith("image/") else f"[file: {attachment.filename}]")
    parts += [f"[link preview: {embed.title[:100]}]" for embed in message.embeds if embed.title]
    parts += [f"[sticker: {sticker.name}]" for sticker in message.stickers]
    return f"{author} ({ago}): {' '.join(part for part in parts if part) or '[nothing readable]'}"


class VoiceTools:
    """Joining a voice chat when someone asks in a text channel."""

    def __init__(self, voice_chats: Any, message: discord.Message):
        """Set up the tool for one message.

        Args:
            voice_chats (Any): The ``VoiceChats`` she can join and leave.
            message (discord.Message): The message she's answering.
        """
        self.voice_chats = voice_chats
        self.message = message

    async def join_voice(self) -> str:
        """Get in the voice chat with them. Call it when someone asks you to join, hop on or come to voice (VC, call).

        It takes you to whoever asked, or to the voice channel with the most people if they aren't in one.

        Returns:
            str: Whether you joined, or why not.
        """
        try:
            name = await self.voice_chats.join_for(self.message.author, self.message.channel)
        except Exception as error:
            return f"Not joined: {error}"
        return f"You're in {name} now and can talk with everyone there out loud."


def counted(tool: Callable, label: str, counts: dict[str, int]) -> Callable:
    """Wrap a tool so each successful use is counted, for dream summaries.

    Args:
        tool (Callable): The tool function.
        label (str): What to count it as, e.g. "new memories".
        counts (dict[str, int]): Where the counts go.

    Returns:
        Callable: The wrapped tool (with the same name and docstring, so the model
        sees no difference).
    """

    @functools.wraps(tool)
    def wrapper(*args, **kwargs):
        """Run the tool and count the use if it didn't fail.

        Args:
            *args (Any): Passed to the tool.
            **kwargs (Any): Passed to the tool.

        Returns:
            Any: What the tool returned.
        """
        result = tool(*args, **kwargs)
        if isinstance(result, str) and not result.startswith(_FAILED_PREFIXES):
            counts[label] = counts.get(label, 0) + 1
        return result

    return wrapper
