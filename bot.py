"""NOVA-AI Discord bot entry point."""

import asyncio
import os
import re

import discord
from discord.ext import commands, tasks
from dotenv import load_dotenv

from classes.ai_agent import NovaAgent
from classes.config import ConfigFile
from classes.memory import MemoryManager
from classes.message_history import LocalServerManager
from constants import (
    COMMAND_PREFIX,
    CONFIG_PATH,
    IMAGE_FOLDER,
    MEMORY_DB_PATH,
    PROJECT_DIR,
    SERVER_STORE_PATH,
)

load_dotenv(PROJECT_DIR / ".env")

config = ConfigFile(CONFIG_PATH)
local_server_manager = LocalServerManager(SERVER_STORE_PATH)
memory = MemoryManager(MEMORY_DB_PATH)

# Set once on_ready has rebuilt the server store, so new messages
# aren't written to it while it's being rebuilt.
store_ready = asyncio.Event()

intents = discord.Intents.default()
intents.message_content = True  # Must also be enabled in the Developer Portal.

bot = commands.Bot(
    command_prefix=COMMAND_PREFIX,
    intents=intents,
    # NOVA can ping people, but never @everyone, @here or roles.
    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
)


@bot.command()
async def read_messages(ctx: commands.Context, limit: int = 10) -> None:
    """Print the last `limit` messages in this channel to the console."""
    async for message in ctx.channel.history(limit=limit):
        print(f"[{message.created_at}] {message.author}: {message.content}")

    await ctx.send(f"Printed the last {limit} messages to the console.")


async def save_images(message: discord.Message) -> list[dict]:
    """Download a message's image attachments and return info about each one."""
    images = []
    for attachment in message.attachments:
        if not (attachment.content_type or "").startswith("image/"):
            continue  # Skip videos, PDFs, and other non-image files.

        path = IMAGE_FOLDER / f"{attachment.id}_{attachment.filename}"
        if not path.exists():  # Already downloaded on a previous startup.
            try:
                await attachment.save(path)
            except discord.HTTPException:
                print(f"    (could not download {attachment.filename}, skipped)")
                continue

        images.append(
            {
                "filename": attachment.filename,
                "path": path.relative_to(PROJECT_DIR).as_posix(),
                "url": attachment.url,  # Discord links expire, so use "path".
            }
        )
    return images


async def message_to_dict(message: discord.Message) -> dict:
    """Convert a Discord message into the server store's message format."""
    return {
        "id": message.id,
        "username": f"@{message.author.name}",
        "time_sent": message.created_at.replace(tzinfo=None).isoformat(timespec="seconds"),
        "content": message.content,
        "images": await save_images(message),
    }


# DMs are kept in the server store under this name, one "channel" per person.
DM_SECTION = "Direct Messages"


def store_location(channel) -> tuple[str, str]:
    """Where a channel's messages live in the server store: (server, channel)."""
    if isinstance(channel, discord.DMChannel):
        person = channel.recipient
        return DM_SECTION, f"@{person.name}" if person else f"dm-{channel.id}"
    return channel.guild.name, channel.name


def store_message(message: discord.Message, data: dict) -> None:
    """Append a message to the server store, adding its server/channel if new."""
    server, channel = store_location(message.channel)
    store = local_server_manager.get_server_copy()

    if server not in store:
        local_server_manager.add_server({server: {channel: [data]}})
        return
    if channel not in store[server]:
        local_server_manager.add_server_channel(server, channel)
    local_server_manager.add_channel_message(server, channel, data)


def get_channel_history(channel) -> list[dict]:
    """Return the stored messages for a channel or DM, oldest first."""
    server, name = store_location(channel)
    return local_server_manager.get_server_copy().get(server, {}).get(name, [])


async def set_status(asleep: bool, status: str | None = None) -> None:
    """Show NOVA as idle and sleeping at night, otherwise online with her current status."""
    if asleep:
        await bot.change_presence(status=discord.Status.idle, activity=discord.CustomActivity(name="💤 sleeping"))
    else:
        activity = discord.CustomActivity(name=status) if status else None
        await bot.change_presence(status=discord.Status.online, activity=activity)


def get_conversations() -> list[dict]:
    """Every stored channel and DM, for NOVA's nightly dreams."""
    store = local_server_manager.get_server_copy()
    conversations = []
    for guild in bot.guilds:
        for channel in guild.text_channels:
            messages = store.get(guild.name, {}).get(channel.name, [])
            conversations.append(
                {
                    "key": f"{guild.id}/{channel.id}",
                    "label": f"#{channel.name} ({guild.name})",
                    "dm_with": None,
                    "channel_id": channel.id,
                    "my_name": guild.me.name,
                    "messages": messages,
                }
            )
    for name, messages in store.get(DM_SECTION, {}).items():
        person = name.lstrip("@")
        dm = next(
            (
                c
                for c in bot.private_channels
                if isinstance(c, discord.DMChannel) and c.recipient and c.recipient.name == person
            ),
            None,
        )
        conversations.append(
            {
                "key": f"dm/{person}",
                "label": f"DM with @{person}",
                "dm_with": person,
                "channel_id": dm.id if dm else None,
                "my_name": bot.user.name if bot.user else "",
                "messages": messages,
            }
        )
    return conversations


async def resolve_channel(channel_id: int | None, user_id: int | None):
    """Find the channel to post a follow-up in, or open a DM with the user."""
    if channel_id:
        return bot.get_channel(channel_id)
    if user_id:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        return user.dm_channel or await user.create_dm()
    return None


agent = NovaAgent(
    memory,
    get_history=get_channel_history,
    config=config,
    set_presence=set_status,
    get_conversations=get_conversations,
    resolve_channel=resolve_channel,
)


def is_ping(message: discord.Message) -> bool:
    """Whether a message @mentions NOVA (or her role) or replies to one of her messages.

    Every DM counts as a ping.
    """
    if message.guild is None:
        return True
    me = message.guild.me
    if me in message.mentions or any(role in me.roles for role in message.role_mentions):
        return True
    replied_to = message.reference.resolved if message.reference else None
    return isinstance(replied_to, discord.Message) and replied_to.author.id == me.id


def is_addressed(message: discord.Message) -> bool:
    """Whether a message is aimed at NOVA: a ping, a reply to her, or her name."""
    if is_ping(message):
        return True
    if message.guild is None:
        return False
    me = message.guild.me
    names = {"nova", me.name.lower(), me.display_name.lower()}
    text = message.content.lower()
    return any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) for name in names if name)


@bot.event
async def on_ready() -> None:
    """Load the recent chat history and start NOVA once the bot has logged in."""
    print(f"Logged in as {bot.user} (ID: {bot.user.id if bot.user else '?'})")
    print(f"Connected to {len(bot.guilds)} server(s):")

    # Archive memories that have passed their time limit.
    expired = memory.purge_expired()
    if expired:
        print(f"Archived {len(expired)} expired memories.")

    store_ready.clear()
    # Server channels are re-read from Discord below, but DM history can't be,
    # so keep it from the old store.
    old_dms = local_server_manager.get_server_copy().get(DM_SECTION)
    local_server_manager.delete_database()
    IMAGE_FOLDER.mkdir(parents=True, exist_ok=True)
    messages_per_channel = config.get().messages_per_channel

    db: dict[str, dict] = {}

    for guild in bot.guilds:
        print(f"- {guild.name} (ID: {guild.id})")
        # Add the server name to the dict
        db[guild.name] = {}

        for channel in guild.text_channels:
            print(f"  - #{channel.name} (ID: {channel.id})")
            # Add the channel name to the dict
            db[guild.name][channel.name] = []

            # Add messages to the dict (oldest first, like server_store.json)
            try:
                async for message in channel.history(limit=messages_per_channel):
                    if not message.author.bot:
                        agent.remember_user(message.author)
                    db[guild.name][channel.name].insert(0, await message_to_dict(message))
            except discord.Forbidden:
                print(f"    (no permission to read #{channel.name}, skipped)")

    if old_dms:
        db[DM_SECTION] = old_dms

    # Save everything to the server store in one write
    local_server_manager.upload_server(db)
    store_ready.set()
    print("Server store updated.")

    if not every_minute.is_running():
        every_minute.start()


@tasks.loop(minutes=1)
async def every_minute() -> None:
    """Let NOVA handle her sleep schedule and quiet channels."""
    if not store_ready.is_set():
        return
    channels = [channel for guild in bot.guilds for channel in guild.text_channels]
    try:
        await agent.tick(channels)
    except Exception as error:  # Never let this stop the loop.
        print(f"Error in NOVA's background check: {error!r}")


@bot.event
async def on_message(message: discord.Message) -> None:
    """Store each new message and let NOVA decide whether to respond."""
    # Save every message (servers and DMs), including NOVA's own replies.
    await store_ready.wait()
    store_message(message, await message_to_dict(message))

    # Never let the AI respond to bots (including itself) to avoid reply loops.
    if message.author.bot:
        return

    # "!" commands are handled by the command system, not the AI.
    if message.content.startswith(COMMAND_PREFIX):
        await bot.process_commands(message)
        return

    # NOVA reads the channel after a short pause and decides whether to respond.
    # This returns straight away; errors are retried inside the agent.
    agent.notify(message, pinged=is_ping(message), addressed=is_addressed(message))


async def main() -> None:
    """Start the bot with the token from .env."""
    token = os.getenv("DISCORD_TOKEN")
    assert token is not None, "DISCORD_TOKEN is not set in .env"

    # Connect to LM Studio first, then run the bot; both shut down cleanly.
    async with agent, bot:
        await bot.start(token)


if __name__ == "__main__":
    asyncio.run(main())
