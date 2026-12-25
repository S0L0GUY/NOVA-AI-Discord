"""Works out who each DM is with, which Discord leaves out of new messages."""

import logging
from typing import Any, Optional

import discord

log = logging.getLogger(__name__)

# What a DM is called in the server store when nobody knows who it's with, before the channel ID.
UNKNOWN_DM = "dm-"


class DirectMessages:
    """Finds the person each DM is with, and remembers them until NOVA stops."""

    def __init__(self, bot: discord.Client):
        """Start without knowing anyone.

        Args:
            bot (discord.Client): NOVA's connection to Discord.
        """
        self.bot = bot
        self.people: dict[int, Any] = {}  # The DM channel's ID to the person.

    def is_command_reply(self, message: discord.Message) -> bool:
        """Check whether a message is a "/" command's answer that only one person can see.

        Discord sends these without saying which server they're in, so they look like DMs.

        Args:
            message (discord.Message): The new message.

        Returns:
            bool: True if it isn't really part of any chat.
        """
        if message.flags.ephemeral:
            return True
        if not isinstance(message.channel, discord.DMChannel):
            return False
        return getattr(self.bot.get_channel(message.channel.id), "guild", None) is not None

    async def add_person(self, message: discord.Message) -> None:
        """Fill in who a new message's DM is with, if Discord didn't say.

        Args:
            message (discord.Message): The new message. Nothing happens if it's in a server.
        """
        channel = message.channel
        if not isinstance(channel, discord.DMChannel) or channel.recipient:
            return
        person: Any = self.people.get(channel.id)
        if person is None:
            if self.bot.user is None or message.author.id != self.bot.user.id:
                person = message.author
            else:  # NOVA wrote first, so ask Discord who she wrote to.
                person = getattr(await self._find_channel(channel.id), "recipient", None)
        if person is not None:
            self.people[channel.id] = person
            channel.recipients = [person]

    async def name_saved(self, dms: dict[str, list[dict]]) -> dict[str, list[dict]]:
        """Rename saved DMs that only have a channel ID to the person's username.

        "/" command answers that were saved as DMs are left out. A DM that Discord
        can't find keeps its old name.

        Args:
            dms (dict[str, list[dict]]): The saved messages of each DM, by name.

        Returns:
            dict[str, list[dict]]: The same, with usernames like "@sam".
        """
        named: dict[str, list[dict]] = {}
        for name, messages in dms.items():
            channel_id = name.removeprefix(UNKNOWN_DM)
            if name.startswith(UNKNOWN_DM) and channel_id.isdigit():
                channel = await self._find_channel(int(channel_id))
                if getattr(channel, "guild", None) is not None:
                    log.info("Removed %d / command answers that were saved as a DM.", len(messages))
                    continue
                person = getattr(channel, "recipient", None)
                if person is not None:
                    self.people[int(channel_id)] = person
                    name = f"@{person.name}"
            # They can already have a DM under their username, so put the two together.
            named[name] = sorted(named.get(name, []) + messages, key=lambda message: message.get("time_sent") or "")
        return named

    async def _find_channel(self, channel_id: int) -> Optional[Any]:
        """Look up a channel, asking Discord if NOVA doesn't have it yet.

        Args:
            channel_id (int): The channel's ID.

        Returns:
            Optional[Any]: The channel, or None if Discord can't find it.
        """
        channel = self.bot.get_channel(channel_id)
        if channel is not None:
            return channel
        try:
            return await self.bot.fetch_channel(channel_id)
        except (discord.DiscordException, OSError) as error:
            log.warning("Couldn't find out who DM %s is with: %r", channel_id, error)
            return None
