"""NOVA-AI Discord bot entry point."""

import os
from pathlib import Path

import discord
from discord.ext import commands
from dotenv import load_dotenv
from classes.message_history import LocalServerManager

# TODO: MOve to constants
server_store_location = "json/server_store.json"
messages_per_channel = 100  # How many recent messages to save from each channel.
image_folder = Path("images")  # Where downloaded image attachments are saved.

load_dotenv()

local_server_manager = LocalServerManager(server_store_location)

intents = discord.Intents.default()
intents.message_content = True  # Must also be enabled in the Developer Portal.

bot = commands.Bot(command_prefix="!", intents=intents)


@bot.command()
async def read_messages(ctx, limit: int = 10):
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

        path = image_folder / f"{attachment.id}_{attachment.filename}"
        if not path.exists():  # Already downloaded on a previous startup.
            try:
                await attachment.save(path)
            except discord.HTTPException:
                print(f"    (could not download {attachment.filename}, skipped)")
                continue

        images.append(
            {
                "filename": attachment.filename,
                "path": path.as_posix(),
                "url": attachment.url,  # Discord links expire, so use "path".
            }
        )
    return images


@bot.event
async def on_ready() -> None:
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    print(f"Connected to {len(bot.guilds)} server(s):")

    local_server_manager.delete_database()
    image_folder.mkdir(parents=True, exist_ok=True)

    db = {}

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
                async for message in channel.history(
                    limit=messages_per_channel, oldest_first=False
                ):
                    db[guild.name][channel.name].insert(
                        0,
                        {
                            "username": f"@{message.author.name}",
                            "time_sent": message.created_at.replace(
                                tzinfo=None
                            ).isoformat(timespec="seconds"),
                            "content": message.content,
                            "images": await save_images(message),
                        },
                    )
            except discord.Forbidden:
                print(f"    (no permission to read #{channel.name}, skipped)")

    # Save everything to the server store in one write
    local_server_manager.upload_server(db)
    print("Server store updated.")


def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    assert token is not None
    bot.run(token)


if __name__ == "__main__":
    main()
