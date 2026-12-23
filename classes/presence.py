"""Who's in a channel and who's online, for NOVA's prompt and her check_channel tool.

Needs the "members" and "presences" privileged intents (set in bot.py and turned
on in the Discord Developer Portal). Without them Discord only tells the bot about
a few members and everyone looks offline.
"""

import difflib
from typing import Any, Iterable, Optional

import discord

# How each Discord status is shown to the model.
_STATUS_WORDS = {
    discord.Status.online: "online",
    discord.Status.idle: "idle",
    discord.Status.dnd: "do not disturb",
    discord.Status.offline: "offline",
    discord.Status.invisible: "offline",  # Invisible people look offline to bots too.
}


def status_of(member: discord.Member) -> str:
    """Return a member's status as a word ("online", "idle", "do not disturb" or "offline").

    Args:
        member (discord.Member): The member.

    Returns:
        str: The status word.
    """
    return _STATUS_WORDS.get(member.status, "offline")


def _activity_of(member: discord.Member) -> str:
    """Return what a member is doing, like "playing Minecraft", or "".

    Args:
        member (discord.Member): The member.

    Returns:
        str: A short description, or "" if they aren't showing one.
    """
    for activity in member.activities:
        if isinstance(activity, discord.CustomActivity):
            continue  # Custom statuses are shown separately.
        if isinstance(activity, discord.Spotify):
            return f"listening to {activity.title} by {activity.artist} on Spotify"
        name = getattr(activity, "name", None)
        if not name:
            continue
        verb = {
            discord.ActivityType.playing: "playing",
            discord.ActivityType.streaming: "streaming",
            discord.ActivityType.listening: "listening to",
            discord.ActivityType.watching: "watching",
            discord.ActivityType.competing: "competing in",
        }.get(activity.type, "doing")
        return f"{verb} {name}"
    return ""


def describe_member(member: discord.Member, voice: bool = False) -> str:
    """Describe one member: @username, display name, status, and what they're doing.

    Args:
        member (discord.Member): The member.
        voice (bool): Also say whether they're muted, deafened or streaming in voice.

    Returns:
        str: e.g. '@sam ("Sammy") - idle, playing Minecraft'.
    """
    name = f"@{member.name}"
    if member.display_name != member.name:
        name += f' ("{member.display_name}")'
    if member.bot:
        name += " (bot)"
    details = [status_of(member)]
    activity = _activity_of(member)
    if activity:
        details.append(activity)
    custom = next((a for a in member.activities if isinstance(a, discord.CustomActivity) and a.name), None)
    if custom is not None:
        details.append(f'status "{custom.name}"')
    if voice and member.voice is not None:
        state = member.voice
        if state.self_deaf or state.deaf:
            details.append("deafened")
        elif state.self_mute or state.mute:
            details.append("muted")
        if state.self_stream:
            details.append("streaming their screen")
    return f"{name} - {', '.join(details)}"


def members_of(channel: Any) -> list[discord.Member]:
    """Return the people in a channel, NOVA herself left out.

    For a text channel that's everyone who can see it; for a voice or stage
    channel it's whoever is connected right now.

    Args:
        channel (Any): A server channel.

    Returns:
        list[discord.Member]: The members, online ones first, then by name.
    """
    guild = getattr(channel, "guild", None)
    if guild is None:
        return []
    members = [m for m in getattr(channel, "members", []) if m.id != guild.me.id]
    return sorted(members, key=lambda m: (status_of(m) == "offline", m.name.lower()))


def prompt_lines(channel: Any, limit: int) -> list[str]:
    """Describe who's in this channel and who's in voice, for the top of the prompt.

    Args:
        channel (Any): The server channel NOVA is talking in.
        limit (int): Most online people to name; the rest are only counted.

    Returns:
        list[str]: The lines, or [] in a DM.
    """
    guild = getattr(channel, "guild", None)
    if guild is None:
        return []
    members = [m for m in members_of(channel) if not m.bot]
    online = [m for m in members if status_of(m) != "offline"]
    offline_count = len(members) - len(online)

    lines = [f"Who can see #{channel} ({len(online)} online, {offline_count} offline):"]
    lines += [f"- {describe_member(m)}" for m in online[:limit]]
    if len(online) > limit:
        lines.append(f"- ...and {len(online) - limit} more online")
    if not online:
        lines.append("- (nobody else is online)")

    in_voice = [vc for vc in guild.voice_channels + guild.stage_channels if vc.members]
    if in_voice:
        lines.append("In voice right now:")
        for vc in in_voice:
            names = ", ".join(f"@{m.name}" for m in vc.members)
            lines.append(f"- 🔊 {vc.name}: {names}")
    return lines


def find_channel(guild: discord.Guild, name: str) -> Optional[Any]:
    """Find a text, voice or stage channel in a server by name ("#" optional, case ignored).

    Args:
        guild (discord.Guild): The server.
        name (str): The channel's name.

    Returns:
        Optional[Any]: The channel, or None if there's none by that name.
    """
    wanted = name.strip().lstrip("#").lstrip("🔊").strip().lower()
    channels = [*guild.text_channels, *guild.voice_channels, *guild.stage_channels]
    return next((c for c in channels if c.name.lower() == wanted), None)


def shared_channels(channels: Iterable[Any], people: list[Any]) -> list[Any]:
    """Keep only the channels that every one of these people may read.

    Args:
        channels (Iterable[Any]): Server channels.
        people (list[Any]): The members, for example everyone in a voice chat and NOVA.

    Returns:
        list[Any]: The channels they can all see, including older messages ([] if there are no people).
    """
    if not people:
        return []

    def readable(channel: Any, member: Any) -> bool:
        """Check one person's permissions in one channel.

        Args:
            channel (Any): The channel.
            member (Any): The person.

        Returns:
            bool: True if they can read it.
        """
        allowed = channel.permissions_for(member)
        return allowed.view_channel and allowed.read_message_history

    return [channel for channel in channels if all(readable(channel, member) for member in people)]


def match_channels(channels: list[Any], name: str) -> list[Any]:
    """Find channels by a name someone said out loud, so without the emojis, dashes and so on.

    Args:
        channels (list[Any]): The channels to look in.
        name (str): What they called it, like "general" for "🎮-general".

    Returns:
        list[Any]: The best matches: exact ones, or else similar ones.
    """

    def plain(text: str) -> str:
        """Keep only letters and digits.

        Args:
            text (str): A channel name.

        Returns:
            str: The name in lowercase, without anything else.
        """
        return "".join(char for char in text.lower() if char.isalnum())

    wanted = plain(name)
    if not wanted:
        return []
    names = [(plain(channel.name), channel) for channel in channels]
    exact = [channel for known, channel in names if known == wanted]
    partly = [channel for known, channel in names if known and (wanted in known or known in wanted)]
    if exact or partly:
        return exact or partly
    close = difflib.get_close_matches(wanted, [known for known, _ in names], n=3, cutoff=0.7)
    return [channel for known, channel in names if known in close]


def describe_channel(channel: Any, limit: int = 50) -> str:
    """List everyone in a channel with their status, for the check_channel tool.

    Args:
        channel (Any): A text, voice or stage channel.
        limit (int): Most people to list; the rest are only counted.

    Returns:
        str: One line per person, online people first.
    """
    is_voice = isinstance(channel, (discord.VoiceChannel, discord.StageChannel))
    members = members_of(channel)
    if not members:
        return f"Nobody is in 🔊 {channel.name} right now." if is_voice else f"Nobody else can see #{channel.name}."
    online = sum(1 for m in members if status_of(m) != "offline")
    if is_voice:
        header = f"In 🔊 {channel.name} right now ({len(members)} connected):"
    else:
        header = f"Who can see #{channel.name} ({online} online, {len(members) - online} offline):"
    lines = [header, *(f"- {describe_member(m, voice=is_voice)}" for m in members[:limit])]
    if len(members) > limit:
        lines.append(f"- ...and {len(members) - limit} more")
    return "\n".join(lines)
