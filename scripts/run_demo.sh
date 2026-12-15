#!/usr/bin/env bash
# Mac/Linux twin of run_demo.ps1. Usage: scripts/run_demo.sh [demo|live] [port]
set -euo pipefail
cd "$(dirname "$0")/.."
MODE="${1:-demo}"; PORT="${2:-8001}"
PY=.venv/bin/python
[ -d frontend/node_modules ] || npm --prefix frontend ci
npm --prefix frontend run build
if [ "$MODE" = live ]; then
  export ZIG_ENV_FILE=.env.live ZIG_DATA_MODE=live DATABASE_URL=sqlite:///./zig_live.db
  $PY -m alembic upgrade head
else
  export ZIG_DATA_MODE=demo DATABASE_URL=sqlite:///./zig_hackathon_demo.db
  $PY -m alembic upgrade head
  $PY -m backend.seed --showcase --end-date "$(date +%F)"
fi
echo "Open http://127.0.0.1:$PORT ($MODE)"
exec $PY -m uvicorn backend.main:app --host 127.0.0.1 --port "$PORT"
