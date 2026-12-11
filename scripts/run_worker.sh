#!/usr/bin/env bash
# Run the background worker. Use --once from cron to process the queue and exit.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .venv/bin/activate ]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi
exec python -m app.worker "$@"
