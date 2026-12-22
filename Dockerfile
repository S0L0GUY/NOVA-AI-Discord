# NOVA: the Discord bot and her web dashboard. compose.yaml runs one container of each.
FROM python:3.13-slim

ENV NOVA_DOCKER=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# .dockerignore decides what's copied: only code, never .env, chats or memories.
COPY . .
RUN chmod +x docker-entrypoint.sh

# Like Ctrl+C, so NOVA logs out of Discord properly when the container stops.
STOPSIGNAL SIGINT
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["python", "bot.py"]
