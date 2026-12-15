# Agent Studio

Agent Studio is a local application for supervising software implementation plans with Codex. AS.01/AS.01.1 establishes the diagnostic UI and supervised Codex runtime. AS.02 adds deterministic project, plan, and Git preparation contracts. AS.05 adds a persisted deterministic execution supervisor exercised only through a data-only simulation; live autonomous execution remains hard-disabled.

## Requirements

- Linux (developed on Arch Linux / Omarchy)
- Python 3.14.10 (backend runtime; isolated in `backend/.venv/`)
- Node.js 22.22.3 is the planned baseline. The checked environment used Node 26.15.0 / npm 11.21.3; Node 22 was not present in the existing mise installations, so it was not installed. The frontend declares support for Node `>=22.12 <27` and npm `>=10`.
- Codex CLI 0.175.0 for the currently supported App Server protocol
- An existing Codex ChatGPT sign-in with access to `gpt-6-luna`

No API key or additional provider is used. Agent Studio never changes Codex's global configuration. The backend starts its own App Server process with native multi-agent features disabled and requests the same disablement in each new thread. Diagnostic reads do not start an inference turn. Managed turn starts repeat account, quota-window, model, and effort checks before sending inference.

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

## AS.02 project operations

The local API can register and inspect projects, import a validated plan ZIP/folder, prepare an explicitly authorized worktree, review status/diff, create file-scoped checkpoints, perform a confirmed normal push, and recover in a new branch or by explicit revert. It never fetches during ordinary queries, executes plan commands, runs project hooks, or treats `auto_push` as authorization. Mutations require the local UI Origin and the token returned by `GET /api/v1/local-token`; the token is stored separately from Codex authentication.

Settings and the local token use `XDG_CONFIG_HOME`; project and operation JSON, plan snapshots, and managed worktrees use `XDG_DATA_HOME`. No database or project content is stored inside this repository. Import limits, schema, examples, APIs, and current limitations are documented in [PLAN_FORMAT_V1.md](docs/implementation/PLAN_FORMAT_V1.md) and [AS.02.md](docs/implementation/AS.02.md).

## AS.03 role preparation

AS.03 adds versioned Orchestrator, Implementer, and Validator profiles, contextual skills, strict task/result contracts, bounded command evidence, and Git tree checks for role changes. AS.03.1 hardens project IDs, full-tree Validator checks, approval assessment, escalation reservations, and permission revalidation. The App Server checks hooks and native child sessions before managed role turns. No autonomous milestone supervisor, custom hook installation, or local model is implemented. See [AS.03.1.md](docs/implementation/AS.03.1.md) for current evidence and limits.

## AS.04 quota and interruption control

AS.04 reads the real Codex account-wide `codex` bucket, requires fresh five-hour and weekly windows, and gates managed turn starts both before admission and before JSON-RPC dispatch. Per-execution budgets require a separate local authorization; the account-wide observed increment is not attributed to an individual agent. A stop closes admission before reconciling and interrupting owned turns. State and `usage.csv` use XDG data storage; snapshots from disk are stale after restart. See [AS.04.1.md](docs/implementation/AS.04.1.md) for the latest policy and interruption hardening.

## AS.05 execution supervisor (simulation only)

AS.05 persists execution proposals, authorization bindings, milestone/task transitions, continuity packets, role/session identities, checks, findings, Git intents, checkpoints, and publication status under `XDG_DATA_HOME/agent-studio/executions/`. The deterministic simulator exercises dependent milestones against temporary Git repositories and a bare remote. It does not create Codex sessions, call `turn/start`, or perform real agent work. The `/start` API returns a locked response; there is no API path that can enable live inference. See [AS.05.md](docs/implementation/AS.05.md) for evidence and limitations.

## Checks

```bash
uv run --project backend --extra dev pytest -c backend/pyproject.toml backend/tests
uv run --project backend --extra dev ruff check backend/src backend/tests
npm --prefix frontend run typecheck
npm --prefix frontend run lint
npm --prefix frontend run build
./scripts/check.sh
git diff --check
git diff --cached --check
```

Automated protocol tests use a simulated App Server and do not consume inference quota. The diagnostic reads (`account/read`, `model/list`, `account/rateLimits/read`) also do not start turns.

## Project notes

- Approved planning: `docs/planning/agent-studio-mvp/`
- Current milestone evidence and open limitations: `docs/implementation/AS.01.md`
- AS.01.1 runtime hardening evidence: `docs/implementation/AS.01.1.md`
- Current progress: `docs/implementation/STATUS.md`
- Implementation decisions: `docs/implementation/DECISIONS_LOG.md`

AS.01 and AS.02 are externally accepted. AS.03 remains accepted as a base with AC01/AC03 partial. AS.04.1 is implemented. AS.05 is under external review; live autonomous execution remains disabled pending the human risk decision and verification of the remaining AS.03 controls. Do not advance to AS.06 until authorized.
