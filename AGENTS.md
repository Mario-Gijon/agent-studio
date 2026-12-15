# Agent Studio development instructions

## Scope and source of truth

- Follow `docs/planning/agent-studio-mvp/` as the approved product and technical plan.
- Work only on the milestone explicitly authorized for the current branch. The current authorized milestone is AS.05; stop after it and wait for external review. Do not advance to AS.06 without explicit authorization.
- Do not rewrite planning documents to match implementation choices. Record implementation decisions and deviations under `docs/implementation/`.
- Do not add a database, external agent framework, extra model/provider, paid API, Fast tier, or automatic fallback.

## Codex integration

- Use the user's installed Codex App Server and existing ChatGPT authentication. Never read or write credential files in application code, copy authentication data, or log raw protocol payloads.
- Keep App Server on a process owned by this application over stdio. Never connect to or terminate other Codex processes.
- Select `gpt-6-luna`, reasoning effort, standard service tier, approval policy, and workspace permissions explicitly for every supported operation. If the installed protocol cannot verify a required policy, fail closed and document the limitation.
- Managed work uses independent Agent Studio-owned threads under backend supervision. Keep native multi-agent tools disabled using the supported App Server feature flags and per-thread config. These are configuration requests; do not claim effective behavior unless confirmed by runtime evidence. Do not enable autonomous orchestration until the required controls are verified and the milestone is authorized.
- AS.05 is simulation-only. Never start real autonomous execution or inference from the execution supervisor. The API live-start route must remain hard-blocked until a later explicit human authorization resolves AS.03 cooperative/process risks and the required controls are verified.
- Before any turn, read the existing ChatGPT account state, Codex ordinary-usage permission, five-hour and weekly windows, and Luna/effort availability. These reads must not start a turn. Treat turn-start timeouts as ambiguous: never retry until the session state has been reconciled.
- Keep JSON-RPC transport separate from application/domain code. Version-check protocol assumptions against locally generated schemas.

## Security and local development

- Bind the API to `127.0.0.1`; do not expose App Server to the browser or network.
- Keep responses and logs sanitized. Never commit account identifiers, emails, credentials, private prompts, or raw authentication/account responses.
- Do not use `sudo`, modify global Codex configuration, install system-wide dependencies, or modify other projects.
- Use the checked-in Python and npm lockfiles and project-local environments. Preserve unrelated work and never force-push or merge into `main`.

## Quality and delivery

- Add deterministic tests for protocol and policy behavior; use a simulated App Server for automated tests.
- Event queue overflow must invalidate continuity explicitly and require state reconciliation; never silently drop execution, quota, state, or cancellation events.
- Do not claim a check passed unless its command was run and its result recorded.
- Keep changes inside the authorized milestone, run `git diff --check`, and review staged files before committing or pushing.
- Keep `docs/implementation/STATUS.md`, `DECISIONS_LOG.md`, and the milestone report current enough for a new session to continue safely.
