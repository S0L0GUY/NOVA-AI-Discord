# NOVA-AI-Discord
A Simplistic version of NOVA-AI that runs in Discord, powered by Google's Gemini Live API. It can also run on your own computer with LM Studio or Ollama.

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

5. Start the bot:

```bash
python bot.py
```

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


## **How to set up an auto-update and reboot service for your Raspberry Pi bot**

### **1. Navigate to your bot directory**

```bash
cd ~/NOVA-AI-Discord
```

#### **2. Create or edit the auto-update script**

```bash
nano auto_update.sh
```

* This script can be found in the repository folder
* Write your script inside (example: pull updates from Git and restart if changes are detected).
* Save and exit (`CTRL+O`, `Enter`, `CTRL+X`).

#### **3. Make the script executable**

```bash
chmod +x auto_update.sh
```

#### **4. Create a systemd service file**

```bash
sudo nano /etc/systemd/system/nova-update-reboot.service
```

* Add your service configuration, this can be found in the `auto_starts` folder

* Save and exit.

#### **5. Reload systemd to recognize the new service**

```bash
sudo systemctl daemon-reload
```

#### **6. Enable the service to start on boot**

```bash
sudo systemctl enable nova-update-reboot
```

#### **7. Start the service immediately**

```bash
sudo systemctl start nova-update-reboot
```

#### **8. Check service status (optional)**

```bash
sudo systemctl status nova-update-reboot
```

* You should see it active/running.
