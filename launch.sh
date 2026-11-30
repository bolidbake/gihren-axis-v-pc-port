#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if python3 -c "import PIL" 2>/dev/null; then
  exec python3 launcher.py "$@"
fi

VENV_PY=".venv/bin/python"
if [ ! -x "$VENV_PY" ] || ! "$VENV_PY" -c "import PIL" 2>/dev/null; then
  echo "[setup] Installing Pillow into .venv/ (one-time)..."
  python3 -m venv --system-site-packages .venv
  "$VENV_PY" -m pip install -r requirements.txt
fi

exec "$VENV_PY" launcher.py "$@"
