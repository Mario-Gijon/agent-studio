"""Deterministic Git tree snapshots and Validator write-scope checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_studio.projects.git import GitOperationError, GitService


class ValidatorScopeError(RuntimeError):
    """Validator changed paths outside the explicitly authorized evidence scope."""


@dataclass(frozen=True)
class WorktreeSnapshot:
    head_sha: str
    tree_sha: str
    entries: dict[str, tuple[str, str, str]]
    changed_paths: frozenset[str]


def snapshot_worktree(git: GitService, workspace: Path) -> WorktreeSnapshot:
    """Hash the effective worktree content using Git's temporary index and filters."""
    identity = git.inspect_repository(workspace)
    initial = git.inspect(identity)
    head = initial["head_sha"]
    changes = initial["working_tree"]["changes"]
    if any(item["index_status"] not in {" ", "?"} for item in changes):
        raise ValidatorScopeError("Worktree has staged changes; isolate the Validator snapshot")
    paths = frozenset(item["path"] for item in changes)
    tree = git.checkpoint_tree_preview(
        identity.checkout_root, sorted(paths), expected_head_sha=head
    ) if paths else git.tree_sha(identity.checkout_root, head)
    final = git.inspect(identity)
    final_paths = frozenset(item["path"] for item in final["working_tree"]["changes"])
    if final["head_sha"] != head or final_paths != paths:
        raise ValidatorScopeError("Worktree changed while the validation snapshot was captured")
    entries = _tree_entries(git, identity.checkout_root, tree)
    return WorktreeSnapshot(
        head_sha=head,
        tree_sha=tree,
        # A complete tree is required to distinguish an unchanged HEAD file from
        # an absent path, including a file an authorized role deletes/restores.
        entries=entries,
        changed_paths=paths,
    )


def compare_validator_scope(
    before: WorktreeSnapshot,
    after: WorktreeSnapshot,
    *,
    authorized_evidence_paths: frozenset[str],
) -> dict[str, Any]:
    """Permit only exact explicitly authorized test/evidence paths to change."""
    return compare_role_scope(
        "validator",
        before,
        after,
        authorized_paths=authorized_evidence_paths,
    )


def compare_role_scope(
    role: str,
    before: WorktreeSnapshot,
    after: WorktreeSnapshot,
    *,
    authorized_paths: frozenset[str],
) -> dict[str, Any]:
    """Check actual Git tree changes against a role's backend-authorized path set."""
    if role not in {"orchestrator", "implementer", "validator"}:
        raise ValidatorScopeError("Unknown role cannot be checked against a workspace")
    if before.head_sha != after.head_sha:
        raise ValidatorScopeError("Agent changed the reviewed branch HEAD")
    changed = {
        path
        for path in before.entries.keys() | after.entries.keys()
        if before.entries.get(path) != after.entries.get(path)
    }
    if any(not _valid_evidence_path(path) for path in authorized_paths):
        raise ValidatorScopeError("Authorized role scope contains an unsafe path")
    exact_only = role == "validator"
    unauthorized = sorted(
        path
        for path in changed
        if role == "orchestrator"
        or not any(
            path == scope
            or (not exact_only and path.startswith(scope.rstrip("/") + "/"))
            for scope in authorized_paths
        )
    )
    if unauthorized:
        raise ValidatorScopeError(f"{role.title()} changed paths outside its authorized scope")
    return {
        "tree_sha": after.tree_sha,
        "changed_paths": sorted(changed),
        "production_tree_unchanged": role in {"orchestrator", "validator"},
        "approved_tree_sha": after.tree_sha,
    }


def _tree_entries(
    git: GitService, root: Path, tree_sha: str
) -> dict[str, tuple[str, str, str]]:
    output = git.runner.run(
        root,
        "ls-tree",
        "-r",
        "-z",
        "--full-tree",
        tree_sha,
        max_stdout_bytes=32 * 1024 * 1024,
    ).stdout
    entries: dict[str, tuple[str, str, str]] = {}
    for record in output.split(b"\0"):
        if not record:
            continue
        metadata, separator, raw_path = record.partition(b"\t")
        if not separator:
            raise GitOperationError("Git returned an invalid tree entry")
        mode, object_type, object_id = metadata.decode("ascii").split(" ", 2)
        path = raw_path.decode("utf-8", errors="surrogateescape")
        if (object_type, mode) not in {
            ("blob", "100644"),
            ("blob", "100755"),
            ("blob", "120000"),
            ("commit", "160000"),
        }:
            raise ValidatorScopeError("Snapshot contains a symlink or non-regular file")
        if not re.fullmatch(r"[0-9a-f]{40,64}", object_id):
            raise GitOperationError("Git returned an invalid object id")
        entries[path] = (mode, object_type, object_id)
    return entries


def _valid_evidence_path(path: str) -> bool:
    if not path or path.startswith("/") or "\\" in path or "\x00" in path:
        return False
    parts = Path(path).parts
    return (
        ".." not in parts
        and "." not in parts
        and ".git" not in parts
        and ".gitmodules" not in parts
        and bool(parts)
    )
