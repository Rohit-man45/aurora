#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "==> Creating virtual environment (.venv)"
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "==> Installing dependencies"
pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt

# .env wins over the ambient environment, so editing the file is always enough.
# (A stale `export GEMINI_API_KEY=...` in your shell used to win silently.)
if [ -f ".env" ]; then
  echo "==> Loading configuration from .env"
  set -a; # shellcheck disable=SC1091
  source .env; set +a
fi

if [ -z "${GEMINI_API_KEY:-}" ]; then
  echo "!! GEMINI_API_KEY is not set. Copy .env.example to .env and add your key," >&2
  echo "   or run: export GEMINI_API_KEY=..." >&2
  exit 1
fi

echo "==> Serving on http://localhost:8000"
exec uvicorn aurora.app:app --reload --port 8000
