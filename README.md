# NOVA-AI-Discord
A Simplistic version of NOVA-AI that runs in Discord, powered by Google's Gemini Live API. It can also run on your own computer with LM Studio or Ollama.

## **What NOVA does**

* **Chats like a person.** She reads the channel, decides whether to answer, and types at a human speed. She always answers pings, replies, DMs and her name. She can also react with emoji and send GIFs.
* **Remembers things.** She saves memories and notes about people. Notes last 3 days, short-term memories 7 days, and long-term ones until they're deleted. What she learns in a DM stays in DMs with that person.
* **Has a life.** She has a bedtime, moods, energy and a changing Discord status. At night she "dreams": she goes over the day's chats and tidies her memories.
* **Follows up.** If someone mentions a test or a trip, she asks later how it went.
* **Knows who's around.** She sees who's online in the channel and who's in voice, and can check other channels.
* **Shows you what she's up to** in a [dashboard](#the-dashboard).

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

### **LM Studio or Ollama with Docker**

`localhost` in `config.yaml` still means the computer Docker runs on. On Linux, Ollama or LM Studio also has to accept connections from other addresses (`OLLAMA_HOST=0.0.0.0`, or "Serve on Local Network" in LM Studio). If the AI runs on a different computer than NOVA, use that computer's IP address.

## **The dashboard**

It shows whether NOVA is awake, her mood, what she's said, her servers, sleep schedule, follow-ups and notes about people. On the Memories page you can add, edit and delete her memories; deleted ones are kept in `data/memories_archive.db`. Everything else is read-only.

| Version | How to open it |
| --- | --- |
| Web app, with Docker | Starts with NOVA. Open <http://localhost:8080>. |
| Web app, without Docker | Run `python webapp.py` next to the bot and open the same address. |
| Desktop window | Opens with `python bot.py`. Turn it off with `open_dashboard: false` in `config.yaml`, for example on a computer without a screen. |

## **Choosing the AI**

Set `ai_backend` in `config.yaml`. Changes apply on the next message; only changes to `.env` need a restart.

| `ai_backend` | Runs on | Settings |
| --- | --- | --- |
| `"gemini"` (current) | Google's servers | `gemini: model`, plus `GEMINI_API_KEY` in `.env` |
| `"lm_studio"` | Your computer | `lm_studio: host` and `model` |
| `"ollama"` | Your computer | `ollama: host`, `model` and `context_length` |

### **How Gemini Live is used**

* NOVA is still text only. She doesn't join voice channels.
* Live models can only answer with audio. NOVA's messages come from her `send_message` tool as normal text, and the audio is thrown away. If she forgets the tool, the transcript of what she said is used instead (see `send_plain_text_replies`).
* Each reply opens its own Live session, so nothing carries over between channels or DMs.
* She can see PNG and JPEG images. Other types, like GIF and WebP, are skipped.
* The model has to be a conversational Live model, like `gemini-4-live` (the default) or `gemini-live-1`.

### **Privacy, cost and rules**

* The chats, DMs, memories, people notes and images NOVA reads are sent to Google. On the free tier, Google may use them to improve its products. On the paid tier it doesn't.
* The free tier has usage limits. See [Gemini API pricing](https://aistudio.google.com/docs/pricing).
* Google's [terms](https://ai.google.dev/gemini-api/terms) require API users to be 18 or older, and don't allow the API in apps that people under 18 are likely to use. For those servers, use LM Studio or Ollama.

### **If she doesn't answer**

Look in `logs/nova_bot_errors.log`:

* `GEMINI_API_KEY is not set in .env`: add the key and restart the bot.
* `APIError` with 1007 or 1008: usually a wrong model name or API key.
* `APIError` with 429 or 1011 that mentions quota: you've hit the usage limit. Wait, or switch `ai_backend`.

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
| `classes/gemini_backend.py`, `classes/ollama_backend.py` | Connect to Gemini Live and Ollama (LM Studio uses its own package) |
| `webapp.py`, `web/` | The web dashboard: the server, and the page in the browser |
| `dashboard.py` | The desktop dashboard |
| `classes/dashboard_data.py` | Reads NOVA's files for both dashboards |
| `Dockerfile`, `compose.yaml`, `docker-entrypoint.sh` | The Docker setup |
| `constants.py` | Fixed values and the instructions for her tools |
