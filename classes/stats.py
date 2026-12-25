"""The /nova_stats message: the numbers from NOVA's dashboard.

It's shown to whoever asks, so it leaves out everything private the dashboard
has: messages, what's in her memories, her notes on people, what her follow-ups
are about, and the names of servers and of people she DMs.
"""

from collections import Counter
from datetime import datetime

import discord

import webapp
from classes.dashboard_data import DM_SECTION, ago, parse_time, short, utc_to_local

# The Overview tiles to copy. New tiles aren't added by themselves, in case they show something private.
TILES = ("Sleep", "Mood", "Discord Status", "Right Now", "Model")


def build_stats() -> discord.Embed:
    """Write the /nova_stats message from the files the dashboard reads.

    Returns:
        discord.Embed: The message.
    """
    status, store, pages = webapp.STATUS.read(), webapp.STORE.read(), webapp.build_state()["pages"]
    embed = discord.Embed(title="NOVA's stats", color=discord.Color.blurple())
    for tile in pages["overview"]["tiles"]:
        if tile["title"] in TILES:
            _add(embed, tile["title"], discord.utils.escape_markdown(short(tile["value"], 200)), tile["sub"])
    _add(embed, "Sent Today", webapp.plural(sent_today(store, f"@{status.get('username') or 'NOVA-AI'}"), "message"))

    memories, follow_ups = pages["memories"], pages["followups"]
    kinds = Counter(memory["type"] for memory in memories["items"])
    by_kind = " · ".join(f"{name}: {kinds[kind]}" for kind, name in webapp.MEMORY_NAMES.items() if kinds[kind])
    _add(embed, "Memories", memories["subtitle"], by_kind)
    _add(embed, "People", f"Knows {pages['people']['subtitle']}")
    _add(embed, "Servers", *_server_lines(store))
    next_up = follow_ups["items"][0]["when"] if follow_ups["items"] else ""
    _add(embed, "Follow-ups", follow_ups["subtitle"], f"Next: {next_up[:1].lower()}{next_up[1:]}" if next_up else "")
    nights = "\n".join(_night_line(night) for night in pages["sleep"]["nights"])
    embed.add_field(name="Sleep This Week", value=nights or "Sleep is turned off", inline=False)

    updated = parse_time(status.get("updated"))
    embed.set_footer(text=f"Updated {ago(updated)} · Times are in NOVA's time zone" if updated else "Still starting up")
    return embed


def sent_today(store: dict, me: str) -> int:
    """Count every message NOVA sent today (the dashboard stops counting at 40).

    Args:
        store (dict): The server store.
        me (str): NOVA's username with @.

    Returns:
        int: How many were sent today.
    """
    today = datetime.now().date()
    times = (
        utc_to_local(message.get("time_sent", ""))
        for channels in store.values()
        for messages in channels.values()
        for message in messages
        if message.get("username") == me
    )
    return sum(1 for when in times if when is not None and when.date() == today)


def _add(embed: discord.Embed, title: str, value: str, sub: str = "") -> None:
    """Add one stat to the message.

    Args:
        embed (discord.Embed): The message.
        title (str): What it is.
        value (str): The stat itself.
        sub (str): A smaller line under it, if any.
    """
    embed.add_field(name=title, value=f"**{value}**" + (f"\n{sub}" if sub else ""))


def _server_lines(store: dict) -> tuple[str, str]:
    """Count the servers, channels and DMs NOVA is in, without naming them.

    Args:
        store (dict): The server store.

    Returns:
        tuple[str, str]: Like "2 servers" and "9 channels · 3 DMs".
    """
    servers = [channels for server, channels in store.items() if server != DM_SECTION]
    channels, dms = sum(map(len, servers)), len(store.get(DM_SECTION, {}))
    return webapp.plural(len(servers), "server"), f"{webapp.plural(channels, 'channel')} · {webapp.plural(dms, 'DM')}"


def _night_line(night: dict) -> str:
    """Describe one night.

    Args:
        night (dict): A night from the dashboard's Sleep page.

    Returns:
        str: Like "Tonight: 23:00 – 07:00 (8h)".
    """
    line = f"{night['label']}: {night['times']}" + (f" ({night['hours']})" if night["hours"] else "")
    notes = [text for text, shown in (("sleep time now", night["now"]), ("changed by NOVA", night["changed"])) if shown]
    return " · ".join([line, *notes])
