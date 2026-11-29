"""NOVA-AI Discord bot entry point."""

import os

import discord
from discord.ext import commands
from dotenv import load_dotenv
from classes.message_history import LocalServerManager

load_dotenv()

intents = discord.Intents.default()
intents.message_content = True  # Must also be enabled in the Developer Portal.

bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready() -> None:
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    print(f"Connected to {len(bot.guilds)} server(s):")
    for guild in bot.guilds:
        print(f"- {guild.name} (ID: {guild.id})")



def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    assert token is not None
    bot.run(token)


if __name__ == "__main__":
    main()
