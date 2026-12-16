"""Authorized project-plan preparation and bounded Git operations."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import threading
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from agent_studio.plans.importer import PlanSnapshotStore, ValidatedPlan
from agent_studio.projects.git import (
    GitOperationError,
    GitRevertError,
    GitService,
    RepositoryIdentity,
)
from agent_studio.projects.registry import (
    ProjectError,
    ProjectRegistry,
    SettingsService,
)
from agent_studio.projects.state import OperationStore, new_event


class PreparationError(RuntimeError):
    """An authorized preparation or Git operation was rejected safely."""

    def __init__(
        self,
        message: str,
        *,
        outcome: str | None = None,
        recovery_required: bool = False,
    ) -> None:
        self.outcome = outcome
        self.recovery_required = recovery_required
        super().__init__(message)


SENSITIVE_PATH_PARTS = {
    ".aws",
    ".ssh",
    ".gnupg",
    "secrets",
    "credentials",
    "private",
}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".kdbx"}
SECRET_PATTERNS = (
    re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(rb"\b(?:sk|sk-proj)-[A-Za-z0-9_-]{20,}\b"),
    re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(
        rb"(?im)^\s*(?:api[_-]?key|secret[_-]?key|password|access[_-]?token)\s*[:=]\s*['\"]?"
        rb"(?!example|placeholder|replace|your_)[A-Za-z0-9+/=_-]{20,}"
    ),
)


class ProjectPlanService:
    def __init__(self, plans: PlanSnapshotStore, projects: ProjectRegistry) -> None:
        self.plans = plans
        self.projects = projects

    def import_validated(
        self, project_id: str, validated: ValidatedPlan, source_name: str
    ) -> dict[str, Any]:
        self.projects.get(project_id)
        return self.plans.import_plan(project_id, validated, source_name)

    def list(self, project_id: str) -> list[dict[str, Any]]:
        self.projects.get(project_id)
        return self.plans.list(project_id)

    def verify(self, project_id: str, snapshot_id: str) -> tuple[dict[str, Any], ValidatedPlan]:
        self.projects.get(project_id)
        return self.plans.verify(project_id, snapshot_id)


class PreparationService:
    """Two-step proposal/authorization service. Importing a plan never prepares a worktree."""

    def __init__(
        self,
        projects: ProjectRegistry,
        settings: SettingsService,
        plans: PlanSnapshotStore,
        operations: OperationStore,
        git: GitService | None = None,
    ) -> None:
        self.projects = projects
        self.settings = settings
        self.plans = plans
        self.operations = operations
        self.git = git or projects.git
        self._lock = threading.RLock()

    def propose(
        self,
        project_id: str,
        snapshot_id: str,
        *,
        base_ref: str,
        target_branch: str,
        branch_mode: str,
        remote: str | None,
    ) -> dict[str, Any]:
        if branch_mode not in {"new", "continue"}:
            raise PreparationError("Work branch mode must be new or continue")
        record, identity = self._identity(project_id)
        plan_record, plan = self._plan(project_id, snapshot_id)
        root = identity.checkout_root
        target_branch = self.git.validate_branch_name(root, target_branch)
        settings = self.settings.get()
        protected = {branch.casefold() for branch in settings["protected_branches"]}
        if target_branch.casefold() in protected:
            raise PreparationError("Protected branches cannot be work targets")

        git_state = self.git.inspect(identity)
        local_branches = set(git_state["local_branches"])
        occupied = {item["branch"] for item in git_state["worktrees"] if item["branch"] is not None}
        if branch_mode == "new":
            if target_branch in local_branches:
                raise PreparationError("New work branch already exists locally")
            if target_branch in occupied:
                raise PreparationError("Target branch is already checked out in a worktree")
            resolved_ref, base_sha = self.git.resolve_base(root, base_ref)
        else:
            if target_branch not in local_branches:
                raise PreparationError("Continuation requires an existing local branch")
            if target_branch in occupied:
                raise PreparationError("Target branch is already checked out in a worktree")
            if base_ref not in {target_branch, f"refs/heads/{target_branch}"}:
                raise PreparationError("Continuation base must be the selected target branch")
            resolved_ref, base_sha = self.git.resolve_base(root, target_branch)

        remote_initial_sha: str | None = None
        remote_urls: dict[str, list[str]] | None = None
        remote_configuration_sha256: str | None = None
        if remote is not None:
            remotes = {item["name"] for item in git_state["remotes"]}
            if remote not in remotes:
                raise PreparationError("Selected remote is not configured in the project")
            remote_config = next(item for item in git_state["remotes"] if item["name"] == remote)
            if not remote_config["push_compatible"]:
                raise PreparationError(
                    "Selected remote has mirror or push-option side effects configured"
                )
            remote_urls = {
                "fetch": remote_config["urls"],
                "push": remote_config["push_urls"],
            }
            remote_configuration_sha256 = remote_config["configuration_sha256"]
            # This is an explicit proposal request; ordinary inspection never contacts remotes.
            try:
                remote_initial_sha = self.git.remote_state(root, remote, target_branch, push=True)
            except GitOperationError as exc:
                raise PreparationError("Selected remote state could not be read") from exc

        preparation_id = str(uuid4())
        worktree_root = Path(settings["worktree_root"]).resolve(strict=False)
        try:
            worktree_root.relative_to(root)
        except ValueError:
            pass
        else:
            raise PreparationError("Managed worktree storage must be outside the project checkout")
        worktree_path = _managed_worktree_destination(
            worktree_root,
            project_id,
            preparation_id,
            create_parent=False,
        )

        commands = [
            {
                "id": command["id"],
                "cwd": command["cwd"],
                "command": command["command"],
                "required": command["required"],
                "timeout_seconds": command["timeout_seconds"],
            }
            for milestone in plan.manifest["milestones"]
            for command in milestone.get("validation", {}).get("commands", [])
        ]
        proposal = {
            "preparation_id": preparation_id,
            "project_id": record.project_id,
            "project_root": str(record.checkout_root),
            "plan_snapshot_id": plan_record["id"],
            "plan_schema_version": plan_record["schema_version"],
            "plan_hash": plan_record["plan_hash"],
            "base_ref": resolved_ref,
            "base_sha": base_sha,
            "branch_mode": branch_mode,
            "target_branch": target_branch,
            "remote": remote,
            "remote_urls": remote_urls,
            "remote_configuration_sha256": remote_configuration_sha256,
            "remote_initial_sha": remote_initial_sha,
            "worktree_path": str(worktree_path),
            "permissions": {
                "workspace_write": str(worktree_path),
                "network": "disabled for plan commands unless separately authorized later",
                "commit": "explicit operation only",
                "push": "explicit operation only",
                "merge": "prohibited",
                "plan_commands_execute_during_preparation": False,
            },
            "model": plan.manifest["defaults"]["model"],
            "reasoning": plan.manifest["defaults"]["reasoning"],
            "validation_commands": commands,
            "commit_per_milestone_proposed": plan.manifest["git"]["commit_per_milestone"],
            "auto_push_proposed": plan.manifest["git"]["auto_push"],
            "effective_auto_push": False,
            "effective_auto_merge": False,
            "created_at": _now(),
        }
        digest = _canonical_digest(proposal)
        entry = {
            "id": preparation_id,
            "project_id": record.project_id,
            "state": "awaiting_authorization",
            "proposal": proposal,
            "authorization_digest": digest,
            "authorization": None,
            "worktree_path": None,
            "worktree_sha": None,
            "last_error": None,
            "created_at": proposal["created_at"],
            "updated_at": proposal["created_at"],
        }
        with self._lock:
            self.operations.append_preparation(entry)
            self.operations.append_event(
                new_event(
                    preparation_id,
                    "preparation.proposed",
                    "awaiting_authorization",
                    branch=target_branch,
                    sha=base_sha,
                )
            )
        return {**proposal, "authorization_digest": digest, "state": entry["state"]}

    def authorize(self, preparation_id: str, digest: str) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise PreparationError("Preparation authorization token is invalid")
        with self._lock:
            entry = self._preparation(preparation_id)
            if entry["state"] != "awaiting_authorization":
                raise PreparationError("Preparation is not awaiting authorization")
            if not hmac.compare_digest(entry["authorization_digest"], digest):
                raise PreparationError("Preparation authorization does not match its proposal")
            now = _now()
            entry["state"] = "authorized"
            entry["authorization"] = {"digest": digest, "authorized_at": now}
            entry["updated_at"] = now
            self.operations.replace_preparation(entry)
            self.operations.append_event(
                new_event(
                    preparation_id,
                    "preparation.authorized",
                    "authorized",
                    branch=entry["proposal"]["target_branch"],
                    sha=entry["proposal"]["base_sha"],
                )
            )
        return self.get_preparation(preparation_id)

    def create_worktree(self, preparation_id: str) -> dict[str, Any]:
        with self._lock, self.settings.policy_guard():
            entry = self._preparation(preparation_id)
            if entry["state"] != "authorized" or entry["authorization"] is None:
                raise PreparationError("Only an authorized preparation can create a worktree")
            proposal = entry["proposal"]
            try:
                _record, identity = self._identity(proposal["project_id"])
                self._verify_proposal_identity(proposal, identity)
                plan_record, _plan = self._plan(
                    proposal["project_id"], proposal["plan_snapshot_id"]
                )
                if plan_record["plan_hash"] != proposal["plan_hash"]:
                    raise PreparationError("Authorized plan snapshot changed")
                resolved_ref, base_sha = self.git.resolve_base(
                    identity.checkout_root,
                    proposal["base_ref"],
                )
                if resolved_ref != proposal["base_ref"] or base_sha != proposal["base_sha"]:
                    raise PreparationError(
                        "Authorized base reference changed; create a new proposal"
                    )
                state = self.git.inspect(identity)
                branch = proposal["target_branch"]
                self._assert_branch_unprotected(branch, self.settings.get())
                occupied = {
                    item["branch"] for item in state["worktrees"] if item["branch"] is not None
                }
                if branch in occupied:
                    raise PreparationError("Authorized target branch is now occupied")
                if proposal["branch_mode"] == "new" and branch in state["local_branches"]:
                    raise PreparationError("Authorized new branch now exists")
                if proposal["branch_mode"] == "continue" and branch not in state["local_branches"]:
                    raise PreparationError("Authorized continuation branch disappeared")
                if proposal["remote"] is not None:
                    current_config = next(
                        (item for item in state["remotes"] if item["name"] == proposal["remote"]),
                        None,
                    )
                    current_remote_urls = (
                        {
                            "fetch": current_config["urls"],
                            "push": current_config["push_urls"],
                        }
                        if current_config is not None
                        else None
                    )
                    if current_remote_urls != proposal["remote_urls"]:
                        raise PreparationError(
                            "Selected remote identity changed after authorization"
                        )
                    if (
                        current_config is None
                        or current_config["configuration_sha256"]
                        != proposal["remote_configuration_sha256"]
                    ):
                        raise PreparationError(
                            "Selected remote configuration changed after authorization"
                        )
                    if not current_config["push_compatible"]:
                        raise PreparationError(
                            "Selected remote has unsupported push side effects configured"
                        )
                    actual_remote = self.git.remote_state(
                        identity.checkout_root,
                        proposal["remote"],
                        branch,
                        push=True,
                    )
                    if actual_remote != proposal["remote_initial_sha"]:
                        raise PreparationError("Remote branch changed after authorization")
                path = Path(proposal["worktree_path"])
                expected_path = _managed_worktree_destination(
                    Path(self.settings.get()["worktree_root"]),
                    proposal["project_id"],
                    preparation_id,
                    create_parent=True,
                )
                if path != expected_path:
                    raise PreparationError("Authorized worktree destination is no longer available")
                self.git.add_worktree(
                    identity,
                    path,
                    branch=branch,
                    base_sha=base_sha,
                    create_branch=proposal["branch_mode"] == "new",
                )
                actual_identity = self.git.inspect_repository(path)
                if actual_identity.common_git_dir != identity.common_git_dir:
                    raise PreparationError(
                        "Created worktree does not belong to the selected repository"
                    )
                info = self.git.inspect(actual_identity)
                if info["current_branch"] != branch or info["head_sha"] != base_sha:
                    raise PreparationError("Created worktree did not match the authorized base")
                entry["state"] = "worktree_ready"
                entry["worktree_path"] = str(path)
                entry["worktree_sha"] = base_sha
                entry["last_error"] = None
                entry["updated_at"] = _now()
                self.operations.replace_preparation(entry)
                self.operations.append_event(
                    new_event(
                        preparation_id, "worktree.created", "success", branch=branch, sha=base_sha
                    )
                )
            except (GitOperationError, ProjectError, OSError, PreparationError) as exc:
                entry["state"] = (
                    "worktree_failed" if Path(proposal["worktree_path"]).exists() else "stale"
                )
                entry["worktree_path"] = (
                    proposal["worktree_path"] if Path(proposal["worktree_path"]).exists() else None
                )
                entry["last_error"] = str(exc)[:500]
                entry["updated_at"] = _now()
                self.operations.replace_preparation(entry)
                self.operations.append_event(
                    new_event(
                        preparation_id,
                        "worktree.create",
                        "failed",
                        branch=proposal["target_branch"],
                        sha=proposal["base_sha"],
                    )
                )
                if isinstance(exc, PreparationError):
                    raise
                raise PreparationError("Authorized worktree could not be created") from exc
        return self.get_preparation(preparation_id)

    def get_preparation(self, preparation_id: str) -> dict[str, Any]:
        entry = self._preparation(preparation_id)
        recoveries = [
            item
            for item in self.operations.read()["recoveries"]
            if item["preparation_id"] == preparation_id
        ]
        return {
            "id": entry["id"],
            "project_id": entry["project_id"],
            "state": entry["state"],
            "proposal": entry["proposal"],
            "authorization_digest": entry["authorization_digest"],
            "authorization": entry["authorization"],
            "worktree_path": entry["worktree_path"],
            "worktree_sha": entry["worktree_sha"],
            "last_error": entry["last_error"],
            "recoveries": recoveries,
            "recovery_required": any(
                item.get("recovery_required", item["state"] in {"abort_failed", "ambiguous"})
                for item in recoveries
            ),
            "created_at": entry["created_at"],
            "updated_at": entry["updated_at"],
        }

    def list_preparations(self, project_id: str | None = None) -> list[dict[str, Any]]:
        records = self.operations.read()["preparations"]
        if project_id is not None:
            records = [item for item in records if item["project_id"] == project_id]
        return [self.get_preparation(item["id"]) for item in records]

    def git_review(self, preparation_id: str) -> dict[str, Any]:
        entry, identity = self._managed_worktree(preparation_id, allow_recovery_required=True)
        return {
            "preparation_id": preparation_id,
            "git": self.git.inspect(identity),
            "diff": {
                "unstaged": self.git.diff(identity),
                "staged": self.git.diff(identity, staged=True),
            },
            "authorization_digest": entry["authorization_digest"],
        }

    def checkpoint_preview(
        self, preparation_id: str, files: list[str], message: str
    ) -> dict[str, Any]:
        with self._lock:
            entry, identity = self._managed_worktree(preparation_id)
            normalized = [_safe_changed_path(path) for path in files]
            if not normalized or len(normalized) > 256 or len(set(normalized)) != len(normalized):
                raise PreparationError("Checkpoint file selection is empty or duplicated")
            if (
                not message.strip()
                or message != message.strip()
                or len(message) > 512
                or "\x00" in message
            ):
                raise PreparationError("Checkpoint message is invalid")
            status = self.git.inspect(identity)["working_tree"]["changes"]
            if any(item["index_status"] not in {" ", "?"} for item in status):
                raise PreparationError("Checkpoint cannot include pre-staged changes")
            changed = {item["path"] for item in status if item["worktree_status"] != " "}
            if not set(normalized).issubset(changed):
                raise PreparationError("Checkpoint selection includes an unchanged or staged path")
            if any(_is_sensitive(path) for path in normalized):
                raise PreparationError("Checkpoint selection includes a protected sensitive path")
            self._assert_branch_unprotected(entry["proposal"]["target_branch"], self.settings.get())
            head = self._head(identity.checkout_root)[1]
            if head != entry["worktree_sha"]:
                raise PreparationError("Managed worktree HEAD is not a recorded checkpoint")
            fingerprints = [
                _file_fingerprint(identity.checkout_root, path, self.git, head)
                for path in sorted(normalized)
            ]
            try:
                expected_tree_sha = self.git.checkpoint_tree_preview(
                    identity.checkout_root, sorted(normalized), expected_head_sha=head
                )
            except GitOperationError as exc:
                raise PreparationError("Checkpoint Git tree could not be previewed safely") from exc
            body = {
                "preparation_id": preparation_id,
                "project_id": entry["project_id"],
                "branch": entry["proposal"]["target_branch"],
                "head_sha": head,
                "files": fingerprints,
                "tree_sha": expected_tree_sha,
                "message": message,
            }
            return {**body, "authorization_digest": _canonical_digest(body)}

    def create_checkpoint(
        self,
        preparation_id: str,
        *,
        files: list[str],
        message: str,
        authorization_digest: str,
        intent_identity: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock, self.settings.policy_guard():
            current = self.checkpoint_preview(preparation_id, files, message)
            if not hmac.compare_digest(current["authorization_digest"], authorization_digest):
                raise PreparationError("Checkpoint state changed after its preview")
            entry, identity = self._managed_worktree(preparation_id)
            if intent_identity is not None:
                required = {
                    "operation_id",
                    "execution_id",
                    "milestone_id",
                    "project_id",
                    "plan_hash",
                    "preparation_id",
                    "branch",
                    "parent_sha",
                    "tree_sha",
                    "message",
                    "authorization_digest",
                    "files",
                }
                if (
                    set(intent_identity) != required
                    or intent_identity["project_id"] != entry["project_id"]
                    or intent_identity["preparation_id"] != preparation_id
                    or intent_identity["branch"] != entry["proposal"]["target_branch"]
                    or intent_identity["parent_sha"] != current["head_sha"]
                    or intent_identity["tree_sha"] != current["tree_sha"]
                    or intent_identity["message"] != message
                    or intent_identity["authorization_digest"] != authorization_digest
                    or intent_identity["files"] != sorted(files)
                ):
                    raise PreparationError("Checkpoint intent identity differs from its preview")
            try:
                sha = self.git.stage_and_commit(
                    identity.checkout_root,
                    sorted(files),
                    message,
                    expected_head_sha=current["head_sha"],
                    expected_tree_sha=current["tree_sha"],
                )
            except GitOperationError as exc:
                self.operations.append_event(
                    new_event(
                        preparation_id,
                        "checkpoint.create",
                        "outcome_requires_reconciliation",
                        branch=entry["proposal"]["target_branch"],
                        sha=current["head_sha"],
                    )
                )
                raise PreparationError(
                    "Checkpoint outcome requires worktree inspection; it was not repeated"
                ) from exc
            checkpoint = {
                "id": str(uuid4()),
                "project_id": entry["project_id"],
                "preparation_id": preparation_id,
                "files": sorted(files),
                "message": message,
                "commit_sha": sha,
                "tree_sha": current["tree_sha"],
                "created_at": _now(),
            }
            if intent_identity is not None:
                checkpoint["intent_identity"] = deepcopy(intent_identity)
            try:
                self.operations.append_checkpoint(checkpoint)
                entry["worktree_sha"] = sha
                entry["state"] = "worktree_ready"
                entry["updated_at"] = _now()
                self.operations.replace_preparation(entry)
                self.operations.append_event(
                    new_event(
                        preparation_id,
                        "checkpoint.created",
                        "success",
                        branch=entry["proposal"]["target_branch"],
                        sha=sha,
                    )
                )
            except Exception as exc:
                raise PreparationError(
                    "Checkpoint commit exists but its operation record requires reconciliation"
                ) from exc
            return checkpoint

    def reconcile_checkpoint_intent(
        self,
        preparation_id: str,
        intent_identity: dict[str, Any],
        commit_sha: str,
    ) -> dict[str, Any]:
        """Register a checkpoint only when its durable intent identifies the exact Git effect."""
        with self._lock, self.settings.policy_guard():
            entry, identity = self._managed_worktree(preparation_id)
            expected_keys = {
                "operation_id",
                "execution_id",
                "milestone_id",
                "project_id",
                "plan_hash",
                "preparation_id",
                "branch",
                "parent_sha",
                "tree_sha",
                "message",
                "authorization_digest",
                "files",
            }
            if (
                set(intent_identity) != expected_keys
                or intent_identity["preparation_id"] != preparation_id
                or intent_identity["project_id"] != entry["project_id"]
                or intent_identity["plan_hash"] != entry["proposal"]["plan_hash"]
                or intent_identity["branch"] != entry["proposal"]["target_branch"]
            ):
                raise PreparationError("Checkpoint reconciliation identity is not authorized")
            info = self.git.inspect(identity)
            if (
                info["current_branch"] != intent_identity["branch"]
                or info["head_sha"] != commit_sha
                or not info["working_tree"]["clean"]
            ):
                raise PreparationError("Checkpoint effect is not the exact clean branch head")
            commit = self.git.commit_identity(identity.checkout_root, commit_sha)
            if (
                commit["parents"] != [intent_identity["parent_sha"]]
                or commit["tree_sha"] != intent_identity["tree_sha"]
                or commit["message"] != intent_identity["message"]
                or commit["files"] != intent_identity["files"]
            ):
                raise PreparationError("Git commit does not match the persisted checkpoint intent")
            operations = self.operations.read()
            existing = [
                item
                for item in operations["checkpoints"]
                if item.get("intent_identity", {}).get("operation_id")
                == intent_identity["operation_id"]
            ]
            if len(existing) > 1:
                raise PreparationError("Checkpoint operation identity is ambiguous")
            if existing:
                if (
                    existing[0].get("intent_identity") != intent_identity
                    or existing[0]["commit_sha"] != commit_sha
                ):
                    raise PreparationError("Registered checkpoint differs from its intent")
                checkpoint = existing[0]
            else:
                checkpoint = {
                    "id": str(uuid4()),
                    "project_id": entry["project_id"],
                    "preparation_id": preparation_id,
                    "files": list(intent_identity["files"]),
                    "message": intent_identity["message"],
                    "commit_sha": commit_sha,
                    "tree_sha": intent_identity["tree_sha"],
                    "intent_identity": deepcopy(intent_identity),
                    "created_at": _now(),
                }
                self.operations.append_checkpoint(checkpoint)
            if entry["worktree_sha"] != commit_sha:
                entry["worktree_sha"] = commit_sha
                entry["state"] = "worktree_ready"
                entry["last_error"] = None
                entry["updated_at"] = _now()
                self.operations.replace_preparation(entry)
            return checkpoint

    def push_preview(self, preparation_id: str) -> dict[str, Any]:
        with self._lock:
            entry, identity = self._managed_worktree(preparation_id)
            proposal = entry["proposal"]
            remote = proposal["remote"]
            if remote is None:
                raise PreparationError("No remote was selected for this preparation")
            self._assert_branch_unprotected(proposal["target_branch"], self.settings.get())
            info = self.git.inspect(identity)
            if info["current_branch"] != proposal["target_branch"]:
                raise PreparationError("Managed worktree is no longer on its authorized branch")
            if not info["working_tree"]["clean"]:
                raise PreparationError("Push preview requires a clean managed worktree")
            head = info["head_sha"]
            if head != entry["worktree_sha"]:
                raise PreparationError("Managed worktree HEAD is not a recorded checkpoint")
            try:
                allowed_trees = {
                    proposal["base_sha"]: self.git.tree_sha(
                        identity.checkout_root, proposal["base_sha"]
                    )
                }
                operations = self.operations.read()
                for checkpoint in operations["checkpoints"]:
                    if checkpoint["preparation_id"] == preparation_id and checkpoint.get(
                        "tree_sha"
                    ):
                        actual_tree = self.git.tree_sha(
                            identity.checkout_root, checkpoint["commit_sha"]
                        )
                        if actual_tree == checkpoint["tree_sha"]:
                            allowed_trees[checkpoint["commit_sha"]] = actual_tree
                for recovery in operations["recoveries"]:
                    if (
                        recovery["preparation_id"] == preparation_id
                        and recovery["kind"] == "revert"
                        and recovery["state"] == "completed"
                        and recovery.get("result_sha")
                        and recovery.get("result_tree_sha")
                    ):
                        actual_tree = self.git.tree_sha(
                            identity.checkout_root, recovery["result_sha"]
                        )
                        if actual_tree == recovery["result_tree_sha"]:
                            allowed_trees[recovery["result_sha"]] = actual_tree
                head_tree = (
                    self.git.tree_sha(identity.checkout_root, head)
                    if head in allowed_trees
                    else None
                )
            except GitOperationError as exc:
                raise PreparationError("Recorded Git result could not be reconciled") from exc
            if head not in allowed_trees or head_tree != allowed_trees[head]:
                raise PreparationError(
                    "Managed HEAD is not the authorized base or a registered Agent Studio result"
                )
            remote_sha = self.git.remote_state(
                identity.checkout_root,
                remote,
                proposal["target_branch"],
                push=True,
            )
            self._assert_push_fast_forward(identity.checkout_root, remote_sha, head)
            remote_config = next(item for item in info["remotes"] if item["name"] == remote)
            if not remote_config["push_compatible"]:
                raise PreparationError(
                    "Selected remote has mirror or push-option side effects configured"
                )
            remote_urls = {
                "fetch": remote_config["urls"],
                "push": remote_config["push_urls"],
            }
            if remote_urls != proposal["remote_urls"]:
                raise PreparationError("Selected remote identity changed after authorization")
            if remote_config["configuration_sha256"] != proposal["remote_configuration_sha256"]:
                raise PreparationError("Selected remote configuration changed after authorization")
            body = {
                "preparation_id": preparation_id,
                "project_id": entry["project_id"],
                "remote": remote,
                "remote_urls": remote_urls,
                "remote_configuration_sha256": remote_config["configuration_sha256"],
                "branch": proposal["target_branch"],
                "local_sha": head,
                "remote_sha": remote_sha,
            }
            return {**body, "authorization_digest": _canonical_digest(body)}

    def push(self, preparation_id: str, authorization_digest: str) -> dict[str, Any]:
        with self._lock, self.settings.policy_guard():
            preview = self.push_preview(preparation_id)
            if not hmac.compare_digest(preview["authorization_digest"], authorization_digest):
                raise PreparationError("Push state changed after its preview")
            entry, identity = self._managed_worktree(preparation_id)
            proposal = entry["proposal"]
            try:
                actual = self.git.push_normal(
                    identity.checkout_root,
                    proposal["remote"],
                    proposal["target_branch"],
                    preview["local_sha"],
                    expected_remote_sha=preview["remote_sha"],
                    expected_configuration_sha256=preview["remote_configuration_sha256"],
                )
            except GitOperationError as exc:
                entry["state"] = "push_diverged"
                entry["last_error"] = "Remote push was rejected or could not be verified"
                entry["updated_at"] = _now()
                self.operations.replace_preparation(entry)
                self.operations.append_event(
                    new_event(
                        preparation_id,
                        "push",
                        "rejected",
                        branch=proposal["target_branch"],
                        sha=preview["local_sha"],
                    )
                )
                raise PreparationError("Normal push was rejected or could not be verified") from exc
            entry["state"] = "pushed"
            entry["last_error"] = None
            entry["updated_at"] = _now()
            self.operations.replace_preparation(entry)
            self.operations.append_event(
                new_event(
                    preparation_id, "push", "verified", branch=proposal["target_branch"], sha=actual
                )
            )
            return {
                "preparation_id": preparation_id,
                "remote": proposal["remote"],
                "branch": proposal["target_branch"],
                "sha": actual,
            }

    def verify_push_intent(self, preparation_id: str, identity_record: dict[str, Any]) -> None:
        """Revalidate the exact push preview authorization after an ambiguous push."""
        with self._lock, self.settings.policy_guard():
            entry, identity = self._managed_worktree(preparation_id)
            required = {
                "operation_id",
                "execution_id",
                "milestone_id",
                "project_id",
                "plan_hash",
                "preparation_id",
                "branch",
                "remote",
                "remote_urls",
                "remote_configuration_sha256",
                "local_sha",
                "prior_remote_sha",
                "authorization_digest",
                "parent_sha",
                "tree_sha",
                "message",
                "files",
            }
            proposal = entry["proposal"]
            if (
                not isinstance(identity_record, dict)
                or set(identity_record) != required
                or identity_record["preparation_id"] != preparation_id
                or identity_record["project_id"] != entry["project_id"]
                or identity_record["plan_hash"] != proposal["plan_hash"]
                or identity_record["branch"] != proposal["target_branch"]
                or identity_record["remote"] != proposal["remote"]
                or not re.fullmatch(r"[0-9a-f]{64}", str(identity_record["authorization_digest"]))
            ):
                raise PreparationError("Push intent identity is not authorized")
            info = self.git.inspect(identity)
            if (
                info["current_branch"] != identity_record["branch"]
                or info["head_sha"] != identity_record["local_sha"]
                or not info["working_tree"]["clean"]
            ):
                raise PreparationError("Push intent is not the exact clean branch head")
            remote_config = next(
                (item for item in info["remotes"] if item.get("name") == identity_record["remote"]),
                None,
            )
            current_urls = (
                {
                    "fetch": remote_config["urls"],
                    "push": remote_config["push_urls"],
                }
                if remote_config is not None
                else None
            )
            if (
                remote_config is None
                or not remote_config.get("push_compatible")
                or current_urls != identity_record["remote_urls"]
                or remote_config.get("configuration_sha256")
                != identity_record["remote_configuration_sha256"]
                or current_urls != proposal["remote_urls"]
                or remote_config.get("configuration_sha256")
                != proposal["remote_configuration_sha256"]
            ):
                raise PreparationError("Push remote identity changed after authorization")
            commit = self.git.commit_identity(identity.checkout_root, identity_record["local_sha"])
            if (
                commit["parents"] != [identity_record["parent_sha"]]
                or commit["tree_sha"] != identity_record["tree_sha"]
                or commit["message"] != identity_record["message"]
                or commit["files"] != identity_record["files"]
            ):
                raise PreparationError("Push commit differs from the persisted intent")
            prior_remote_sha = identity_record["prior_remote_sha"]
            if prior_remote_sha is not None and (
                not isinstance(prior_remote_sha, str)
                or not self.git.is_ancestor(
                    identity.checkout_root, prior_remote_sha, identity_record["local_sha"]
                )
            ):
                raise PreparationError("Push intent is no longer a safe fast-forward")
            digest_body = {
                "preparation_id": preparation_id,
                "project_id": entry["project_id"],
                "remote": proposal["remote"],
                "remote_urls": current_urls,
                "remote_configuration_sha256": remote_config["configuration_sha256"],
                "branch": proposal["target_branch"],
                "local_sha": identity_record["local_sha"],
                "remote_sha": prior_remote_sha,
            }
            if not hmac.compare_digest(
                _canonical_digest(digest_body), identity_record["authorization_digest"]
            ):
                raise PreparationError("Push authorization digest does not match its saved preview")

    def recover_new_branch(
        self, preparation_id: str, *, branch: str, source_sha: str
    ) -> dict[str, Any]:
        with self._lock, self.settings.policy_guard():
            entry = self._preparation(preparation_id)
            proposal = entry["proposal"]
            _record, identity = self._identity(entry["project_id"])
            branch = self.git.validate_branch_name(identity.checkout_root, branch)
            settings = self.settings.get()
            self._assert_branch_unprotected(branch, settings)
            info = self.git.inspect(identity)
            if branch in info["local_branches"] or branch in {
                item["branch"] for item in info["worktrees"]
            }:
                raise PreparationError("Recovery branch already exists or is occupied")
            allowed_shas = {proposal["base_sha"], entry["worktree_sha"]}
            for item in self.operations.read()["checkpoints"]:
                if item["preparation_id"] == preparation_id:
                    allowed_shas.add(item["commit_sha"])
            if source_sha not in allowed_shas:
                raise PreparationError("Recovery SHA is not recorded for this preparation")
            resolved_ref, resolved_sha = self.git.resolve_base(identity.checkout_root, source_sha)
            if resolved_sha != source_sha:
                raise PreparationError("Recovery SHA is not a recorded commit")
            recovery_id = str(uuid4())
            root = Path(settings["worktree_root"]).resolve(strict=False)
            path = _managed_worktree_destination(
                root,
                entry["project_id"],
                f"recovery-{recovery_id}",
                create_parent=True,
            )
            try:
                self.git.create_recovery_worktree(identity, path, branch=branch, sha=resolved_sha)
                worktree = self.git.inspect_repository(path)
                if worktree.common_git_dir != identity.common_git_dir:
                    raise PreparationError("Recovery worktree belongs to another repository")
            except (GitOperationError, OSError, PreparationError) as exc:
                self.operations.append_recovery(
                    {
                        "id": recovery_id,
                        "project_id": entry["project_id"],
                        "preparation_id": preparation_id,
                        "kind": "new_branch",
                        "branch": branch,
                        "sha": resolved_sha,
                        "worktree_path": str(path) if path.exists() else "unavailable",
                        "result_sha": None,
                        "result_tree_sha": None,
                        "state": "failed",
                        "recovery_required": False,
                        "created_at": _now(),
                    }
                )
                if isinstance(exc, PreparationError):
                    raise
                raise PreparationError("Recovery worktree could not be created") from exc
            result = {
                "id": recovery_id,
                "project_id": entry["project_id"],
                "preparation_id": preparation_id,
                "kind": "new_branch",
                "branch": branch,
                "sha": resolved_sha,
                "worktree_path": str(path),
                "result_sha": resolved_sha,
                "result_tree_sha": self.git.tree_sha(identity.checkout_root, resolved_sha),
                "state": "created",
                "recovery_required": False,
                "created_at": _now(),
            }
            self.operations.append_recovery(result)
            self.operations.append_event(
                new_event(
                    recovery_id, "recovery.new_branch", "success", branch=branch, sha=resolved_sha
                )
            )
            return result

    def recover_revert(self, preparation_id: str, commit_sha: str) -> dict[str, Any]:
        with self._lock, self.settings.policy_guard():
            entry, identity = self._managed_worktree(preparation_id)
            known = {
                item["commit_sha"]
                for item in self.operations.read()["checkpoints"]
                if item["preparation_id"] == preparation_id
            }
            if commit_sha not in known:
                raise PreparationError(
                    "Only a checkpoint recorded for this preparation can be reverted"
                )
            self._assert_branch_unprotected(entry["proposal"]["target_branch"], self.settings.get())
            _ref, resolved_sha = self.git.resolve_base(identity.checkout_root, commit_sha)
            if resolved_sha != commit_sha:
                raise PreparationError("Recovery commit is invalid")
            self._assert_branch_unprotected(entry["proposal"]["target_branch"], self.settings.get())
            recovery_id = str(uuid4())
            recovery_required = False
            try:
                result_sha = self.git.revert(identity.checkout_root, commit_sha)
                state = "completed"
                outcome = "success"
            except GitRevertError as exc:
                result_sha = None
                state = exc.outcome
                outcome = state
                recovery_required = exc.recovery_required
            result = {
                "id": recovery_id,
                "project_id": entry["project_id"],
                "preparation_id": preparation_id,
                "kind": "revert",
                "branch": entry["proposal"]["target_branch"],
                "sha": commit_sha,
                "worktree_path": str(identity.checkout_root),
                "result_sha": result_sha,
                "result_tree_sha": (
                    self.git.tree_sha(identity.checkout_root, result_sha)
                    if result_sha is not None
                    else None
                ),
                "state": state,
                "recovery_required": recovery_required,
                "created_at": _now(),
            }
            self.operations.append_recovery(result)
            self.operations.append_event(
                new_event(
                    recovery_id,
                    "recovery.revert",
                    outcome,
                    branch=result["branch"],
                    sha=result_sha or commit_sha,
                )
            )
            if result_sha is not None:
                entry["worktree_sha"] = result_sha
                entry["updated_at"] = _now()
                self.operations.replace_preparation(entry)
                return result
            raise PreparationError(
                f"Revert outcome is {state}; recovery_required={result['recovery_required']}",
                outcome=state,
                recovery_required=result["recovery_required"],
            )

    def _identity(self, project_id: str) -> tuple[Any, RepositoryIdentity]:
        try:
            return self.projects.identity(project_id)
        except ProjectError as exc:
            raise PreparationError("Selected project is unavailable") from exc

    def _plan(self, project_id: str, snapshot_id: str) -> tuple[dict[str, Any], ValidatedPlan]:
        try:
            return self.plans.verify(project_id, snapshot_id)
        except Exception as exc:
            raise PreparationError("Selected plan is unavailable or has changed") from exc

    def _verify_proposal_identity(
        self, proposal: dict[str, Any], identity: RepositoryIdentity
    ) -> None:
        if str(identity.checkout_root) != proposal["project_root"]:
            raise PreparationError("Selected project identity changed")

    def _preparation(self, preparation_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-f-]{36}", preparation_id):
            raise PreparationError("Preparation identifier is invalid")
        entry = next(
            (
                item
                for item in self.operations.read()["preparations"]
                if item["id"] == preparation_id
            ),
            None,
        )
        if entry is None:
            raise PreparationError("Preparation is not registered")
        return entry

    def _managed_worktree(
        self, preparation_id: str, *, allow_recovery_required: bool = False
    ) -> tuple[dict[str, Any], RepositoryIdentity]:
        entry = self._preparation(preparation_id)
        if (
            entry["state"] not in {"worktree_ready", "pushed", "push_diverged"}
            or not entry["worktree_path"]
        ):
            raise PreparationError("Preparation has no active managed worktree")
        if not allow_recovery_required and any(
            item["preparation_id"] == preparation_id
            and item["state"] in {"abort_failed", "ambiguous"}
            and item.get("recovery_required", True)
            for item in self.operations.read()["recoveries"]
        ):
            raise PreparationError("Managed worktree requires recovery before further mutation")
        _project, selected_identity = self._identity(entry["project_id"])
        try:
            identity = self.git.inspect_repository(entry["worktree_path"])
        except GitOperationError as exc:
            raise PreparationError("Managed worktree is unavailable") from exc
        if identity.common_git_dir != selected_identity.common_git_dir:
            raise PreparationError("Managed worktree identity no longer matches the project")
        info = self.git.inspect(identity)
        if info["current_branch"] != entry["proposal"]["target_branch"]:
            raise PreparationError("Managed worktree branch no longer matches its preparation")
        return entry, identity

    def _head(self, root: Path) -> tuple[str | None, str]:
        info = self.git.inspect_repository(root)
        inspected = self.git.inspect(info)
        return inspected["current_branch"], inspected["head_sha"]

    def _assert_push_fast_forward(self, root: Path, remote_sha: str | None, local_sha: str) -> None:
        if remote_sha is None:
            return
        object_check = self.git.runner.run(
            root, "cat-file", "-e", f"{remote_sha}^{{commit}}", check=False
        )
        if object_check.returncode != 0:
            raise PreparationError(
                "Remote tip is unknown locally; fetch must be a separate authorized action"
            )
        ancestry = self.git.runner.run(
            root,
            "merge-base",
            "--is-ancestor",
            remote_sha,
            local_sha,
            check=False,
        )
        if ancestry.returncode != 0:
            raise PreparationError(
                "Remote branch is not an ancestor of the authorized local commit"
            )

    @staticmethod
    def _assert_branch_unprotected(branch: str, settings: dict[str, Any]) -> None:
        protected = {"main", "master"}
        protected.update(item.casefold() for item in settings["protected_branches"])
        if branch.casefold() in protected:
            raise PreparationError("Protected branches cannot be modified by this operation")


def _canonical_digest(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _safe_changed_path(value: str) -> str:
    if (
        not value
        or value != value.strip()
        or value.startswith(("/", "\\"))
        or "\\" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise PreparationError("Checkpoint path is invalid")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", "..", ".git"} for part in path.parts)
    ):
        raise PreparationError("Checkpoint path is invalid")
    return path.as_posix()


def _managed_worktree_destination(
    root: Path,
    project_id: str,
    operation_id: str,
    *,
    create_parent: bool,
) -> Path:
    try:
        root_path = root.expanduser().resolve(strict=False)
        project_path = root_path / project_id
        if project_path.exists() or project_path.is_symlink():
            info = project_path.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise PreparationError("Managed worktree parent is not a regular directory")
        elif create_parent:
            root_path.mkdir(parents=True, exist_ok=True, mode=0o700)
            project_path.mkdir(mode=0o700)
        destination = project_path / operation_id
        if destination.exists() or destination.is_symlink():
            raise PreparationError("Managed worktree destination already exists")
        return destination
    except OSError as exc:
        raise PreparationError("Managed worktree storage is unavailable") from exc


def _is_sensitive(path: str) -> bool:
    value = PurePosixPath(path)
    if any(part.casefold() in SENSITIVE_PATH_PARTS for part in value.parts):
        return True
    name = value.name.casefold()
    return (
        name.startswith(".env")
        or name in {"id_rsa", "id_ed25519", "credentials.json", "token.json"}
        or value.suffix.casefold() in SENSITIVE_SUFFIXES
    )


def _file_fingerprint(root: Path, relative: str, git: GitService, head_sha: str) -> dict[str, Any]:
    path = root.joinpath(*PurePosixPath(relative).parts)
    try:
        current = root
        missing = False
        for part in PurePosixPath(relative).parts[:-1]:
            current = current / part
            try:
                parent_info = current.lstat()
            except FileNotFoundError:
                missing = True
                break
            if stat.S_ISLNK(parent_info.st_mode) or not stat.S_ISDIR(parent_info.st_mode):
                raise PreparationError("Checkpoint path traverses an unsafe directory")
        info: os.stat_result | None = None
        if not missing:
            try:
                info = path.lstat()
            except FileNotFoundError:
                missing = True
        if missing:
            try:
                entry = git.tracked_file_at(root, head_sha, relative)
                content = git.read_blob(root, entry["oid"])
            except GitOperationError as exc:
                raise PreparationError(
                    "Deleted checkpoint path is not a regular file tracked by the authorized HEAD"
                ) from exc
            _reject_sensitive_content(content)
            return {
                "path": relative,
                "kind": "deleted",
                "mode": entry["mode"],
                "git_blob": entry["oid"],
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        assert info is not None
        if stat.S_ISLNK(info.st_mode):
            raise PreparationError("Checkpoint cannot include a symbolic link")
        if not stat.S_ISREG(info.st_mode):
            raise PreparationError("Checkpoint path is not a regular file")
        if info.st_size > 50 * 1024 * 1024:
            raise PreparationError("Checkpoint file exceeds the supported size limit")
        digest = hashlib.sha256()
        carry = b""
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            opened_info = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened_info.st_mode) or (
                opened_info.st_dev,
                opened_info.st_ino,
            ) != (info.st_dev, info.st_ino):
                raise PreparationError("Checkpoint file changed during inspection")
            while chunk := stream.read(1024 * 1024):
                window = carry + chunk
                if any(pattern.search(window) for pattern in SECRET_PATTERNS):
                    raise PreparationError(
                        "Checkpoint content matches a sensitive credential pattern"
                    )
                carry = window[-256:]
                digest.update(chunk)
        return {
            "path": relative,
            "kind": "file",
            "mode": "100755" if info.st_mode & 0o111 else "100644",
            "sha256": digest.hexdigest(),
        }
    except OSError as exc:
        raise PreparationError("Checkpoint file could not be inspected") from exc


def _reject_sensitive_content(content: bytes) -> None:
    if any(pattern.search(content) for pattern in SECRET_PATTERNS):
        raise PreparationError("Checkpoint content matches a sensitive credential pattern")
