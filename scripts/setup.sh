#!/usr/bin/env bash
# Local setup: virtualenv, dependencies, .env, database.
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python3}"
if [ ! -d .venv ]; then
  "$PYTHON" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --upgrade pip >/dev/null
pip install -r requirements.txt pytest ruff

if [ ! -f .env ]; then
  cp .env.example .env
  keys="$(python -m app.cli generate-keys)"
  secret="$(echo "$keys" | sed -n 's/^APP_SECRET_KEY=//p')"
  fernet="$(echo "$keys" | sed -n 's/^YOUTUBE_TOKEN_ENCRYPTION_KEY=//p')"
  sed -i.bak "s|^APP_SECRET_KEY=.*|APP_SECRET_KEY=${secret}|" .env
  sed -i.bak "s|^YOUTUBE_TOKEN_ENCRYPTION_KEY=.*|YOUTUBE_TOKEN_ENCRYPTION_KEY=${fernet}|" .env
  rm -f .env.bak
  echo ".env created with generated secrets."
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "WARNING: ffmpeg not found. Install it (apt install ffmpeg / brew install ffmpeg)."
fi

python -m app.cli init-db
if ! grep -q '^ADMIN_PASSWORD_HASH=.\+' .env; then
  echo "Set the admin password:"
  hash="$(python -m app.cli hash-password)"
  sed -i.bak "s|^ADMIN_PASSWORD_HASH=.*|ADMIN_PASSWORD_HASH=${hash}|" .env && rm -f .env.bak
fi
echo "Done. Start: uvicorn app.main:app --port 8000  /  worker: scripts/run_worker.sh"
