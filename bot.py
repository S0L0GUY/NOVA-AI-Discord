"""NOVA-AI Discord bot entry point."""

import asyncio
import logging
import os
import re
import socket
import subprocess
import sys
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

from classes.agent_helpers import ChatChannel
from classes.ai_agent import NovaAgent, gifs_available
from classes.channel_commands import ChannelCommands
from classes.config import ConfigFile
from classes.direct_messages import UNKNOWN_DM, DirectMessages
from classes.help import build_help
from classes.log_setup import log_task_errors, set_log_level, setup_logging
from classes.memory import MemoryManager
from classes.message_history import LocalServerManager
from classes.mood import Status
from classes.stats import build_stats
from constants import (
    COMMAND_PREFIX,
    CONFIG_PATH,
    IMAGE_FOLDER,
    IN_DOCKER,
    MEMORY_DB_PATH,
    PROJECT_DIR,
    QUIET_CHANNELS_PATH,
    SERVER_STORE_PATH,
)

try:
    from classes.voice import VoiceChats, VoiceError
except ImportError as import_error:  # NOVA still works in text without the voice packages.
    VOICE_MISSING: ImportError | None = import_error
else:
    VOICE_MISSING = None

try:
    from classes.chess_games import JOIN_MINUTES, ChessError, ChessGames
except ImportError as import_error:  # She just can't play chess without the chess package.
    CHESS_MISSING: ImportError | None = import_error
else:
    CHESS_MISSING = None

load_dotenv(PROJECT_DIR / ".env")

# Logging first, so problems while loading anything else are logged too.
setup_logging()
log = logging.getLogger("nova")

config = ConfigFile(CONFIG_PATH, QUIET_CHANNELS_PATH)
set_log_level(config.get().log_level)
local_server_manager = LocalServerManager(SERVER_STORE_PATH)
memory = MemoryManager(MEMORY_DB_PATH)

# Set once on_ready has rebuilt the server store, so new messages
# aren't written to it while it's being rebuilt.
store_ready = asyncio.Event()

intents = discord.Intents.default()
intents.message_content = True  # Must also be enabled in the Developer Portal.
# So NOVA knows who's in each channel and who's online. Both are privileged
# intents: turn on "Server Members Intent" and "Presence Intent" in the
# Developer Portal too, or the bot won't be able to log in.
intents.members = True
intents.presences = True

bot = commands.Bot(
    command_prefix=COMMAND_PREFIX,
    intents=intents,
    # NOVA can ping people, but never @everyone, @here or roles.
    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
)
bot.tree.add_command(ChannelCommands(config))
direct_messages = DirectMessages(bot)


@bot.event
async def setup_hook() -> None:
    """Tell Discord which "/" commands NOVA has, when she logs in.

    This replaces the whole list, so commands she no longer has disappear too.
    """
    try:
        synced = await bot.tree.sync()
        log.info("Updated her / commands: %s", ", ".join(command.name for command in synced))
    except discord.HTTPException as error:  # She still works without them.
        log.warning("Couldn't update her / commands: %r", error)


@bot.tree.command(name="help_nova", description="See everything you can do with NOVA")
async def help_command(interaction: discord.Interaction) -> None:
    """Show what people can do with NOVA, only to the person who asked (the "/help_nova" command).

    Args:
        interaction (discord.Interaction): The use of the command, to answer.
    """
    settings = config.get()
    embed = build_help(
        settings,
        voice=voice_chats is not None and settings.voice_enabled,
        gifs=gifs_available(settings),
        chess=chess_games is not None and settings.chess_enabled and bool(os.getenv("LICHESS_TOKEN")),
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="nova_stats", description="See how NOVA is doing right now")
async def stats_command(interaction: discord.Interaction) -> None:
    """Show NOVA's current stats, only to the person who asked (the "/nova_stats" command).

    Args:
        interaction (discord.Interaction): The use of the command, to answer.
    """
    await interaction.response.defer(ephemeral=True, thinking=True)
    # In a thread, so reading her files never holds up a voice chat.
    await interaction.followup.send(embed=await asyncio.to_thread(build_stats), ephemeral=True)


@bot.tree.command(name="chess_with_nova", description="Play chess against NOVA on Lichess")
@app_commands.describe(
    level="How well NOVA plays (normal if you don't choose)",
    minutes="Minutes on each player's clock (10 if you don't choose)",
    color="Which color you play (random if you don't choose)",
)
async def chess_command(
    interaction: discord.Interaction,
    level: Literal["easy", "normal", "hard"] = "normal",
    minutes: Literal[5, 10, 15, 30] = 10,
    color: Literal["random", "white", "black"] = "random",
) -> None:
    """Give someone a link to play chess against NOVA (the "/chess_with_nova" command).

    Only they see the link, because the first person to join with it gets to play.

    Args:
        interaction (discord.Interaction): The use of the command, to answer.
        level (Literal): How well she plays.
        minutes (Literal): Minutes on each player's clock.
        color (Literal): The color they want.
    """
    if chess_games is None:
        await interaction.response.send_message(
            "chess isn't installed, run `pip install -U -r requirements.txt` and restart me", ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=True, thinking=True)  # Lichess can take a few seconds.
    user, channel_id = interaction.user, interaction.channel_id if interaction.guild_id else None
    try:
        game = await chess_games.invite(user.id, user.name, channel_id, level=level, minutes=minutes, color=color)
    except ChessError as error:
        await interaction.followup.send(str(error), ephemeral=True)
        return
    if game.task is None:
        text = (
            f"ok lets play. Open this and join within {JOIN_MINUTES} minutes, you don't need an account. "
            "Don't share the link before you've joined, or someone else can take your spot."
        )
    else:
        text = "we're already playing, here's our game"
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="Open the board", url=game.url))
    await interaction.followup.send(text, view=view, ephemeral=True)


async def answer_command(ctx: commands.Context, text: str) -> None:
    """Answer a "!" command, or only log the answer in channels NOVA never posts in.

    Args:
        ctx (commands.Context): Where the command was used.
        text (str): The answer.
    """
    if config.get().may_message_in(ctx.channel):
        await ctx.send(text)
    else:
        log.info("Not posted in #%s (never_message_in in config.yaml): %s", ctx.channel, text)


@bot.command()  # type: ignore[arg-type]  # discord.py overload confuses mypy without strict optional
async def read_messages(ctx: commands.Context, limit: int = 10) -> None:
    """Print the last messages in this channel to the console (the "!read_messages" command).

    Args:
        ctx (commands.Context): Where the command was used.
        limit (int): How many messages to print.
    """
    async for message in ctx.channel.history(limit=limit):
        log.info("[%s] %s: %s", message.created_at, message.author, message.content)

    await answer_command(ctx, f"Printed the last {limit} messages to the console.")


@bot.command()  # type: ignore[arg-type]
@commands.guild_only()
async def join(ctx: commands.Context) -> None:
    """Have NOVA join your voice channel (the "!join" command).

    Args:
        ctx (commands.Context): Where the command was used.
    """
    if voice_chats is None:
        await answer_command(ctx, "voice isn't installed, run `pip install -U -r requirements.txt` and restart me")
        return
    try:
        await voice_chats.join(ctx.author, ctx.channel)
    except VoiceError as error:
        await answer_command(ctx, str(error))


@bot.command()  # type: ignore[arg-type]
@commands.guild_only()
async def leave(ctx: commands.Context) -> None:
    """Have NOVA leave the voice channel she's in (the "!leave" command).

    Args:
        ctx (commands.Context): Where the command was used.
    """
    if voice_chats is None or not await voice_chats.leave(ctx.guild):
        await answer_command(ctx, "im not in a voice channel")


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
    """Let NOVA notice people joining and leaving the voice chat she's in.

    Args:
        member (discord.Member): Who moved, or changed something like their mute.
        before (discord.VoiceState): Where they were.
        after (discord.VoiceState): Where they are now.
    """
    if voice_chats is not None:
        voice_chats.on_voice_state(member, before, after)


async def save_images(message: discord.Message) -> list[dict]:
    """Download a message's image attachments.

    Videos and other files are skipped, and images downloaded on an earlier
    startup aren't downloaded again.

    Args:
        message (discord.Message): The message.

    Returns:
        list[dict]: Each image's "filename", "path" (relative to the project) and "url".
    """
    images = []
    for attachment in message.attachments:
        if not (attachment.content_type or "").startswith("image/"):
            continue  # Skip videos, PDFs, and other non-image files.

        path = IMAGE_FOLDER / f"{attachment.id}_{attachment.filename}"
        if not path.exists():  # Already downloaded on a previous startup.
            try:
                await attachment.save(path)
            except discord.HTTPException:
                log.warning("Couldn't download %s, skipped it.", attachment.filename)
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
    """Convert a Discord message into the server store's message format.

    Args:
        message (discord.Message): The message.

    Returns:
        dict: The message's "id", "username", "time_sent" (UTC), "content" and "images".
    """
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
    """Return where a channel's messages live in the server store.

    Args:
        channel (Any): A server text channel or a DM channel.

    Returns:
        tuple[str, str]: (server name, channel name); DMs go under "Direct Messages",
        one "channel" per person.
    """
    if isinstance(channel, discord.DMChannel):
        person = channel.recipient
        return DM_SECTION, f"@{person.name}" if person else f"{UNKNOWN_DM}{channel.id}"
    return channel.guild.name, channel.name


def store_message(message: discord.Message, data: dict) -> None:
    """Append a message to the server store, adding its server/channel if new.

    Args:
        message (discord.Message): The message.
        data (dict): The message in the server store's format (see message_to_dict).
    """
    server, channel = store_location(message.channel)
    store = local_server_manager.get_server_copy()

    if server not in store:
        local_server_manager.add_server({server: {channel: [data]}})
        return
    if channel not in store[server]:
        local_server_manager.add_server_channel(server, channel)
    local_server_manager.add_channel_message(server, channel, data)


def get_channel_history(channel) -> list[dict]:
    """Return the stored messages for a channel or DM.

    Args:
        channel (Any): A server text channel or a DM channel.

    Returns:
        list[dict]: The messages, oldest first ([] if there are none).
    """
    server, name = store_location(channel)
    return local_server_manager.get_server_copy().get(server, {}).get(name, [])


async def set_status(asleep: bool, status: Status | None = None) -> None:
    """Show NOVA as idle and sleeping at night, otherwise online with her current status.

    Args:
        asleep (bool): Whether she's asleep.
        status (Status | None): Her current status, or None for no status.
    """
    if asleep:
        await bot.change_presence(status=discord.Status.idle, activity=discord.CustomActivity(name="💤 sleeping"))
        return
    if status is None:
        await bot.change_presence(status=discord.Status.online, activity=None)
        return
    activity: discord.BaseActivity
    if status.kind == "custom":
        activity = discord.CustomActivity(name=status.text)
    else:  # Discord writes the "Playing" or "Listening to" part itself.
        activity = discord.Activity(type=discord.ActivityType[status.kind], name=status.text)
    await bot.change_presence(status=discord.Status[status.dot], activity=activity)


def get_conversations() -> list[dict]:
    """Return every stored channel and DM, for NOVA's nightly dreams.

    Returns:
        list[dict]: One dict per conversation, with "key", "label", "dm_with",
        "channel_id", "my_name" and "messages".
    """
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


async def resolve_channel(channel_id: int | None, user_id: int | None) -> ChatChannel | None:
    """Find the channel to post a follow-up in, or open a DM with the user.

    Args:
        channel_id (int | None): The channel the follow-up was planned in.
        user_id (int | None): The person to DM, if there's no channel.

    Returns:
        ChatChannel | None: A text channel or DM, or None if it can't be found
        or isn't a channel NOVA talks in.
    """
    if channel_id:
        channel = bot.get_channel(channel_id)
        # NOVA only talks in text channels and DMs (not voice channels, threads, etc.).
        return channel if isinstance(channel, (discord.TextChannel, discord.DMChannel)) else None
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
if VOICE_MISSING is None:
    voice_chats: VoiceChats | None = VoiceChats(agent)
    agent.voice_chats = voice_chats
else:
    voice_chats = None
    log.warning("NOVA can't join voice chats (%s). Run: pip install -U -r requirements.txt", VOICE_MISSING)


if CHESS_MISSING is None:
    chess_games: ChessGames | None = ChessGames(agent)
    agent.chess_games = chess_games
else:
    chess_games = None
    log.warning("NOVA can't play chess (%s). Run: pip install -U -r requirements.txt", CHESS_MISSING)


def is_ping(message: discord.Message) -> bool:
    """Check whether a message @mentions NOVA (or her role) or replies to one of her messages.

    Every DM counts as a ping.

    Args:
        message (discord.Message): The message.

    Returns:
        bool: True if it pings her.
    """
    if message.guild is None:
        return True
    me = message.guild.me
    if me in message.mentions or any(role in me.roles for role in message.role_mentions):
        return True
    replied_to = message.reference.resolved if message.reference else None
    return isinstance(replied_to, discord.Message) and replied_to.author.id == me.id


def is_addressed(message: discord.Message) -> bool:
    """Check whether a message is aimed at NOVA: a ping, a reply to her, or her name.

    Args:
        message (discord.Message): The message.

    Returns:
        bool: True if it's aimed at her.
    """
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
    log.info("Logged in as %s (ID: %s)", bot.user, bot.user.id if bot.user else "?")
    log.info("Connected to %d server(s):", len(bot.guilds))

    # Archive memories that have passed their time limit.
    expired = memory.purge_expired()
    if expired:
        log.info("Archived %d expired memories.", len(expired))

    store_ready.clear()
    # Server channels are re-read from Discord below, but DM history can't be,
    # so keep it from the old store.
    old_dms = local_server_manager.get_server_copy().get(DM_SECTION)
    if old_dms:
        old_dms = await direct_messages.name_saved(old_dms)
    local_server_manager.delete_database()
    IMAGE_FOLDER.mkdir(parents=True, exist_ok=True)
    messages_per_channel = config.get().messages_per_channel

    db: dict[str, dict] = {}

    for guild in bot.guilds:
        log.info("- %s (ID: %s)", guild.name, guild.id)
        # Add the server name to the dict
        db[guild.name] = {}

        for channel in guild.text_channels:
            log.debug("  - #%s (ID: %s)", channel.name, channel.id)
            # Add the channel name to the dict
            db[guild.name][channel.name] = []

            # Add messages to the dict (oldest first, like server_store.json)
            try:
                async for message in channel.history(limit=messages_per_channel):
                    if not message.author.bot:
                        agent.remember_user(message.author)
                    db[guild.name][channel.name].insert(0, await message_to_dict(message))
            except discord.Forbidden:
                log.info("    (no permission to read #%s, skipped)", channel.name)

    if old_dms:
        db[DM_SECTION] = old_dms

    # Save everything to the server store in one write
    local_server_manager.upload_server(db)
    store_ready.set()
    log.info("Server store updated.")

    start_background_checks()


def start_background_checks() -> None:
    """Start the checks that repeat while NOVA runs, unless they're already going."""
    if not every_minute.is_running():
        every_minute.start()
    if voice_chats is not None and not drop_into_voice.is_running():
        drop_into_voice.start()


@tasks.loop(minutes=1)
async def every_minute() -> None:
    """Let NOVA handle her sleep schedule and quiet channels."""
    if not store_ready.is_set():
        return
    channels = [channel for guild in bot.guilds for channel in guild.text_channels]
    try:
        set_log_level(config.get().log_level)  # Pick up log_level changes in config.yaml.
        await agent.tick(channels)
    except Exception as error:  # Never let this stop the loop.
        log.exception("Error in NOVA's background check: %r", error)


@tasks.loop(seconds=15)
async def drop_into_voice() -> None:
    """Let NOVA join voice chats by herself (she keeps track of when it's time again)."""
    if voice_chats is None:
        return
    try:
        await voice_chats.drop_in(bot.guilds)
    except Exception as error:  # Never let this stop the loop.
        log.exception("Error while NOVA looked for a voice chat: %r", error)


@bot.event
async def on_error(event: str, *args, **kwargs) -> None:
    """Log any error in a Discord event handler (like on_message), with its traceback.

    Args:
        event (str): The event's name, e.g. "on_message".
        *args (Any): The event's arguments (ignored).
        **kwargs (Any): The event's keyword arguments (ignored).
    """
    log.exception("Error in Discord event %s", event)


@bot.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
    """Log errors from "!" commands instead of letting them disappear.

    Args:
        ctx (commands.Context): Where the command was used.
        error (commands.CommandError): What went wrong.
    """
    if isinstance(error, commands.CommandNotFound):
        log.debug("Unknown command: %s", ctx.message.content)
        return
    log.error("Command %r failed: %r", ctx.message.content, error, exc_info=error)


@bot.event
async def on_message(message: discord.Message) -> None:
    """Store each new message and let NOVA decide whether to respond.

    Messages from bots (including NOVA herself) are stored but never answered,
    and "!" commands go to the command system instead of the AI.

    Args:
        message (discord.Message): The new message.
    """
    if direct_messages.is_command_reply(message):
        return
    # Save every message (servers and DMs), including NOVA's own replies.
    await store_ready.wait()
    await direct_messages.add_person(message)
    store_message(message, await message_to_dict(message))
    log.debug("Message from @%s in #%s: %.200s", message.author.name, message.channel, message.content)

    # Never let the AI respond to bots, and above all never to herself.
    if message.author.bot or (bot.user is not None and message.author.id == bot.user.id):
        return

    # "!" commands are handled by the command system, not the AI.
    if message.content.startswith(COMMAND_PREFIX):
        await bot.process_commands(message)
        return

    # NOVA reads the channel after a short pause and decides whether to respond.
    # This returns straight away; errors are retried inside the agent.
    agent.notify(message, pinged=is_ping(message), addressed=is_addressed(message))


# Only one copy of NOVA may run on this computer. Two copies both answer every
# message, so it looks like she's replying to herself.
SINGLE_INSTANCE_PORT = 47863


def claim_single_instance() -> socket.socket:
    """Hold a local port for as long as the bot runs, so only one copy can run.

    Returns:
        socket.socket: The socket holding the port; keep it open while the bot runs.

    Raises:
        SystemExit: If another copy of the bot is already running on this computer.
    """
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", SINGLE_INSTANCE_PORT))
    except OSError:
        log.critical(
            "NOVA is already running on this computer (another bot.py is open). "
            "Close that one first; two copies make her answer everything twice."
        )
        sys.exit(1)
    return lock


def open_dashboard() -> subprocess.Popen | None:
    """Start dashboard.py in its own window, if open_dashboard is on in config.yaml.

    Returns:
        subprocess.Popen | None: The dashboard process, or None if it's turned
        off, couldn't start, or NOVA is in Docker (which has no screen; the web
        app, webapp.py, runs next to her there instead).
    """
    if IN_DOCKER or not config.get().open_dashboard:
        return None
    try:
        return subprocess.Popen([sys.executable, str(PROJECT_DIR / "dashboard.py")], cwd=PROJECT_DIR)
    except OSError as error:
        log.warning("Couldn't open the dashboard: %r", error)
        return None


async def main() -> None:
    """Start the bot with the token from .env."""
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        log.critical("DISCORD_TOKEN is not set in .env, so NOVA can't log in.")
        return
    asyncio.get_running_loop().set_exception_handler(log_task_errors)

    log.info("Starting NOVA...")
    dashboard = open_dashboard()
    try:
        # Connect to the AI first, then run the bot; both shut down cleanly.
        async with agent, bot:
            try:
                await bot.start(token)
            finally:
                if chess_games is not None:
                    await chess_games.close()
                if voice_chats is not None:
                    await voice_chats.close()
    finally:
        if dashboard is not None and dashboard.poll() is None:
            dashboard.terminate()  # The dashboard closes when the bot stops.
        log.info("NOVA stopped.")


if __name__ == "__main__":
    _instance_lock = claim_single_instance()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Stopped with Ctrl+C.")
