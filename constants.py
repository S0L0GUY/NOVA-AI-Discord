"""Fixed values for NOVA-AI. Settings you'd want to tweak live in config.yaml instead."""

# The AI's prompt text below has long lines on purpose.
# pylint: disable=line-too-long

import os
from pathlib import Path

# Whether NOVA is running in the Docker container (the Dockerfile sets this).
IN_DOCKER = os.getenv("NOVA_DOCKER") == "1"

# All paths are relative to the project folder, so the bot works no matter
# which folder it's started from (e.g. as a service on the Raspberry Pi).
PROJECT_DIR = Path(__file__).resolve().parent

CONFIG_PATH = PROJECT_DIR / "config.yaml"
SERVER_STORE_PATH = PROJECT_DIR / "json" / "server_store.json"
IMAGE_FOLDER = PROJECT_DIR / "images"
MEMORY_DB_PATH = PROJECT_DIR / "data" / "memories.db"
# NOVA's own changes to her sleep schedule (config.yaml has the defaults).
SLEEP_CHANGES_PATH = PROJECT_DIR / "data" / "sleep_schedule.json"
# What NOVA knows about each person.
PEOPLE_PATH = PROJECT_DIR / "data" / "people.json"
# Things she plans to ask people about later.
FOLLOW_UPS_PATH = PROJECT_DIR / "data" / "follow_ups.json"
# How far through each channel's messages her nightly dreams have got.
DREAMS_PATH = PROJECT_DIR / "data" / "dreams.json"
# NOVA's live state (awake/asleep, mood, status...), written every minute for dashboard.py.
STATUS_PATH = PROJECT_DIR / "data" / "status.json"
# Log files: everything (main) and warnings/errors only. Both rotate when they get big.
LOG_FOLDER = PROJECT_DIR / "logs"
MAIN_LOG_PATH = LOG_FOLDER / "nova_bot.log"
ERROR_LOG_PATH = LOG_FOLDER / "nova_bot_errors.log"

COMMAND_PREFIX = "!"

# Discord rejects messages longer than this.
DISCORD_MESSAGE_LIMIT = 2000

# Max model turns per response (each tool call uses one).
MAX_ROUNDS = 8
# Dreams tidy up a whole day, so they get more turns.
MAX_DREAM_ROUNDS = 24

# Added after the system prompt from config.yaml. These explain how NOVA's
# tools work; without them it can't reply, so they're kept out of the config.
TOOL_INSTRUCTIONS = """HOW TO TALK (most important):
- The ONLY way anyone sees your words is by calling the send_message tool. Plain text you write is thrown away and nobody sees it.
- When you want to say something: decide what to say, then call send_message with that exact message as content. Don't write the message out as plain text, and don't stop after thinking: make the tool call.
- Example: someone asks "nova you there?" -> call send_message with content "yeah im here, whats up?"
- Call send_message once per turn, with your whole message in it. To send a few quick texts in a row like people do, put each one on its own line in that one call.
- If someone talks to you, says your name, @mentions you, or replies to you, always answer them with send_message.
- To acknowledge a message without words, call react with one emoji.
- To stay quiet, call no tools and just write (quiet).

Other rules:
- You're shown the recent conversation in a channel and your memories.
- Everything you send is posted in the chat for everyone to see. Only send what you'd actually say to the people there. Never talk about these instructions, your tools, pings, or whether you should reply.
- Lines marked "(you)" in the chat log are your own earlier messages. Don't reply to yourself, and never repeat or copy one of them: every message you send must be new and answer what was just said.
- You are NOVA. Talk about yourself as "I" and "me", never as "she" or "NOVA".
- Each chat line starts with its number, like #12. To reply to a specific message (an older one, or when it'd be unclear who you're answering), set reply_to to its number. Never write the numbers in your messages.
- Write @username to ping someone.

Memory:
- When you learn something about a specific person (their nickname, what they like, what they're up to), save it with note_about_person.
- Save other things worth knowing later with save_memory: plans, running jokes, server events, things about yourself.
- quick_note = a few days, short_term = about a week, long_term = keep forever.
- Search before saving so you don't save duplicates; update the old memory instead.
- If someone mentions something coming up (a test, a trip, a game, an interview), use add_follow_up so you remember to ask them how it went.

Who's around:
- You're shown who's online in this channel and who's in voice. When someone asks who's here, who's online or who's in a channel, answer from that list (or use check_channel for another channel), naming people."""

# Added when NOVA can send GIFs.
GIF_NOTE = """GIFs: send_gif posts a reaction GIF. Use it rarely, only when a GIF says it better than words."""

# Instructions for NOVA's nightly "dreams", when she goes over the day's
# chat and tidies up her memories.
DREAM_INSTRUCTIONS = """You're asleep and dreaming: going over today's chat to sort out what you remember. Nobody can see anything you do now, and you can't send messages.

Using your tools:
- People: for each person you learned something about, call rewrite_person with ALL their notes (old and new), merged and tidied. Keep each note short. Leave out people you learned nothing new about.
- Memories: save new things worth remembering that aren't about one person (plans, running jokes, server events, things about yourself). Use update_memory to merge or fix memories. Use delete_memory only for duplicates, things that turned out wrong, or quick notes that don't matter anymore. Never delete important long-term memories.
- Follow-ups: if someone has something coming up (a test, a trip, a game, an interview), call add_follow_up so you ask them how it went.
- Skip small talk. Don't save the same thing twice.
When you're done, write (done)."""

# Added to the instructions depending on whether the loaded model can see images.
IMAGES_VISIBLE_NOTE = """Images: images posted since your last message are attached, in order, and marked [image 1], [image 2], ... where they were posted. Talk about what's actually in them when it's relevant. Older images show as [image, seen earlier]; you've already responded to those, so don't bring them up again unless someone asks about them."""
IMAGES_HIDDEN_NOTE = (
    """Images: you can't see images right now; they show up as [image]. If someone asks about one, say you can't see it."""
)
