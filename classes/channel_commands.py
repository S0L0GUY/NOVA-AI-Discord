"""The /nova_channels commands: choosing in Discord where NOVA stays quiet."""

import logging
from typing import Any, Optional, Union

import discord
from discord import app_commands

from classes.config import ConfigFile

log = logging.getLogger(__name__)

# What someone can pick. These work even for channels NOVA can't see.
PickedChannel = Union[app_commands.AppCommandChannel, app_commands.AppCommandThread]

MAX_LISTED = 60  # Fits in one Discord message.


class ChannelCommands(app_commands.Group):
    """/nova_channels mute, unmute and list. Only for people who can manage the server."""

    def __init__(self, config: ConfigFile):
        """Set up the commands.

        Args:
            config (ConfigFile): The settings, which remember the channels.
        """
        super().__init__(
            name="nova_channels",
            description="Choose channels where NOVA stays quiet",
            guild_only=True,
            default_permissions=discord.Permissions(manage_guild=True),
        )
        self.config = config

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        """Refuse people who can't manage the server, even if Discord shows them the commands.

        Args:
            interaction (discord.Interaction): The use of a command.

        Returns:
            bool: Whether they may use it.
        """
        if interaction.permissions.manage_guild:
            return True
        await _answer(interaction, "only people who can manage the server can do that")
        return False

    @app_commands.command(name="mute", description="Stop NOVA from messaging in a channel")
    @app_commands.describe(channel="Where she should stay quiet (this channel if you don't choose)")
    async def mute(self, interaction: discord.Interaction, channel: Optional[PickedChannel] = None) -> None:
        """Silence her in a channel.

        Args:
            interaction (discord.Interaction): The use of the command, to answer.
            channel (Optional[PickedChannel]): The channel, or None for this one.
        """
        place = _place(interaction, channel)
        if place.type == discord.ChannelType.category:
            await _answer(interaction, "that's a category, pick the channels inside it one by one")
        elif not self.config.get().may_message_in(place):
            await _answer(interaction, f"i already stay quiet in <#{place.id}>")
        elif await self._save(interaction, place, quiet=True):
            await _answer(interaction, f"ok, i won't message in <#{place.id}> anymore")

    @app_commands.command(name="unmute", description="Let NOVA message in a channel again")
    @app_commands.describe(channel="Where she may talk again (this channel if you don't choose)")
    async def unmute(self, interaction: discord.Interaction, channel: Optional[PickedChannel] = None) -> None:
        """Let her talk in a channel again.

        Args:
            interaction (discord.Interaction): The use of the command, to answer.
            channel (Optional[PickedChannel]): The channel, or None for this one.
        """
        place = _place(interaction, channel)
        if self.config.get().may_message_in(place):
            await _answer(interaction, f"i can already message in <#{place.id}>")
            return
        if not await self._save(interaction, place, quiet=False):
            return
        if self.config.get().may_message_in(place):
            await _answer(interaction, f"ok, i can message in <#{place.id}> again")
            return
        parent_id = getattr(place, "parent_id", None)
        why = "it's listed under `never_message_in` in config.yaml, so take it out there"
        if isinstance(place, (discord.Thread, app_commands.AppCommandThread)):
            why = f"either <#{parent_id}> is muted too, or it's listed under `never_message_in` in config.yaml"
        await _answer(interaction, f"i still can't message in <#{place.id}>: {why}")

    @app_commands.command(name="list", description="See where NOVA stays quiet in this server")
    async def show(self, interaction: discord.Interaction) -> None:
        """List the channels in this server where she stays quiet.

        Args:
            interaction (discord.Interaction): The use of the command, to answer.
        """
        config, guild = self.config.get(), interaction.guild
        channels: list[Any] = []
        if guild is not None:
            channels = [c for c in guild.channels if c.type != discord.ChannelType.category and not config.may_message_in(c)]
            quiet = {c.id for c in channels}
            # Threads in a quiet channel go without saying.
            channels += [t for t in guild.threads if t.parent_id not in quiet and not config.may_message_in(t)]
        if not channels:
            await _answer(interaction, "nowhere, no channels in this server are muted")
            return
        lines = [f"- <#{channel.id}>" for channel in channels[:MAX_LISTED]]
        if len(channels) > MAX_LISTED:
            lines.append(f"and {len(channels) - MAX_LISTED} more")
        await _answer(interaction, "\n".join(["i stay quiet in:", *lines]))

    async def _save(self, interaction: discord.Interaction, place: Any, quiet: bool) -> bool:
        """Save a change, or tell the person it didn't work.

        Args:
            interaction (discord.Interaction): The use of the command, to answer.
            place (Any): The channel.
            quiet (bool): Whether she should stay quiet there.

        Returns:
            bool: Whether it was saved.
        """
        try:
            self.config.set_quiet(place.id, quiet)
        except OSError as error:
            log.error("Couldn't save the quiet channels: %r", error)
            await _answer(interaction, "i couldn't save that, so nothing changed. check the log")
            return False
        log.info("@%s %s NOVA in #%s.", interaction.user.name, "muted" if quiet else "unmuted", place.name)
        return True


def _place(interaction: discord.Interaction, channel: Optional[PickedChannel]) -> Any:
    """Return the channel someone means.

    Args:
        interaction (discord.Interaction): The use of the command.
        channel (Optional[PickedChannel]): The channel they picked, if any.

    Returns:
        Any: The channel, with everything NOVA knows about it if she can see it.
    """
    if channel is None:
        return interaction.channel
    return channel.resolve() or channel


async def _answer(interaction: discord.Interaction, text: str) -> None:
    """Answer a command so only the person who used it sees it.

    Args:
        interaction (discord.Interaction): The use of the command.
        text (str): The answer.
    """
    await interaction.response.send_message(text, ephemeral=True)
