"""Durable, schema-checked preparation and checkpoint metadata."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from agent_studio.local_security import agent_data_dir
from agent_studio.storage import AtomicJsonStore

PREPARATION_STATES = {
    "awaiting_authorization",
    "authorized",
    "worktree_ready",
    "worktree_failed",
    "stale",
    "push_diverged",
    "pushed",
}
EFFORT_ORDER = {"low": 0, "medium": 1, "high": 2, "xhigh": 3}


def _validate_time(value: Any) -> None:
    if not isinstance(value, str):
        raise ValueError("timestamp missing")
    datetime.fromisoformat(value)


def _validate_id(value: Any) -> None:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("invalid id")


def validate_operations(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {
        "schema_version",
        "preparations",
        "checkpoints",
        "recoveries",
        "events",
    }:
        raise ValueError("invalid operation state keys")
    if value.get("schema_version") != 1:
        raise ValueError("unsupported operation state version")
    preparations = value.get("preparations")
    checkpoints = value.get("checkpoints")
    recoveries = value.get("recoveries")
    events = value.get("events")
    if any(
        not isinstance(items, list) for items in (preparations, checkpoints, recoveries, events)
    ):
        raise ValueError("operation state collections must be lists")

    ids: set[str] = set()
    preparation_projects: dict[str, str] = {}
    for item in preparations:
        if not isinstance(item, dict) or set(item) != {
            "id",
            "project_id",
            "state",
            "proposal",
            "authorization_digest",
            "authorization",
            "worktree_path",
            "worktree_sha",
            "last_error",
            "created_at",
            "updated_at",
        }:
            raise ValueError("invalid preparation record")
        _validate_id(item["id"])
        _validate_id(item["project_id"])
        if item["id"] in ids or item["state"] not in PREPARATION_STATES:
            raise ValueError("duplicate or invalid preparation")
        ids.add(item["id"])
        preparation_projects[item["id"]] = item["project_id"]
        if not isinstance(item["proposal"], dict) or not isinstance(
            item["authorization_digest"], str
        ):
            raise ValueError("invalid preparation proposal")
        _validate_proposal(item["proposal"], item["id"], item["project_id"])
        if not re.fullmatch(r"[0-9a-f]{64}", item["authorization_digest"]):
            raise ValueError("invalid authorization digest")
        if item["authorization"] is not None and not isinstance(item["authorization"], dict):
            raise ValueError("invalid authorization record")
        if item["authorization"] is not None:
            if set(item["authorization"]) != {"digest", "authorized_at"}:
                raise ValueError("invalid preparation authorization keys")
            if item["authorization"]["digest"] != item["authorization_digest"]:
                raise ValueError("authorization does not match the proposal")
            _validate_time(item["authorization"]["authorized_at"])
        if item["state"] == "awaiting_authorization" and item["authorization"] is not None:
            raise ValueError("unapproved preparation has authorization data")
        if (
            item["state"]
            in {
                "authorized",
                "worktree_ready",
                "worktree_failed",
                "push_diverged",
                "pushed",
            }
            and item["authorization"] is None
        ):
            raise ValueError("authorized preparation lost its authorization record")
        if item["worktree_path"] is not None and not isinstance(item["worktree_path"], str):
            raise ValueError("invalid worktree path")
        if item["worktree_path"] is not None and not Path(item["worktree_path"]).is_absolute():
            raise ValueError("worktree path must be absolute")
        if item["worktree_sha"] is not None and not re.fullmatch(
            r"[0-9a-f]{40,64}", str(item["worktree_sha"])
        ):
            raise ValueError("invalid worktree SHA")
        if item["last_error"] is not None and not isinstance(item["last_error"], str):
            raise ValueError("invalid operation error")
        _validate_time(item["created_at"])
        _validate_time(item["updated_at"])

    checkpoint_ids: set[str] = set()
    for item in checkpoints:
        checkpoint_keys = {
            "id",
            "project_id",
            "preparation_id",
            "files",
            "message",
            "commit_sha",
            "created_at",
        }
        if not isinstance(item, dict) or frozenset(item) not in {
            frozenset(checkpoint_keys),
            frozenset(checkpoint_keys | {"tree_sha"}),
            frozenset(checkpoint_keys | {"intent_identity"}),
            frozenset(checkpoint_keys | {"tree_sha", "intent_identity"}),
        }:
            raise ValueError("invalid checkpoint record")
        _validate_id(item["id"])
        _validate_id(item["project_id"])
        _validate_id(item["preparation_id"])
        if preparation_projects.get(item["preparation_id"]) != item["project_id"]:
            raise ValueError("checkpoint does not match a registered preparation")
        if item["id"] in checkpoint_ids:
            raise ValueError("duplicate checkpoint")
        checkpoint_ids.add(item["id"])
        if (
            not isinstance(item["files"], list)
            or any(
                not isinstance(path, str)
                or not path
                or Path(path).is_absolute()
                or ".." in Path(path).parts
                or ".git" in Path(path).parts
                for path in item["files"]
            )
            or not isinstance(item["message"], str)
            or not item["message"]
            or len(item["message"]) > 512
            or not re.fullmatch(r"[0-9a-f]{40,64}", str(item["commit_sha"]))
            or ("tree_sha" in item and not re.fullmatch(r"[0-9a-f]{40,64}", str(item["tree_sha"])))
        ):
            raise ValueError("invalid checkpoint contents")
        if len(set(item["files"])) != len(item["files"]):
            raise ValueError("duplicate checkpoint paths")
        intent = item.get("intent_identity")
        if intent is not None:
            intent_keys = {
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
            if not isinstance(intent, dict) or set(intent) != intent_keys:
                raise ValueError("checkpoint intent identity is invalid")
            for key in ("operation_id", "project_id", "preparation_id"):
                _validate_id(intent[key])
            for key in ("execution_id", "milestone_id"):
                if not isinstance(intent[key], str) or not re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", intent[key]
                ):
                    raise ValueError("checkpoint intent identity label is invalid")
            if (
                intent["project_id"] != item["project_id"]
                or intent["preparation_id"] != item["preparation_id"]
                or not re.fullmatch(r"[0-9a-f]{64}", str(intent["plan_hash"]))
                or not isinstance(intent["branch"], str)
                or not intent["branch"]
                or not re.fullmatch(r"[0-9a-f]{40,64}", str(intent["parent_sha"]))
                or not re.fullmatch(r"[0-9a-f]{40,64}", str(intent["tree_sha"]))
                or intent["tree_sha"] != item.get("tree_sha")
                or intent["message"] != item["message"]
                or not re.fullmatch(r"[0-9a-f]{64}", str(intent["authorization_digest"]))
                or intent["files"] != item["files"]
            ):
                raise ValueError("checkpoint intent identity does not match its commit record")
        _validate_time(item["created_at"])

    recovery_ids: set[str] = set()
    for item in recoveries:
        recovery_keys = {
            "id",
            "project_id",
            "preparation_id",
            "kind",
            "branch",
            "sha",
            "worktree_path",
            "result_sha",
            "state",
            "created_at",
        }
        optional_recovery_keys = {"result_tree_sha", "recovery_required"}
        if not isinstance(item, dict) or frozenset(item) not in {
            frozenset(recovery_keys),
            frozenset(recovery_keys | optional_recovery_keys),
        }:
            raise ValueError("invalid recovery record")
        _validate_id(item["id"])
        _validate_id(item["project_id"])
        _validate_id(item["preparation_id"])
        if preparation_projects.get(item["preparation_id"]) != item["project_id"]:
            raise ValueError("recovery does not match a registered preparation")
        if item["id"] in recovery_ids or item["kind"] not in {"new_branch", "revert"}:
            raise ValueError("duplicate or invalid recovery")
        recovery_ids.add(item["id"])
        if not all(
            isinstance(item[key], str) for key in ("branch", "sha", "worktree_path", "state")
        ):
            raise ValueError("invalid recovery fields")
        if item["state"] not in {
            "created",
            "completed",
            "conflict_aborted",
            "abort_failed",
            "ambiguous",
            "failed",
        }:
            raise ValueError("invalid recovery state")
        if "recovery_required" in item and not isinstance(item["recovery_required"], bool):
            raise ValueError("invalid recovery-required marker")
        if item["worktree_path"] != "unavailable" and not Path(item["worktree_path"]).is_absolute():
            raise ValueError("recovery worktree path must be absolute")
        if not re.fullmatch(r"[0-9a-f]{40,64}", item["sha"]):
            raise ValueError("invalid recovery source SHA")
        if item["result_sha"] is not None and not re.fullmatch(
            r"[0-9a-f]{40,64}", str(item["result_sha"])
        ):
            raise ValueError("invalid recovery result SHA")
        if (
            "result_tree_sha" in item
            and item["result_tree_sha"] is not None
            and not re.fullmatch(r"[0-9a-f]{40,64}", str(item["result_tree_sha"]))
        ):
            raise ValueError("invalid recovery result tree SHA")
        _validate_time(item["created_at"])

    if len(events) > 100_000:
        raise ValueError("operation event history exceeds the supported limit")
    for item in events:
        if not isinstance(item, dict) or set(item) != {
            "id",
            "entity_id",
            "action",
            "outcome",
            "timestamp",
            "branch",
            "sha",
        }:
            raise ValueError("invalid operation event")
        _validate_id(item["id"])
        if not all(isinstance(item[key], str) for key in ("entity_id", "action", "outcome")):
            raise ValueError("invalid operation event fields")
        if any(
            item[key] is not None and not isinstance(item[key], str) for key in ("branch", "sha")
        ):
            raise ValueError("invalid operation event metadata")
        _validate_time(item["timestamp"])
    return {
        "schema_version": 1,
        "preparations": list(preparations),
        "checkpoints": list(checkpoints),
        "recoveries": list(recoveries),
        "events": list(events),
    }


def _validate_proposal(proposal: dict[str, Any], preparation_id: str, project_id: str) -> None:
    required = {
        "preparation_id",
        "project_id",
        "project_root",
        "plan_snapshot_id",
        "plan_schema_version",
        "plan_hash",
        "base_ref",
        "base_sha",
        "branch_mode",
        "target_branch",
        "remote",
        "remote_urls",
        "remote_configuration_sha256",
        "remote_initial_sha",
        "worktree_path",
        "permissions",
        "model",
        "reasoning",
        "validation_commands",
        "commit_per_milestone_proposed",
        "auto_push_proposed",
        "effective_auto_push",
        "effective_auto_merge",
        "created_at",
    }
    if set(proposal) != required:
        raise ValueError("invalid preparation proposal keys")
    for key in ("preparation_id", "project_id", "plan_snapshot_id"):
        _validate_id(proposal[key])
    if proposal["preparation_id"] != preparation_id or proposal["project_id"] != project_id:
        raise ValueError("preparation proposal identity mismatch")
    if proposal["plan_schema_version"] != "1.0" or proposal["model"] != "gpt-6-luna":
        raise ValueError("preparation proposal selected an unsupported plan or model")
    if not re.fullmatch(r"[0-9a-f]{64}", str(proposal["plan_hash"])):
        raise ValueError("invalid preparation plan hash")
    if not re.fullmatch(r"[0-9a-f]{40,64}", str(proposal["base_sha"])):
        raise ValueError("invalid preparation base SHA")
    if (
        not isinstance(proposal["project_root"], str)
        or not Path(proposal["project_root"]).is_absolute()
        or not isinstance(proposal["worktree_path"], str)
        or not Path(proposal["worktree_path"]).is_absolute()
        or not isinstance(proposal["base_ref"], str)
        or not proposal["base_ref"]
        or not isinstance(proposal["target_branch"], str)
        or not proposal["target_branch"]
        or proposal["branch_mode"] not in {"new", "continue"}
    ):
        raise ValueError("invalid preparation branch or path fields")
    if proposal["remote"] is None:
        if any(
            proposal[key] is not None
            for key in ("remote_urls", "remote_configuration_sha256", "remote_initial_sha")
        ):
            raise ValueError("remote metadata is inconsistent")
    else:
        urls = proposal["remote_urls"]
        if (
            not isinstance(proposal["remote"], str)
            or not proposal["remote"]
            or not isinstance(urls, dict)
            or set(urls) != {"fetch", "push"}
            or any(not isinstance(urls[key], list) for key in ("fetch", "push"))
            or any(not isinstance(url, str) for values in urls.values() for url in values)
            or not re.fullmatch(r"[0-9a-f]{64}", str(proposal["remote_configuration_sha256"]))
            or (
                proposal["remote_initial_sha"] is not None
                and not re.fullmatch(r"[0-9a-f]{40,64}", str(proposal["remote_initial_sha"]))
            )
        ):
            raise ValueError("invalid preparation remote metadata")
    permissions = proposal["permissions"]
    if (
        not isinstance(permissions, dict)
        or set(permissions)
        != {
            "workspace_write",
            "network",
            "commit",
            "push",
            "merge",
            "plan_commands_execute_during_preparation",
        }
        or permissions["workspace_write"] != proposal["worktree_path"]
        or permissions["commit"] != "explicit operation only"
        or permissions["push"] != "explicit operation only"
        or permissions["merge"] != "prohibited"
        or permissions["plan_commands_execute_during_preparation"] is not False
    ):
        raise ValueError("invalid preparation permission proposal")
    reasoning = proposal["reasoning"]
    if not isinstance(reasoning, dict) or set(reasoning) != {
        "orchestrator",
        "implementer",
        "validator",
    }:
        raise ValueError("invalid preparation reasoning roles")
    for profile in reasoning.values():
        if (
            not isinstance(profile, dict)
            or set(profile) != {"initial", "max"}
            or profile["initial"] not in EFFORT_ORDER
            or profile["max"] not in EFFORT_ORDER
            or EFFORT_ORDER[profile["initial"]] > EFFORT_ORDER[profile["max"]]
        ):
            raise ValueError("invalid preparation reasoning profile")
    commands = proposal["validation_commands"]
    if not isinstance(commands, list) or len(commands) > 8192:
        raise ValueError("invalid validation command proposals")
    for command in commands:
        if not isinstance(command, dict) or set(command) != {
            "id",
            "cwd",
            "command",
            "required",
            "timeout_seconds",
        }:
            raise ValueError("invalid validation command proposal")
        if (
            not all(isinstance(command[key], str) for key in ("id", "cwd", "command"))
            or not command["command"]
            or not isinstance(command["required"], bool)
            or not isinstance(command["timeout_seconds"], int)
            or not 1 <= command["timeout_seconds"] <= 3600
        ):
            raise ValueError("invalid validation command values")
    bool_keys = (
        "commit_per_milestone_proposed",
        "auto_push_proposed",
        "effective_auto_push",
        "effective_auto_merge",
    )
    if any(not isinstance(proposal[key], bool) for key in bool_keys):
        raise ValueError("invalid preparation action proposals")
    if proposal["effective_auto_push"] or proposal["effective_auto_merge"]:
        raise ValueError("plan proposal cannot grant push or merge")
    _validate_time(proposal["created_at"])


class OperationStore:
    def __init__(self, path: Path | None = None) -> None:
        self.store = AtomicJsonStore(
            path or agent_data_dir() / "operations.json",
            default_factory=lambda: {
                "schema_version": 1,
                "preparations": [],
                "checkpoints": [],
                "recoveries": [],
                "events": [],
            },
            validator=validate_operations,
        )

    def read(self) -> dict[str, Any]:
        return self.store.read()

    def append_preparation(self, record: dict[str, Any]) -> None:
        self.store.update(lambda doc: {**doc, "preparations": [*doc["preparations"], record]})

    def replace_preparation(self, record: dict[str, Any]) -> None:
        def mutate(doc: dict[str, Any]) -> dict[str, Any]:
            entries = [item for item in doc["preparations"] if item["id"] != record["id"]]
            if len(entries) == len(doc["preparations"]):
                raise ValueError("preparation disappeared")
            return {**doc, "preparations": [*entries, record]}

        self.store.update(mutate)

    def append_checkpoint(self, record: dict[str, Any]) -> None:
        self.store.update(lambda doc: {**doc, "checkpoints": [*doc["checkpoints"], record]})

    def append_recovery(self, record: dict[str, Any]) -> None:
        self.store.update(lambda doc: {**doc, "recoveries": [*doc["recoveries"], record]})

    def append_event(self, record: dict[str, Any]) -> None:
        def mutate(doc: dict[str, Any]) -> dict[str, Any]:
            if len(doc["events"]) >= 100_000:
                raise ValueError("operation event history reached its supported limit")
            return {**doc, "events": [*doc["events"], record]}

        self.store.update(mutate)


def new_event(
    entity_id: str,
    action: str,
    outcome: str,
    *,
    branch: str | None = None,
    sha: str | None = None,
) -> dict[str, Any]:
    from datetime import UTC, datetime
    from uuid import uuid4

    return {
        "id": str(uuid4()),
        "entity_id": entity_id,
        "action": action,
        "outcome": outcome,
        "timestamp": datetime.now(UTC).isoformat(),
        "branch": branch,
        "sha": sha,
    }
