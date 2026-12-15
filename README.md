# Agent Studio

Agent Studio is a local application for supervising software implementation plans with Codex. The repository is in the AS.01 bootstrap milestone; the current UI is a diagnostic panel and does not start autonomous executions.

## Requirements

- Linux (developed on Arch Linux / Omarchy)
- Python 3.14.10 (backend runtime; isolated in `backend/.venv/`)
- Node.js 22.22.3 is the planned baseline. The checked environment used Node 26.15.0 / npm 11.21.3; the frontend declares support for Node `>=22.12 <27` and npm `>=10`.
- Codex CLI 0.175.0 for the currently supported App Server protocol
- An existing Codex ChatGPT sign-in with access to `gpt-6-luna`

No API key or additional provider is used. Agent Studio never changes Codex's global configuration. The backend starts its own App Server process and reads account, catalog, and quota information without starting an inference turn.

## Start the development services

From the repository root:

```bash
uv sync --project backend --extra dev --locked
npm --prefix frontend ci
./scripts/dev.sh
```

The API binds to `127.0.0.1:8000`; Vite uses the first free port starting at `127.0.0.1:5173` and proxies `/api` requests to the API. Press Ctrl-C to stop both services.

Alternatively, run them in separate terminals:

```bash
uv run --project backend uvicorn agent_studio.main:app --host 127.0.0.1 --port 8000
```

```bash
npm --prefix frontend run dev -- --host 127.0.0.1
```

Open <http://127.0.0.1:5173>. `GET http://127.0.0.1:8000/health` reports backend health; `/api/v1/codex/status`, `/models`, and `/quotas` report live Codex state. If Codex is unavailable, the backend remains available and reports a disconnected state.

## Checks

```bash
uv run --project backend --extra dev pytest -c backend/pyproject.toml backend/tests
uv run --project backend --extra dev ruff check backend/src backend/tests
npm --prefix frontend run typecheck
npm --prefix frontend run lint
npm --prefix frontend run build
git diff --check
```

Automated protocol tests use a simulated App Server and do not consume inference quota. The diagnostic reads (`account/read`, `model/list`, `account/rateLimits/read`) also do not start turns.

## Project notes

- Approved planning: `docs/planning/agent-studio-mvp/`
- Current milestone evidence and open limitations: `docs/implementation/AS.01.md`
- Current progress: `docs/implementation/STATUS.md`
- Implementation decisions: `docs/implementation/DECISIONS_LOG.md`

Only AS.01 is authorized in this bootstrap. Do not start AS.02 before the external review is complete.
