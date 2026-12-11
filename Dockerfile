FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/app/data \
    DATABASE_URL=sqlite:////app/data/database/media_studio.db

# Local, free TTS for verification / Japanese narration: Open JTalk (+ NAIST dictionary and
# the NIT ATR503 M001 HTS voice from Debian "contrib") and eSpeak NG. Disable with
# --build-arg INSTALL_LOCAL_TTS=false. Voice licences must still be confirmed by the
# operator in the dashboard before publishing (see docs/TTS.md).
ARG INSTALL_LOCAL_TTS=true
RUN if [ "$INSTALL_LOCAL_TTS" = "true" ] && [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i 's/^Components: main$/Components: main contrib/' /etc/apt/sources.list.d/debian.sources; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk ca-certificates \
    && if [ "$INSTALL_LOCAL_TTS" = "true" ]; then \
        apt-get install -y --no-install-recommends open-jtalk open-jtalk-mecab-naist-jdic \
            hts-voice-nitech-jp-atr503-m001 espeak-ng; \
    fi \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN useradd --create-home --uid 1000 studio \
    && mkdir -p /app/data && chown -R studio:studio /app/data
USER studio

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"

CMD ["sh", "-c", "python -m app.cli init-db && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
