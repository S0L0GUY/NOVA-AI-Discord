# NOVA: the Discord bot and her web dashboard. compose.yaml runs one container of each.
FROM python:3.13-slim

ENV NOVA_DOCKER=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
WORKDIR /app

# Debian's security fixes, and Discord's sound format for voice chats.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends libopus0 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
# discord.py 2.7.1 asks for PyNaCl below 1.6, which has a known vulnerability (CVE-2025-69277),
# so it's upgraded separately. pip then goes too: NOVA never uses it, and it carries its own
# outdated urllib3, msgpack and setuptools.
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir "PyNaCl>=1.6.2" \
    && pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3.13/ensurepip

# .dockerignore decides what's copied: only code, never .env, chats or memories.
COPY . .
RUN chmod +x docker-entrypoint.sh

# Like Ctrl+C, so NOVA logs out of Discord properly when the container stops.
STOPSIGNAL SIGINT
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["python", "bot.py"]
