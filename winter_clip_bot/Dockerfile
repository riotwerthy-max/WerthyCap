FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
# Deno — JavaScript-движок, без которого yt-dlp не может нормально качать с YouTube
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py clipper.py database.py ./
# при каждом старте обновляем yt-dlp — YouTube регулярно ломает старые версии
CMD ["sh", "-c", "pip install -q -U --no-cache-dir 'yt-dlp[default]' || true; python bot.py"]
