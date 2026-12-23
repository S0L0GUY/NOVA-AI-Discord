"""NOVA's nightly dreams: going over the day's chats to tidy up what she remembers."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Callable, Optional

from classes.agent_helpers import (
    can_see_memory,
    format_message,
    load_json,
    memory_line,
    messages_after,
    people_in,
    save_json,
    utc_now,
)
from classes.agent_tools import MemoryTools, PlanningTools, counted
from classes.config import Config
from classes.gemini_backend import GeminiChat
from classes.sleep import SleepState
from constants import DREAM_INSTRUCTIONS, DREAMS_PATH, MAX_DREAM_ROUNDS

if TYPE_CHECKING:
    from classes.ai_agent import NovaAgent

log = logging.getLogger(__name__)

# A conversation needs at least this many new messages from people to dream about.
MIN_NEW_MESSAGES = 3
# Labels for the console summary, by tool name.
_LABELS = {
    "save_memory": "memories saved",
    "update_memory": "memories updated",
    "delete_memory": "memories archived",
    "rewrite_person": "people updated",
    "add_follow_up": "follow-ups planned",
}


class Dreamer:
    """Runs NOVA's dream once a night, after she's been asleep for a while."""

    def __init__(self, agent: NovaAgent, get_conversations: Optional[Callable[[], list[dict]]]):
        """Set up dreaming.

        Args:
            agent (NovaAgent): NOVA, for her model, memories, people notes and sleep state.
            get_conversations (Optional[Callable[[], list[dict]]]): Returns every stored
                conversation, as dicts with "key", "label", "dm_with", "channel_id",
                "my_name" and "messages". None turns dreaming off.
        """
        self.agent = agent
        self.get_conversations = get_conversations
        self.task: Optional[asyncio.Task] = None
        self.dreamed_night: Optional[datetime] = None  # Bedtime of the night fully dreamed.

    @property
    def running(self) -> bool:
        """Check whether she's dreaming right now.

        Returns:
            bool: True while a dream is in progress.
        """
        return self.task is not None and not self.task.done()

    def stop(self) -> None:
        """Stop dreaming (e.g. someone woke her up). She finishes another time."""
        if self.running and self.task is not None:
            self.task.cancel()

    def maybe_start(self, config: Config, now: datetime) -> None:
        """Start tonight's dream once she's been asleep for a while.

        Does nothing if she's awake, already dreaming, or has already dreamed tonight.

        Args:
            config (Config): The current settings (for dreams_after_minutes).
            now (datetime): The current local time.
        """
        sleep = self.agent.sleep
        if sleep.state != SleepState.ASLEEP or self.get_conversations is None or self.running:
            return
        window = sleep.window
        if window is None or self.dreamed_night == window[0]:
            return
        asleep_for = now - max(window[0], sleep.last_activity or window[0])
        if asleep_for >= timedelta(minutes=config.dreams_after_minutes):
            self.task = asyncio.create_task(self.dream(window[0]))

    async def dream(self, night: datetime) -> None:
        """Go over each conversation since the last dream and tidy up memories.

        Progress is saved after each conversation, so an interrupted dream carries
        on where it stopped next time.

        Args:
            night (datetime): Bedtime of the night she's dreaming in.

        Raises:
            asyncio.CancelledError: If she's woken up mid-dream.
        """
        assert self.get_conversations is not None
        progress = load_json(DREAMS_PATH, {})
        default_since = (utc_now() - timedelta(days=1)).isoformat(timespec="seconds")
        log.info("NOVA is dreaming (going over today's chats)...")
        try:
            for convo in self.get_conversations():
                if self.agent.sleep.state != SleepState.ASLEEP:
                    log.info("NOVA woke up mid-dream; she'll finish later.")
                    return
                new = messages_after(convo["messages"], progress.get(convo["key"]), default_since)
                if not await self._dream_if_worth_it(convo, new):
                    continue  # Failed; try this one again next time.
                if new:
                    progress[convo["key"]] = {"time": new[-1]["time_sent"], "id": new[-1].get("id")}
                    save_json(DREAMS_PATH, progress)
            self.dreamed_night = night
            log.info("NOVA finished dreaming.")
        except asyncio.CancelledError:
            log.info("NOVA's dream was interrupted; she'll finish later.")
            raise

    async def _dream_if_worth_it(self, convo: dict, new: list[dict]) -> bool:
        """Dream about a conversation if enough happened in it.

        Args:
            convo (dict): The conversation (see __init__).
            new (list[dict]): Its messages since the last dream.

        Returns:
            bool: False only if a dream failed or she woke up, so it's tried again later.
        """
        me = f"@{convo['my_name']}"
        if sum(1 for m in new if m["username"] != me) < MIN_NEW_MESSAGES:
            return True
        config = self.agent.config.get()
        async with self.agent.model_lock:
            if self.agent.sleep.state != SleepState.ASLEEP:
                return False
            return await self._dream_about(convo, new[-config.dreams_max_messages :], config)

    async def _dream_about(self, convo: dict, messages: list[dict], config: Config) -> bool:
        """Dream about one conversation: let the model update memories, notes and follow-ups.

        Args:
            convo (dict): The conversation (see __init__).
            messages (list[dict]): The messages to go over, oldest first.
            config (Config): The current settings.

        Returns:
            bool: True if the dream finished, False if it failed.
        """
        counts: dict[str, int] = {}
        try:
            model = await self.agent.get_model(config)
            chat = GeminiChat(f"{self.agent.persona(config)}\n\n{DREAM_INSTRUCTIONS}")
            chat.add_user_message(self._prompt(convo, messages))
            tools = self._tools(convo, counts, config)
            await self.agent.run_model(model, chat, tools, MAX_DREAM_ROUNDS, config.dreams_timeout_seconds)
        except Exception as error:  # (Being woken up cancels this; that isn't caught here.)
            log.warning("Dream about %s failed: %r", convo["label"], error, exc_info=True)
            return False
        summary = ", ".join(f"{n} {what}" for what, n in counts.items()) or "nothing new"
        log.info("  Dreamed about %s%s: %s", convo["label"], " (DM)" if convo.get("dm_with") else "", summary)
        return True

    def _prompt(self, convo: dict, messages: list[dict]) -> str:
        """Build the dream prompt: where, her memories, people notes and the chat.

        Args:
            convo (dict): The conversation (see __init__).
            messages (list[dict]): The messages to go over, oldest first.

        Returns:
            str: The prompt for the model.
        """
        dm_with = convo.get("dm_with")
        my_name = convo["my_name"]
        memories = [
            m
            for m in self.agent.memory.fetch_memories(order_by="importance DESC, updated_at DESC")
            if can_see_memory(m, dm_with)
        ][:60]
        people_lines = self.agent.people.describe(people_in(messages, my_name), dm_with, datetime.now(), limit=20)
        where = (
            f"Your private DM with @{dm_with} (keep anything private to them in their notes)" if dm_with else convo["label"]
        )
        return "\n".join(
            [
                f"Today's chat in: {where}",
                f"Your local time: {datetime.now():%A %Y-%m-%d %H:%M}",
                f"Your username: @{my_name}",
                "",
                "Your memories:",
                *([memory_line(m) for m in memories] or ["(no memories yet)"]),
                "",
                "What you know about the people here:",
                *(people_lines or ["(nothing yet)"]),
                "",
                "The chat, oldest first (times in UTC):",
                *(format_message(m, my_name, {}, False) for m in messages),
                "",
                "(Go over this chat and update your memories, people notes and follow-ups. Write (done) when finished.)",
            ]
        )

    def _tools(self, convo: dict, counts: dict[str, int], config: Config) -> list[Callable]:
        """Return the tools she can use while dreaming.

        Memories (including delete), people notes and follow-ups, each counted
        for the summary printed afterwards.

        Args:
            convo (dict): The conversation (see __init__).
            counts (dict[str, int]): Filled with how many times each kind of change was made.
            config (Config): The current settings.

        Returns:
            list[Callable]: The tool functions.
        """
        dm_with = convo.get("dm_with")
        agent = self.agent
        memory = MemoryTools(agent.memory, dm_with, config.dm_memories_private)
        tools = memory.tools(can_delete=True)
        planning = PlanningTools(agent.people, agent.follow_ups, agent.user_ids, convo.get("channel_id"), dm_with)
        if config.people_enabled:
            tools.append(planning.rewrite_person)
        if config.follow_ups_enabled:
            tools.append(planning.add_follow_up)
        return [counted(tool, _LABELS[tool.__name__], counts) if tool.__name__ in _LABELS else tool for tool in tools]
