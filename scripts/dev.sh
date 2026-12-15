#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

uv run --project "$REPO_ROOT/backend" uvicorn agent_studio.main:app \
  --host 127.0.0.1 --port 8000 &
BACKEND_PID=$!
npm --prefix "$REPO_ROOT/frontend" run dev -- --host 127.0.0.1 &
FRONTEND_PID=$!

cleanup() {
  kill "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null || true
  wait "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

wait -n "$BACKEND_PID" "$FRONTEND_PID"
