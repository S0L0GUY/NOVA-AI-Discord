"""The /help_nova message: everything people can do with NOVA."""

from __future__ import annotations

import discord

from classes.config import Config
from constants import COMMAND_PREFIX


def build_help(config: Config, voice: bool, gifs: bool, chess: bool = False) -> discord.Embed:
    """Write the /help_nova message, leaving out anything that's turned off.

    Args:
        config (Config): The current settings.
        voice (bool): Whether she can join voice chats.
        gifs (bool): Whether she can send GIFs.
        chess (bool): Whether she can play chess.

    Returns:
        discord.Embed: The message.
    """
    sections = {
        "💬 Chat": _chat_lines(config, gifs),
        "🎙️ Voice chats": _voice_lines(config) if voice else [],
        "🧠 Memory": _memory_lines(config),
        "✨ If you ask, I can": _ask_lines(config),
        "⌨️ Commands": _command_lines(voice, chess),
    }
    embed = discord.Embed(
        title="What you can do with me",
        description="There's nothing special to type. Just talk to me like anyone else here.",
        color=discord.Color.blurple(),
    )
    for name, lines in sections.items():
        if lines:
            embed.add_field(name=name, value="\n".join(f"- {line}" for line in lines), inline=False)
    return embed


def _chat_lines(config: Config, gifs: bool) -> list[str]:
    """List the ways to chat with her.

    Args:
        config (Config): The current settings.
        gifs (bool): Whether she can send GIFs.

    Returns:
        list[str]: One line per thing.
    """
    lines = [
        "Say my name, @mention me or reply to me, and I'll answer. I sometimes join in by myself too.",
        "You can DM me too.",
    ]
    if config.max_images > 0:
        lines.append("Post a picture (PNG or JPEG) and ask me about it.")
    lines.append("Ask me for a reaction or a GIF." if gifs else "Ask me to react to a message.")
    if config.idle_enabled:
        lines.append("When a channel goes quiet, I might bring up something new.")
    if config.sleep_enabled:
        lines.append("I sleep at night. @mention me, reply to me or DM me to wake me up.")
    return lines


def _voice_lines(config: Config) -> list[str]:
    """List what people can do with her in voice chats.

    Args:
        config (Config): The current settings.

    Returns:
        list[str]: One line per thing.
    """
    lines = [f"Get in a voice channel, then type `{COMMAND_PREFIX}join` or ask me to get in voice."]
    if config.voice_drop_in_minutes > 0:
        lines.append("I also drop in by myself sometimes.")
    lines += [
        "Talk to me out loud. You can talk over me to interrupt.",
        "Ask me what people are saying in a text channel, and I'll read it and tell you.",
        f"To make me go, tell me to leave or type `{COMMAND_PREFIX}leave`.",
        "While I'm in a call, what's said there is sent to Google so I can answer.",
    ]
    return lines


def _memory_lines(config: Config) -> list[str]:
    """List what people can do with her memory.

    Args:
        config (Config): The current settings.

    Returns:
        list[str]: One line per thing.
    """
    lines = ["Tell me to remember something, or ask what I remember. I also save things by myself."]
    if config.dm_memories_private:
        lines.append("What I save from our DMs only comes up in our DMs.")
    if config.follow_ups_enabled:
        lines.append("Tell me about a test or a trip coming up, and I'll try to ask how it went.")
    return lines


def _ask_lines(config: Config) -> list[str]:
    """List other things she does when people ask.

    Args:
        config (Config): The current settings.

    Returns:
        list[str]: One line per thing.
    """
    lines = ["tell you what time or day it is for me."]
    if config.channel_members_enabled:
        lines.append("tell you who's online, or who's in a channel of this server.")
    if config.status_enabled and config.status_can_set_own:
        lines.append("change my Discord status.")
    if config.sleep_enabled and config.sleep_can_change_schedule:
        lines.append("tell you my sleep schedule or change it, like staying up late tonight.")
    return lines


def _command_lines(voice: bool, chess: bool) -> list[str]:
    """List her commands.

    Args:
        voice (bool): Whether she can join voice chats.
        chess (bool): Whether she can play chess.

    Returns:
        list[str]: One line per command.
    """
    lines = ["`/help_nova` shows this. Only you can see it."]
    lines.append("`/nova_stats` shows how I'm doing right now, in numbers. Only you can see it.")
    lines.append("`/nova_channels` picks channels I don't message in. Only for people who can manage the server.")
    if chess:
        lines.append("`/chess_with_nova` gets you a link to play chess against me on Lichess. We can keep talking here.")
    if voice:
        lines += [
            f"`{COMMAND_PREFIX}join` brings me into your voice channel.",
            f"`{COMMAND_PREFIX}leave` makes me leave it.",
        ]
    lines.append(f"`{COMMAND_PREFIX}read_messages 10` copies the channel's last 10 messages to my log.")
    return lines
