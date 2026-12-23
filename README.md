# NOVA-AI-Discord
A Simplistic version of NOVA-AI that runs in Discord, powered by Google's Gemini Live API.

## **What NOVA does**

* **Chats like a person.** She reads the channel, decides whether to answer, and types at a human speed. She always answers pings, replies, DMs and her name. She can also react with emoji and send GIFs.
* **Talks in voice chats.** She listens to everyone, knows who said what, and answers out loud. See [Voice chats](#voice-chats).
* **Remembers things.** She saves memories and notes about people. Notes last 3 days, short-term memories 7 days, and long-term ones until they're deleted. What she learns in a DM stays in DMs with that person.
* **Has a life.** She has a bedtime, moods, energy and a changing Discord status. At night she "dreams": she goes over the day's chats and tidies her memories.
* **Breaks the ice.** When a text channel or a voice chat she's in goes quiet, she brings up something new. See [Breaking the ice](#breaking-the-ice).
* **Follows up.** If someone mentions a test or a trip, she asks later how it went.
* **Knows who's around.** She sees who's online in the channel and who's in voice, and can check other channels.
* **Shows you what she's up to** in a [dashboard](#the-dashboard).

Type `/help_nova` in Discord to see everything you can do with her. Only you see the answer.

Her personality, sleep schedule and every other setting are in `config.yaml`, with an explanation next to each one. Anyone in the server can also use `!read_messages 10`, which prints the channel's last 10 messages to her log.

## **Setup**

1. Install Python 3.11 or newer, then the packages:

```bash
pip install -U -r requirements.txt
```

2. On the Bot page of the [Discord Developer Portal](https://discord.com/developers/applications), turn on **Message Content Intent**, **Server Members Intent** and **Presence Intent**.
3. Get a Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).
4. Copy `.env.example` to `.env` and fill it in. Never commit `.env` or share it:

```
DISCORD_TOKEN=your-discord-bot-token
GEMINI_API_KEY=your-gemini-api-key
GIPHY_API_KEY=optional-for-gifs
```

The other settings in `.env.example` are for the web dashboard and Docker, explained below. GIFs need a free key from [GIPHY](https://developers.giphy.com).

5. Start the bot:

```bash
python bot.py
```

## **Breaking the ice**

When people stop talking for a while, she brings up something new. She tries once per silence: if nobody answers, she leaves it until someone talks again. She doesn't do it at bedtime or while she's asleep.

* **In text channels:** 30 to 60 minutes after the last message, up to 4 times a day in total. Only in channels where she has chatted in the last week and someone has talked in the last 6 hours. She skips it if the last messages were about something serious. Change this under `idle_chat` in `config.yaml`; list channel names in `channels` to choose where she may do it.
* **In a voice chat she's in:** after about 3 to 4.5 minutes without anyone talking, unless everyone is deafened. Change `break_ice_minutes` under `voice`, or set it to 0 to turn it off.

## **Voice chats**

Get in a voice channel and type `!join`, or ask her in a text channel to get in voice. She also drops in by herself: every 20 minutes she looks for a voice channel with at least one person in it (bots don't count), joins the fullest one and says hi. `!leave` or asking her out loud makes her go. She also leaves when she's been alone for a minute, or when she falls asleep.

* **It needs** the packages in `requirements.txt` and a `GEMINI_API_KEY`. In Discord, she needs the **Connect** and **Speak** permissions, and **Send Messages** in the voice channel.
* **When she drops in by herself:** she skips it at bedtime, while she's asleep, or if she's already in a call in that server. She also skips the AFK channel, stage channels, full channels, and ones she isn't allowed to join. If someone makes her leave, she doesn't drop in on that channel again until everyone has left it, but `!join` still works. Change how often with `drop_in_minutes`, or set it to 0 to turn it off.
* **With several people:** Discord sends her each person's voice separately. If people talk over each other, she hears them one after the other, each with their name. She answers once everyone has been quiet for a moment.
* **She decides when to speak.** She hears everything, and each time she chooses whether to answer by using a tool called `respond`. If she doesn't use it, nobody hears her. If she forgets it while answering someone who said her name, or the only other person in the call, she's heard anyway. Turn this off with `decides_when_to_speak: false`, and everything she comes up with is said out loud.
* **She can react to noises** that aren't talking, like a dog barking or something falling over. She picks which ones are worth it, using a tool called `react_to_noise`, and then ignores other noises for 30 seconds. Change that with `noise_wait_seconds`, or turn it off with `react_to_noise: false`. She can only hear what Discord sends, and Discord's noise suppression (each person's **User Settings > Voice & Video**) removes most noises before they reach her.
* **Interrupting her** works by talking for about half a second. A short "mhm" or a laugh doesn't stop her.
* **Ask her about a text channel**, like "what are they saying in general?". She reads the newest messages (up to 50) and tells you. She only looks in channels that everyone in the call can see, and she can't see pictures there.
* **She can use** her memories and notes about people, and save new ones. What was said in a call isn't saved as text. Only her own lines are in the log.
* **Settings** are under `voice` in `config.yaml`: how she sounds, how long she waits before answering, and turning voice off. Changes apply the next time she joins (`drop_in_minutes` and `break_ice_minutes` right away).

**Tell people she's listening.** When she joins, she posts in the voice channel's chat that she's a bot and that what's said goes to Google. If she can't post that, she doesn't join. Many places require everyone's permission to record or pass on a conversation. The rules under [Privacy, cost and rules](#privacy-cost-and-rules) count for voice too, including the age limit.

If something doesn't work, look in the log (`logs/nova_bot.log`):

| What happens | What to check |
| --- | --- |
| "voice isn't installed" | Run `pip install -U -r requirements.txt` and restart her. |
| She's in the call but nobody can hear her, or she can't hear anyone | Run `pip show davey`. It has to be older than 0.2, because discord.py 2.7.1 can't encrypt voice with newer versions. |
| "Voice lost its connection to Gemini" | The same causes as under [If she doesn't answer](#if-she-doesnt-answer). |
| She answers too early or too late | Change `pause_seconds`. |
| She doesn't answer | Say "Nova". The log says "NOVA kept this to herself" when she had an answer but didn't choose to say it. |
| She talks too much or too little | Change "When to talk" in `VOICE_INSTRUCTIONS` in `constants.py`. |

## **Running in Docker (also on a server without a screen)**

Docker runs the bot and her dashboard, which you open in a browser. It needs [Docker](https://docs.docker.com/get-started/get-docker/) with Compose; on Windows that's Docker Desktop.

1. Do steps 2 to 4 of the setup above.
2. **Stop any other copy of NOVA first**, including `python bot.py` on another computer. Two copies answer everything twice.
3. In the bot's folder, run:

```bash
docker compose up -d --build
```

4. Open <http://localhost:8080> (or the `PORT` in `.env`).

| To | Run |
| --- | --- |
| See what NOVA is doing | `docker compose logs -f bot` |
| Stop her | `docker compose down` |
| Update after changing the code or `git pull` | `docker compose up -d --build` |
| Apply changes to `.env` | `docker compose up -d` |

NOVA starts again by herself after a crash or a reboot, as long as Docker starts with the computer. Changes to `config.yaml` apply on the next message, as usual. If one doesn't, run `docker compose restart`.

### **Opening the dashboard from another device**

The dashboard shows private chats and notes about people, so at first only the computer it runs on can open it. On a server, pick one:

* **On your home network:** put this in `.env`, run `docker compose up -d`, and open `http://<server's IP address>:8080`. The browser asks for the password; any username works.

  ```
  DASHBOARD_PASSWORD=a-long-password
  DASHBOARD_BIND=0.0.0.0
  ```

* **Over SSH, with nothing opened up:** run `ssh -L 8080:localhost:8080 you@server` on your own computer, then open <http://localhost:8080> there.

Don't forward the port on your router: the dashboard uses plain HTTP, so the password could be read on the way. Use SSH or a VPN like Tailscale instead.

### **Moving NOVA to a server**

Git doesn't carry over her private files. After cloning the repository on the server, stop NOVA on the old computer and copy these into the new folder: `.env`, `data/`, `json/` and `images/`. Set `TZ` in `.env` to your own time zone, so she sleeps when you do.

## **The dashboard**

It shows whether NOVA is awake, her mood, what she's said, her servers, sleep schedule, follow-ups and notes about people. On the Memories page you can add, edit and delete her memories; deleted ones are kept in `data/memories_archive.db`. Everything else is read-only.

| Version | How to open it |
| --- | --- |
| Web app, with Docker | Starts with NOVA. Open <http://localhost:8080>. |
| Web app, without Docker | Run `python webapp.py` next to the bot and open the same address. |
| Desktop window | Opens with `python bot.py`. Turn it off with `open_dashboard: false` in `config.yaml`, for example on a computer without a screen. |

## **Gemini Live**

NOVA's AI runs on Google's servers. Choose the model with `gemini: model` in `config.yaml`; changes apply on the next message. The key is `GEMINI_API_KEY` in `.env`, and changing it needs a restart.

### **How Gemini Live is used**

* In voice chats, she listens and talks through one Live session per call. The rest of this list is about text.
* Live models can only answer with audio. In text channels, NOVA's messages come from her `send_message` tool as normal text, and the audio is thrown away. If she forgets the tool, the transcript of what she said is used instead (see `send_plain_text_replies`).
* Each reply opens its own Live session, so nothing carries over between channels or DMs.
* She can see PNG and JPEG images. Other types, like GIF and WebP, are skipped.
* The model has to be a conversational Live model, like `gemini-4-live` (the default) or `gemini-live-1`.

### **Privacy, cost and rules**

* The chats, DMs, memories, people notes and images NOVA reads are sent to Google. While she's in a voice chat, so is everything people say there. On the free tier, Google may use them to improve its products. On the paid tier it doesn't.
* The free tier has usage limits. See [Gemini API pricing](https://aistudio.google.com/docs/pricing).
* Google's [terms](https://ai.google.dev/gemini-api/terms) require API users to be 18 or older, and don't allow the API in apps that people under 18 are likely to use.

### **If she doesn't answer**

Look in `logs/nova_bot_errors.log`:

* `GEMINI_API_KEY is not set in .env`: add the key and restart the bot.
* `APIError` with 1007 or 1008: usually a wrong model name or API key.
* `APIError` with 429 or 1011 that mentions quota: you've hit the usage limit. Wait until it resets.

## **Where things are kept**

| Place | What's in it |
| --- | --- |
| `.env` | Tokens, keys and the dashboard password |
| `config.yaml` | Every other setting |
| `data/` | Memories, notes about people, follow-ups, sleep changes and her current status |
| `json/server_store.json` | Recent messages from her servers and DMs |
| `images/` | Pictures posted in chat |
| `logs/` | `nova_bot.log` (everything) and `nova_bot_errors.log` (only problems) |

Apart from `config.yaml`, these are private: don't commit or share them. To back NOVA up, copy them somewhere safe.

## **Starting and updating by herself on a server or Raspberry Pi**

### **With Docker**

She already starts again after a reboot. To also update her every night at 4:00, run `crontab -e` and add this line, with your own folder:

```
0 4 * * * cd /home/pi/NOVA-AI-Discord && git pull --ff-only && docker compose up -d --build
```

### **Without Docker**

1. Create the service with `sudo nano /etc/systemd/system/nova.service`. Change the user and the folders to yours; this example has the packages installed in a virtual environment called `.venv`:

   ```ini
   [Unit]
   Description=NOVA Discord bot
   Wants=network-online.target
   After=network-online.target

   [Service]
   User=pi
   WorkingDirectory=/home/pi/NOVA-AI-Discord
   ExecStart=/home/pi/NOVA-AI-Discord/.venv/bin/python bot.py
   KillSignal=SIGINT
   Restart=on-failure
   RestartSec=10

   [Install]
   WantedBy=multi-user.target
   ```

2. Start it now and after every reboot: `sudo systemctl enable --now nova`
3. Check on it: `sudo systemctl status nova`
4. To update: `git pull`, then `.venv/bin/pip install -U -r requirements.txt`, then `sudo systemctl restart nova`

## **Working on the code**

```bash
pip install pytest
pytest
```

The tests don't need Discord, an AI or any keys. The code checks are described in [.github/CODE_QUALITY.md](.github/CODE_QUALITY.md).

| File | What it does |
| --- | --- |
| `bot.py` | Connects to Discord and passes messages to NOVA |
| `classes/ai_agent.py`, `classes/agent_tools.py` | Decide when and how she responds, and the tools she uses |
| `classes/help.py` | What `/help_nova` says. Update it when she learns something new |
| `classes/gemini_backend.py` | Connects to Gemini Live |
| `classes/tool_calls.py` | Describes her tools to the model and runs its calls with the right types |
| `classes/voice.py` | Voice chats: joining, leaving, and the conversation with Gemini Live |
| `classes/voice_attention.py` | Noticing her name in a call |
| `classes/voice_turns.py`, `classes/voice_audio.py` | Whose turn it is to be heard, and the sound to and from Discord |
| `webapp.py`, `web/` | The web dashboard: the server, and the page in the browser |
| `dashboard.py` | The desktop dashboard |
| `classes/dashboard_data.py` | Reads NOVA's files for both dashboards |
| `Dockerfile`, `compose.yaml`, `docker-entrypoint.sh` | The Docker setup |
| `constants.py` | Fixed values and the instructions for her tools |
