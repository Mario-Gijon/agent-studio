#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
FIXTURE="$REPO_ROOT/tests/fixtures/as08-demo"
DEMO_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/agent-studio-as08-demo.XXXXXXXX")"
WORKTREE="$DEMO_ROOT/repository"
REMOTE="$DEMO_ROOT/demo.git"

mkdir -p "$WORKTREE"
cp -a "$FIXTURE/project/." "$WORKTREE/"

if [[ -e "$WORKTREE/task_core.py" || -e "$WORKTREE/task_store.py" || -e "$WORKTREE/task_cli.py" ]]; then
  echo "Demo fixture unexpectedly contains implementation code" >&2
  exit 1
fi

git init --quiet --initial-branch=main "$WORKTREE"
git -C "$WORKTREE" config user.name "Agent Studio AS08 Demo"
git -C "$WORKTREE" config user.email "agent-studio-as08-demo@invalid"
git -C "$WORKTREE" add README.md acceptance_tests
git -C "$WORKTREE" commit --quiet -m "Prepare empty task-list demo"
git init --quiet --bare --initial-branch=main "$REMOTE"
git -C "$WORKTREE" remote add origin "$REMOTE"
git -C "$WORKTREE" push --quiet --set-upstream origin main
git -C "$WORKTREE" switch --quiet --create feat/as08-demo-task-list
git -C "$WORKTREE" push --quiet --set-upstream origin feat/as08-demo-task-list

mkdir -p "$DEMO_ROOT/plan"
cp -a "$FIXTURE/plan/." "$DEMO_ROOT/plan/"
(
  cd "$DEMO_ROOT/plan"
  zip -q -r "$DEMO_ROOT/as08-demo-plan.zip" .
)

printf 'Demo root: %s\nRepository: %s\nBare remote: %s\nPlan folder: %s\nPlan ZIP: %s\n' \
  "$DEMO_ROOT" "$WORKTREE" "$REMOTE" "$DEMO_ROOT/plan" "$DEMO_ROOT/as08-demo-plan.zip"
printf 'Branch: %s\nBase SHA: ' "$(git -C "$WORKTREE" branch --show-current)"
git -C "$WORKTREE" rev-parse HEAD
