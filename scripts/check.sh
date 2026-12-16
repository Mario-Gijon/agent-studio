#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

uv run --project "$REPO_ROOT/backend" --extra dev --directory "$REPO_ROOT/backend" pytest
uv run --project "$REPO_ROOT/backend" --extra dev --directory "$REPO_ROOT/backend" ruff check \
  src tests
npm --prefix "$REPO_ROOT/frontend" run typecheck
npm --prefix "$REPO_ROOT/frontend" run lint
npm --prefix "$REPO_ROOT/frontend" run test
npm --prefix "$REPO_ROOT/frontend" run build
git -C "$REPO_ROOT" diff --check
git -C "$REPO_ROOT" diff --cached --check
