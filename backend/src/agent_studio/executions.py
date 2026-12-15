"""Persisted deterministic execution supervision with a hard real-runtime gate.

The role simulator in this module is deliberately data-only. It can exercise the
supervisor and Git lifecycle, but it has no reference to CodexAppServer and cannot
start inference. A live role adapter is intentionally not exposed until the
human risk decision and the AS.03.1 controls are resolved.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import hmac
import json
import os
import re
import shlex
import threading
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_studio.agents.configuration import (
    ALLOWED_EFFORTS,
    CODEX_MODEL,
    EFFORT_RANK,
    AgentRole,
    PermissionProfile,
    resolve_profile,
    select_skill_ids,
)
from agent_studio.agents.contracts import (
    CommandEvidence,
    ContinuityPacket,
    ContractPermission,
    ContractRole,
    ImplementerResult,
    TaskAuthorization,
    TaskRequest,
    ValidatorResult,
    ValidatorVerdict,
    assess_validator_approval,
    validate_task_authorization,
)
from agent_studio.agents.tools import (
    CheckExecutionError,
    authorize_check,
    check_deliverables,
    run_authorized_check,
)
from agent_studio.agents.validation import (
    ValidatorScopeError,
    compare_role_scope,
    snapshot_worktree,
)
from agent_studio.local_security import agent_data_dir
from agent_studio.plans.importer import ValidatedPlan, validate_files
from agent_studio.projects.git import GitOperationError, GitService
from agent_studio.projects.registry import ProjectRegistry
from agent_studio.projects.service import PreparationError, PreparationService, ProjectPlanService
from agent_studio.quotas import BudgetPolicyError, QuotaSupervisor
from agent_studio.storage import AtomicJsonStore, StorageError

EXECUTION_STATES = {
    "PENDING_AUTHORIZATION",
    "READY",
    "RUNNING",
    "STOPPING",
    "PAUSED",
    "INTERRUPTION_UNCONFIRMED",
    "RECOVERY_REQUIRED",
    "BLOCKED",
    "FAILED",
    "PUBLICATION_PENDING",
    "COMPLETED",
}
ACTIVE_STATES = {"RUNNING", "STOPPING", "INTERRUPTION_UNCONFIRMED", "PUBLICATION_PENDING"}
MILESTONE_STATES = {
    "PENDING",
    "READY",
    "ORCHESTRATING",
    "IMPLEMENTING",
    "VALIDATING",
    "CORRECTING",
    "CHECKPOINTING",
    "PAUSED",
    "COMPLETED",
    "BLOCKED",
    "FAILED",
}
TASK_STATES = {
    "AUTHORIZED",
    "IMPLEMENTING",
    "VALIDATING",
    "CORRECTION_REQUIRED",
    "CORRECTING",
    "CHECKPOINTING",
    "PAUSED",
    "COMPLETED",
    "BLOCKED",
    "FAILED",
    "INTERRUPTION_UNCONFIRMED",
}
TASK_TRANSITIONS = {
    "AUTHORIZED": {"IMPLEMENTING", "PAUSED", "BLOCKED", "FAILED", "INTERRUPTION_UNCONFIRMED"},
    "IMPLEMENTING": {
        "VALIDATING",
        "CORRECTING",
        "PAUSED",
        "BLOCKED",
        "FAILED",
        "INTERRUPTION_UNCONFIRMED",
    },
    "VALIDATING": {
        "CORRECTION_REQUIRED",
        "CHECKPOINTING",
        "BLOCKED",
        "FAILED",
        "INTERRUPTION_UNCONFIRMED",
        "PAUSED",
    },
    "CORRECTION_REQUIRED": {
        "CORRECTING",
        "PAUSED",
        "BLOCKED",
        "FAILED",
        "INTERRUPTION_UNCONFIRMED",
    },
    "CORRECTING": {
        "VALIDATING",
        "PAUSED",
        "BLOCKED",
        "FAILED",
        "INTERRUPTION_UNCONFIRMED",
    },
    "CHECKPOINTING": {
        "COMPLETED",
        "PAUSED",
        "BLOCKED",
        "FAILED",
        "INTERRUPTION_UNCONFIRMED",
    },
    "PAUSED": {"INTERRUPTION_UNCONFIRMED", "BLOCKED"},
    "COMPLETED": set(),
    "BLOCKED": set(),
    "FAILED": set(),
    "INTERRUPTION_UNCONFIRMED": {"BLOCKED"},
}
EXECUTION_TRANSITIONS = {
    "PENDING_AUTHORIZATION": {"READY", "BLOCKED", "RECOVERY_REQUIRED"},
    "READY": {"RUNNING", "STOPPING", "BLOCKED", "RECOVERY_REQUIRED"},
    "RUNNING": {
        "STOPPING",
        "PAUSED",
        "INTERRUPTION_UNCONFIRMED",
        "RECOVERY_REQUIRED",
        "BLOCKED",
        "FAILED",
        "PUBLICATION_PENDING",
        "COMPLETED",
    },
    "STOPPING": {"PAUSED", "INTERRUPTION_UNCONFIRMED", "BLOCKED", "RECOVERY_REQUIRED"},
    "PAUSED": {"READY", "RECOVERY_REQUIRED", "INTERRUPTION_UNCONFIRMED", "BLOCKED"},
    "INTERRUPTION_UNCONFIRMED": {"RECOVERY_REQUIRED", "PAUSED", "BLOCKED"},
    "RECOVERY_REQUIRED": {
        "PAUSED",
        "BLOCKED",
        "PUBLICATION_PENDING",
        "COMPLETED",
        "INTERRUPTION_UNCONFIRMED",
    },
    "BLOCKED": {"RECOVERY_REQUIRED"},
    "FAILED": {"RECOVERY_REQUIRED"},
    "PUBLICATION_PENDING": {
        "COMPLETED",
        "RECOVERY_REQUIRED",
        "INTERRUPTION_UNCONFIRMED",
    },
    "COMPLETED": {"RECOVERY_REQUIRED"},
}
MAX_EVENT_BYTES = 64 * 1024 * 1024
ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CRITERION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}-AC[0-9]{2,3}$")
SECRET_TEXT_PATTERNS = (
    re.compile(r"(?i)\b(?:sk|sk-proj)-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)


class ExecutionError(RuntimeError):
    """An execution transition or authorization was rejected safely."""


class AutonomyDisabledError(ExecutionError):
    """Live autonomous inference remains unavailable by explicit policy."""


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class MilestoneScope(StrictModel):
    implementer_paths: list[str] = Field(min_length=1, max_length=64)
    deliverables: list[str] = Field(min_length=1, max_length=64)
    validator_evidence_paths: list[str] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def safe_paths(self) -> MilestoneScope:
        for path in self.implementer_paths + self.deliverables + self.validator_evidence_paths:
            _validate_repo_path(path)
        if len(set(self.implementer_paths)) != len(self.implementer_paths):
            raise ValueError("implementation paths must be unique")
        if len(set(self.validator_evidence_paths)) != len(self.validator_evidence_paths):
            raise ValueError("validator evidence paths must be unique")
        if any(
            path.split("/", 1)[0].casefold() not in {"tests", "test", "evidence", "artifacts"}
            for path in self.validator_evidence_paths
        ):
            raise ValueError("Validator paths must remain inside test/evidence areas")
        if any(
            not any(_is_within(path, root) for root in self.implementer_paths)
            for path in self.deliverables
        ):
            raise ValueError("deliverables must remain inside the Implementer scope")
        if any(
            _is_within(evidence, implementation) or _is_within(implementation, evidence)
            for evidence in self.validator_evidence_paths
            for implementation in self.implementer_paths
        ):
            raise ValueError("Implementer and Validator write scopes must be disjoint")
        return self


class ExecutionPolicy(StrictModel):
    """Human-prepared scope; plan content itself cannot grant any permission."""

    milestones: dict[str, MilestoneScope] = Field(min_length=1, max_length=128)
    approved_command_ids: dict[str, list[str]] = Field(default_factory=dict, max_length=128)
    allow_checkpoint_commits: bool = False
    allow_publish: bool = False
    max_correction_cycles: int = Field(default=2, ge=0, le=2)


class SimulationMilestone(StrictModel):
    """Scripted role outputs for integration tests; never connected to Codex."""

    implementation_revisions: list[dict[str, str]] = Field(min_length=1, max_length=3)
    validator_verdicts: list[ValidatorVerdict] = Field(min_length=1, max_length=3)
    covered_criteria: list[str] | None = None
    reported_evidence_refs: list[str] | None = None
    findings: list[dict[str, Any]] = Field(default_factory=list, max_length=16)
    findings_by_attempt: list[list[dict[str, Any]]] = Field(default_factory=list, max_length=3)
    orchestrator_files: dict[str, str] = Field(default_factory=dict, max_length=64)
    validator_files: dict[str, str] = Field(default_factory=dict, max_length=64)
    task_proposal: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_script(self) -> SimulationMilestone:
        for revision in self.implementation_revisions:
            if not revision or len(revision) > 64:
                raise ValueError("simulation revision must contain bounded file changes")
            for path, content in revision.items():
                _validate_repo_path(path)
                if not isinstance(content, str) or len(content.encode("utf-8")) > 1024 * 1024:
                    raise ValueError("simulation file content is invalid or too large")
        for path, content in self.validator_files.items():
            _validate_repo_path(path)
            if not isinstance(content, str) or len(content.encode("utf-8")) > 1024 * 1024:
                raise ValueError("simulation Validator evidence is invalid or too large")
        for path, content in self.orchestrator_files.items():
            _validate_repo_path(path)
            if not isinstance(content, str) or len(content.encode("utf-8")) > 1024 * 1024:
                raise ValueError("simulation Orchestrator output is invalid or too large")
        return self


class SimulationScript(StrictModel):
    schema_version: Literal["1.0"]
    milestones: dict[str, SimulationMilestone] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def bounded_script(self) -> SimulationScript:
        if any(not ID_PATTERN.fullmatch(item) for item in self.milestones):
            raise ValueError("simulation milestone identity is invalid")
        encoded = json.dumps(self.model_dump(mode="json"), separators=(",", ":")).encode()
        if len(encoded) > 32 * 1024 * 1024:
            raise ValueError("simulation script exceeds its supported size")
        return self


def _default_state() -> dict[str, Any]:
    return {"schema_version": 1, "sequence": 0, "state": None}


def _validate_store(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"schema_version", "sequence", "state"}:
        raise ValueError("execution state envelope is invalid")
    if value["schema_version"] != 1 or not isinstance(value["sequence"], int):
        raise ValueError("execution state version or sequence is invalid")
    state = value["state"]
    if state is not None:
        _validate_execution_state(state)
    return value


def _validate_execution_state(state: Any) -> None:
    required = {
        "schema_version",
        "execution_id",
        "state",
        "mode",
        "project_id",
        "plan",
        "preparation_id",
        "branch",
        "base_sha",
        "worktree_path",
        "remote",
        "authorization",
        "role_profiles",
        "effort_ledger",
        "milestone_order",
        "milestones",
        "completed_milestones",
        "current_milestone",
        "current_task",
        "current_task_state",
        "tasks",
        "sessions",
        "attempts",
        "checks",
        "findings",
        "git_intents",
        "checkpoints",
        "last_validated_sha",
        "publication",
        "budget_close",
        "continuity",
        "stop_reason",
        "created_at",
        "updated_at",
    }
    if not isinstance(state, dict) or set(state) != required:
        raise ValueError("execution state fields are invalid")
    if state["schema_version"] != 1 or state["state"] not in EXECUTION_STATES:
        raise ValueError("execution schema version or state is invalid")
    if state["mode"] != "simulation" or not ID_PATTERN.fullmatch(state["execution_id"]):
        raise ValueError("execution identity or mode is invalid")
    if not re.fullmatch(r"[0-9a-f]{64}", state["plan"].get("plan_hash", "")):
        raise ValueError("execution plan hash is invalid")
    if not re.fullmatch(r"[0-9a-f]{40,64}", state["base_sha"]):
        raise ValueError("execution base SHA is invalid")
    if not Path(state["worktree_path"]).is_absolute():
        raise ValueError("execution worktree path is invalid")
    if not isinstance(state["milestone_order"], list) or not state["milestone_order"]:
        raise ValueError("execution milestone order is invalid")
    if not isinstance(state["milestones"], dict) or set(state["milestones"]) != set(
        state["milestone_order"]
    ):
        raise ValueError("execution milestones do not match their order")
    for milestone in state["milestones"].values():
        if not isinstance(milestone, dict) or milestone.get("state") not in MILESTONE_STATES:
            raise ValueError("execution milestone state is invalid")
    for key in (
        "completed_milestones",
        "sessions",
        "attempts",
        "checks",
        "findings",
        "git_intents",
        "checkpoints",
        "continuity",
        "tasks",
        "effort_ledger",
    ):
        if not isinstance(state[key], (list, dict)):
            raise ValueError(f"execution {key} is invalid")
    for key in ("current_milestone", "current_task", "remote", "stop_reason"):
        if state[key] is not None and not isinstance(state[key], str):
            raise ValueError(f"execution {key} is invalid")
    if state["current_task_state"] is not None and state["current_task_state"] not in TASK_STATES:
        raise ValueError("execution current task state is invalid")
    for task in state["tasks"]:
        if (
            not isinstance(task, dict)
            or task.get("status") not in TASK_STATES
            or not ID_PATTERN.fullmatch(task.get("task_id", ""))
            or task.get("milestone_id") not in state["milestone_order"]
        ):
            raise ValueError("execution task record is invalid")
    task_ids = [task["task_id"] for task in state["tasks"]]
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("execution task identities are duplicated")
    if (state["current_task"] is None) != (state["current_task_state"] is None):
        raise ValueError("execution current task identity and state disagree")
    if state["current_task"] is not None:
        active_task = next(
            (task for task in reversed(state["tasks"]) if task["task_id"] == state["current_task"]),
            None,
        )
        if (
            active_task is None
            or active_task["status"] != state["current_task_state"]
            or active_task["milestone_id"] != state["current_milestone"]
        ):
            raise ValueError("execution active task record is inconsistent")
    if not isinstance(state["authorization"], dict) or not isinstance(state["publication"], dict):
        raise ValueError("execution authorization or publication record is invalid")
    if not isinstance(state["budget_close"], dict) or state["budget_close"].get("status") not in {
        "OPEN",
        "PAUSED",
        "CLOSED",
        "UNCONFIRMED",
    }:
        raise ValueError("execution budget close state is invalid")
    if not isinstance(state["role_profiles"], dict) or set(state["role_profiles"]) != set(
        state["milestone_order"]
    ):
        raise ValueError("execution role profiles are invalid")
    _validate_effort_ledger(
        state["effort_ledger"], state["role_profiles"], state["milestone_order"]
    )
    for key in ("created_at", "updated_at"):
        _parse_timestamp(state[key])


class ExecutionStore:
    """Per-execution atomic state, append-only event journal, and process lease."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.root = (data_dir or agent_data_dir()) / "executions"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._thread_lock = threading.RLock()

    @contextmanager
    def active_lease(self):
        path = self.root / ".active.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with self._thread_lock:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise ExecutionError(
                        "another Agent Studio execution supervisor is active"
                    ) from exc
                yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def create(self, state: dict[str, Any]) -> dict[str, Any]:
        execution_id = state["execution_id"]
        folder = self._folder(execution_id)
        try:
            folder.mkdir(mode=0o700)
            for name in ("plan", "results", "logs"):
                (folder / name).mkdir(mode=0o700)
            store = self._state_store(execution_id)
            store.replace({"schema_version": 1, "sequence": 0, "state": state})
            plan_reference = {
                "snapshot_id": state["plan"]["snapshot_id"],
                "plan_hash": state["plan"]["plan_hash"],
                "schema_version": state["plan"]["schema_version"],
            }
            _atomic_write(
                folder / "plan" / "reference.json",
                json.dumps(plan_reference, sort_keys=True, separators=(",", ":")).encode(),
            )
            (folder / "events.jsonl").touch(mode=0o600, exist_ok=False)
        except FileExistsError as exc:
            raise ExecutionError("execution identity already exists") from exc
        except OSError as exc:
            raise StorageError("execution storage could not be created") from exc
        self.record(execution_id, "execution.proposed", {"state": state["state"]})
        return self.read(execution_id)

    def read(self, execution_id: str) -> dict[str, Any]:
        envelope = self._state_store(execution_id).read()
        state = envelope["state"]
        if not isinstance(state, dict):
            raise KeyError("execution was not found")
        last_event = self._last_event_sequence(execution_id)
        if last_event != envelope["sequence"]:
            raise ExecutionError("execution event journal and state require reconciliation")
        return deepcopy(state)

    def record(self, execution_id: str, event: str, details: dict[str, Any]) -> dict[str, Any]:
        return self.update(execution_id, event, details, lambda _state: None)

    def update(
        self, execution_id: str, event: str, details: dict[str, Any], mutate
    ) -> dict[str, Any]:
        path = self._folder(execution_id) / ".event-state.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            store = self._state_store(execution_id)
            envelope = store.read()
            state = envelope["state"]
            if not isinstance(state, dict):
                raise KeyError("execution was not found")
            mutate(state)
            timestamp = _now()
            state["updated_at"] = timestamp
            sequence = envelope["sequence"] + 1
            item = {
                "schema_version": 1,
                "sequence": sequence,
                "timestamp": timestamp,
                "execution_id": execution_id,
                "event": event,
                "state": state["state"],
                "details": _sanitize_value(details),
            }
            self._append_event(execution_id, item)
            store.replace({"schema_version": 1, "sequence": sequence, "state": state})
            return deepcopy(state)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def event_list(self, execution_id: str) -> list[dict[str, Any]]:
        self.read(execution_id)
        path = self._folder(execution_id) / "events.jsonl"
        if path.stat().st_size > MAX_EVENT_BYTES:
            raise StorageError("execution event journal exceeds its supported size")
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def write_result(self, execution_id: str, name: str, value: dict[str, Any]) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.json", name):
            raise ExecutionError("execution result name is invalid")
        path = self._folder(execution_id) / "results" / name
        payload = json.dumps(_sanitize_value(value), sort_keys=True, separators=(",", ":")).encode()
        if len(payload) > 2 * 1024 * 1024:
            raise StorageError("execution result exceeds its supported size")
        _atomic_write(path, payload)
        return f"artifact:{name[:-5]}"

    def _append_event(self, execution_id: str, item: dict[str, Any]) -> None:
        path = self._folder(execution_id) / "events.jsonl"
        payload = json.dumps(item, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                if os.fstat(fd).st_size + len(payload) > MAX_EVENT_BYTES:
                    raise StorageError("execution event journal reached its supported limit")
                offset = 0
                while offset < len(payload):
                    offset += os.write(fd, payload[offset:])
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            raise StorageError("execution event could not be persisted") from exc

    def _last_event_sequence(self, execution_id: str) -> int:
        path = self._folder(execution_id) / "events.jsonl"
        try:
            if path.stat().st_size > MAX_EVENT_BYTES:
                raise StorageError("execution event journal exceeds its supported size")
            lines = path.read_text(encoding="utf-8").splitlines()
            previous = 0
            for line in lines:
                event = json.loads(line)
                sequence = event.get("sequence")
                if not isinstance(sequence, int) or sequence != previous + 1:
                    raise ValueError("event sequence is not contiguous")
                previous = sequence
            return previous
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, ValueError) as exc:
            raise StorageError("execution event journal is unreadable") from exc

    def _folder(self, execution_id: str) -> Path:
        if not isinstance(execution_id, str) or not ID_PATTERN.fullmatch(execution_id):
            raise ExecutionError("execution identity is invalid")
        return self.root / execution_id

    def _state_store(self, execution_id: str) -> AtomicJsonStore:
        return AtomicJsonStore(
            self._folder(execution_id) / "state.json",
            default_factory=_default_state,
            validator=_validate_store,
        )


class ExecutionService:
    """Human-authorized preparation, safe simulation, and persisted run state."""

    def __init__(
        self,
        *,
        projects: ProjectRegistry,
        plans: ProjectPlanService,
        preparations: PreparationService,
        quotas: QuotaSupervisor,
        data_dir: Path | None = None,
        git: GitService | None = None,
    ) -> None:
        self.projects = projects
        self.plans = plans
        self.preparations = preparations
        self.quotas = quotas
        self.git = git or projects.git
        self.store = ExecutionStore(data_dir)
        self._memory_blocked: set[str] = set()

    def propose(
        self,
        *,
        execution_id: str,
        project_id: str,
        snapshot_id: str,
        preparation_id: str,
        policy: ExecutionPolicy,
    ) -> dict[str, Any]:
        if not ID_PATTERN.fullmatch(execution_id):
            raise ExecutionError("execution identity is invalid")
        project = self.projects.get(project_id)
        prep = self.preparations.get_preparation(preparation_id)
        if prep["project_id"] != project_id or prep["state"] != "worktree_ready":
            raise ExecutionError("execution requires its authorized prepared worktree")
        proposal = prep["proposal"]
        if proposal["plan_snapshot_id"] != snapshot_id:
            raise ExecutionError("preparation and plan snapshot do not match")
        plan_record, plan = self.plans.verify(project_id, snapshot_id)
        if plan.plan_hash != proposal["plan_hash"] or plan_record["plan_hash"] != plan.plan_hash:
            raise ExecutionError("execution plan snapshot integrity check failed")
        quota = self.quotas.execution(execution_id)
        if (
            quota.get("status") != "READY"
            or quota.get("project_id") != project_id
            or quota.get("plan_hash") != plan.plan_hash
            or not quota.get("current_authorization_id")
        ):
            raise ExecutionError("a matching explicitly authorized budget is required")
        if policy.allow_publish and proposal["remote"] is None:
            raise ExecutionError("publication authorization requires a selected remote")
        if not policy.allow_checkpoint_commits:
            raise ExecutionError("human authorization must explicitly permit checkpoint commits")
        milestone_map = {item["id"]: item for item in plan.manifest["milestones"]}
        if set(policy.milestones) != set(milestone_map):
            raise ExecutionError("human scope must cover exactly the validated plan milestones")
        command_map = _plan_commands(plan)
        if set(policy.approved_command_ids) - set(milestone_map):
            raise ExecutionError("command authorization names an unknown milestone")
        for milestone_id, ids in policy.approved_command_ids.items():
            if len(set(ids)) != len(ids) or set(ids) - set(command_map[milestone_id]):
                raise ExecutionError("command authorization exceeds the plan proposals")
        if any(
            item["required"] and item["id"] not in policy.approved_command_ids.get(mid, [])
            for mid, commands in command_map.items()
            for item in commands.values()
        ):
            raise ExecutionError("all required plan checks must be explicitly authorized")
        milestone_specs: dict[str, dict[str, Any]] = {}
        role_profiles: dict[str, dict[str, dict[str, Any]]] = {}
        for mid in plan.topological_order:
            milestone = milestone_map[mid]
            criteria = _extract_criteria(
                mid, plan.files[milestone["specification"]].decode("utf-8")
            )
            if not criteria:
                raise ExecutionError(f"milestone {mid} has no recoverable acceptance criteria")
            milestone_specs[mid] = {
                "title": milestone["title"],
                "specification": milestone["specification"],
                "depends_on": milestone["depends_on"],
                "criteria": criteria,
                "initial_efforts": {
                    role: _initial_effort(plan.manifest, mid, role)
                    for role in ("orchestrator", "implementer", "validator")
                },
                "state": "PENDING",
                "attempt": 0,
                "required_checks": [
                    item["id"] for item in command_map[mid].values() if item["required"]
                ],
            }
            try:
                role_profiles[mid] = {
                    role: _profile_audit(plan.manifest, milestone, mid, role, execution_id)
                    for role in ("orchestrator", "implementer", "validator")
                }
            except ValueError as exc:
                raise ExecutionError("plan cannot resolve a supported role profile") from exc
        workspace = Path(prep["worktree_path"])
        info = self.git.inspect(self.git.inspect_repository(workspace))
        if info["head_sha"] != prep["worktree_sha"] or not info["working_tree"]["clean"]:
            raise ExecutionError("prepared worktree must be clean at its authorized base")
        policy_value = policy.model_dump(mode="json")
        bindings = {
            "schema_version": 1,
            "execution_id": execution_id,
            "project_id": project_id,
            "repository": str(project.common_git_dir),
            "plan_snapshot_id": snapshot_id,
            "plan_hash": plan.plan_hash,
            "preparation_id": preparation_id,
            "authorization_digest": prep["authorization_digest"],
            "branch": proposal["target_branch"],
            "base_sha": proposal["base_sha"],
            "worktree_path": str(workspace.resolve(strict=True)),
            "remote": proposal["remote"],
            "model": plan.manifest["defaults"]["model"],
            "service_tier": "default",
            "reasoning": plan.manifest["defaults"]["reasoning"],
            "role_profiles": role_profiles,
            "permissions": {
                "approval_policy": "never",
                "orchestrator_sandbox": "read-only",
                "implementer_sandbox": "workspace-write",
                "validator_sandbox": "workspace-write",
                "network_access": False,
                "additional_roots": [],
                "native_delegation": "disabled-at-process-and-thread-requested",
                "allow_publish_in_agent_session": False,
            },
            "policy": policy_value,
            "budget_authorization_id": quota["current_authorization_id"],
        }
        digest = hashlib.sha256(_canonical(bindings)).hexdigest()
        now = _now()
        state = {
            "schema_version": 1,
            "execution_id": execution_id,
            "state": "PENDING_AUTHORIZATION",
            "mode": "simulation",
            "project_id": project_id,
            "plan": {
                "snapshot_id": snapshot_id,
                "plan_hash": plan.plan_hash,
                "schema_version": plan.manifest["schema_version"],
                "implementation_id": plan.manifest["implementation"]["id"],
                "authorization_digest": digest,
                "bindings": bindings,
            },
            "preparation_id": preparation_id,
            "branch": proposal["target_branch"],
            "base_sha": proposal["base_sha"],
            "worktree_path": str(workspace.resolve(strict=True)),
            "remote": proposal["remote"],
            "authorization": {"digest": digest, "authorized_at": None, "policy": policy_value},
            "role_profiles": role_profiles,
            "effort_ledger": _initial_effort_ledger(role_profiles),
            "milestone_order": list(plan.topological_order),
            "milestones": milestone_specs,
            "completed_milestones": [],
            "current_milestone": None,
            "current_task": None,
            "current_task_state": None,
            "tasks": [],
            "sessions": [],
            "attempts": [],
            "checks": [],
            "findings": [],
            "git_intents": [],
            "checkpoints": [],
            "last_validated_sha": proposal["base_sha"],
            "publication": {"state": "NOT_REQUESTED", "remote_sha": None, "intent": None},
            "budget_close": {"status": "OPEN", "reason": None, "history": []},
            "continuity": [],
            "stop_reason": None,
            "created_at": now,
            "updated_at": now,
        }
        self.store.create(state)
        return self.get(execution_id)

    def authorize(self, execution_id: str, digest: str) -> dict[str, Any]:
        state = self.store.read(execution_id)
        _assert_authorization_integrity(state)
        if state["state"] != "PENDING_AUTHORIZATION" or not hmac.compare_digest(
            state["authorization"]["digest"], digest
        ):
            raise ExecutionError("execution authorization does not match the reviewed proposal")
        now = _now()

        def mutate(current: dict[str, Any]) -> None:
            if current["state"] != "PENDING_AUTHORIZATION":
                raise ExecutionError("execution is no longer awaiting authorization")
            _transition_execution(current, "READY")
            current["authorization"]["authorized_at"] = now

        return self.store.update(execution_id, "execution.authorized", {}, mutate)

    def get(self, execution_id: str) -> dict[str, Any]:
        return self.store.read(execution_id)

    def events(self, execution_id: str) -> list[dict[str, Any]]:
        return self.store.event_list(execution_id)

    def reserve_effort(
        self,
        execution_id: str,
        milestone_id: str,
        role: AgentRole | str,
        requested_effort: str,
        *,
        operation_id: str,
        reason: str,
    ) -> dict[str, Any]:
        """Persist one authorized effort escalation before a managed turn."""
        role_name = role.value if isinstance(role, AgentRole) else role
        if not isinstance(role_name, str) or role_name not in {item.value for item in AgentRole}:
            raise ExecutionError("unknown role for effort authorization")
        if (
            not isinstance(operation_id, str)
            or not ID_PATTERN.fullmatch(operation_id)
            or not isinstance(reason, str)
            or not reason.strip()
            or len(reason) > 1000
        ):
            raise ExecutionError("effort escalation identity or reason is invalid")
        result: dict[str, Any] = {}

        def reserve(state: dict[str, Any]) -> None:
            if state["state"] not in {"READY", "RUNNING"} or execution_id in self._memory_blocked:
                raise ExecutionError("execution is not admitting effort changes")
            try:
                ledger = state["effort_ledger"][milestone_id][role_name]
            except KeyError as exc:
                raise ExecutionError("effort profile is not authorized for this milestone") from exc
            if ledger["reservation"] is not None or ledger["escalation_status"] == "AMBIGUOUS":
                raise ExecutionError("an effort change is pending reconciliation")
            if requested_effort not in ledger["allowed"]:
                raise ExecutionError("requested effort is outside the authorized profile")
            current_rank = EFFORT_RANK[ledger["current"]]
            requested_rank = EFFORT_RANK[requested_effort]
            if requested_rank < current_rank:
                raise ExecutionError("effort cannot be reduced after an authorized escalation")
            if requested_rank == current_rank:
                result.update({"kind": "continuation", "effort": ledger["current"]})
                return
            if ledger["escalation_status"] != "AVAILABLE":
                raise ExecutionError("the role and milestone escalation allowance is exhausted")
            if len(ledger["history"]) >= 256:
                raise ExecutionError("effort escalation history limit is exhausted")
            ledger["escalation_status"] = "RESERVED"
            ledger["reservation"] = {
                "operation_id": operation_id,
                "requested_effort": requested_effort,
                "reason": reason.strip(),
                "status": "PENDING",
                "created_at": _now(),
            }
            result.update(
                {
                    "kind": "escalation_reserved",
                    "effort": requested_effort,
                    "operation_id": operation_id,
                }
            )

        self.store.update(
            execution_id,
            "effort.reserved_or_continued",
            {"milestone_id": milestone_id, "role": role_name, "operation_id": operation_id},
            reserve,
        )
        return result

    def settle_effort(
        self,
        execution_id: str,
        milestone_id: str,
        role: AgentRole | str,
        *,
        operation_id: str,
        outcome: Literal["accepted", "rejected", "ambiguous"],
    ) -> dict[str, Any]:
        """Settle or preserve an escalation reservation after protocol reconciliation."""
        role_name = role.value if isinstance(role, AgentRole) else role
        if (
            not isinstance(role_name, str)
            or role_name not in {item.value for item in AgentRole}
            or not isinstance(operation_id, str)
            or not ID_PATTERN.fullmatch(operation_id)
        ):
            raise ExecutionError("effort reconciliation identity is invalid")
        if not isinstance(outcome, str) or outcome not in {"accepted", "rejected", "ambiguous"}:
            raise ExecutionError("effort reconciliation outcome is invalid")
        result: dict[str, Any] = {}

        def settle(state: dict[str, Any]) -> None:
            try:
                ledger = state["effort_ledger"][milestone_id][role_name]
            except KeyError as exc:
                raise ExecutionError("effort profile is not authorized for this milestone") from exc
            reservation = ledger["reservation"]
            if not isinstance(reservation, dict) or reservation["operation_id"] != operation_id:
                raise ExecutionError("effort reservation does not match the operation")
            if outcome == "accepted":
                ledger["current"] = reservation["requested_effort"]
                ledger["escalation_status"] = "USED"
                ledger["history"].append(
                    {
                        "operation_id": operation_id,
                        "effort": ledger["current"],
                        "outcome": "accepted",
                        "timestamp": _now(),
                    }
                )
                ledger["reservation"] = None
            elif outcome == "rejected":
                ledger["escalation_status"] = "AVAILABLE"
                ledger["history"].append(
                    {
                        "operation_id": operation_id,
                        "effort": reservation["requested_effort"],
                        "outcome": "rejected",
                        "timestamp": _now(),
                    }
                )
                ledger["reservation"] = None
            else:
                ledger["escalation_status"] = "AMBIGUOUS"
                reservation["status"] = "AMBIGUOUS"
                reservation["updated_at"] = _now()
            result.update(
                {
                    "current_effort": ledger["current"],
                    "escalation_status": ledger["escalation_status"],
                    "reservation": deepcopy(ledger["reservation"]),
                }
            )

        self.store.update(
            execution_id,
            f"effort.{outcome}",
            {"milestone_id": milestone_id, "role": role_name, "operation_id": operation_id},
            settle,
        )
        return result

    def _record_continuity(
        self,
        execution_id: str,
        milestone_id: str,
        role: ContractRole,
        objective: str,
        *,
        completed_work: list[str] | None = None,
        pending_work: list[str] | None = None,
        findings: list[str] | None = None,
        evidence_refs: list[str] | None = None,
        recovery_state: str = "",
    ) -> None:
        state = self.get(execution_id)
        milestone = state["milestones"][milestone_id]
        packet = ContinuityPacket(
            schema_version="1.0",
            execution_id=execution_id,
            milestone_id=milestone_id,
            role=role,
            objective=objective[:2000],
            specification_refs=[milestone["specification"]],
            constraints=["preserve-human-approved-scope", "no-agent-publication"],
            base_sha=state["last_validated_sha"],
            workspace=state["worktree_path"],
            decisions=[],
            completed_work=(completed_work or [])[:64],
            pending_work=(pending_work or [])[:64],
            findings=(findings or [])[:64],
            evidence_refs=(evidence_refs or [])[:128],
            recovery_state=recovery_state[:2000],
        ).model_dump(mode="json")
        self.store.update(
            execution_id,
            "continuity.captured",
            {
                "milestone_id": milestone_id,
                "role": role.value,
                "base_sha": state["last_validated_sha"],
                "evidence_count": len(packet["evidence_refs"]),
            },
            lambda current: current["continuity"].append(packet),
        )

    async def reconcile(self, execution_id: str) -> dict[str, Any]:
        """Reconcile only durable checkpoint/push intents; unknown work remains blocked."""
        state = self.get(execution_id)
        _assert_authorization_integrity(state)
        if state["state"] not in {
            "RECOVERY_REQUIRED",
            "PUBLICATION_PENDING",
            "INTERRUPTION_UNCONFIRMED",
        }:
            raise ExecutionError("execution has no pending recovery operation")
        prep = self.preparations.get_preparation(state["preparation_id"])
        identity = self.git.inspect_repository(Path(state["worktree_path"]))
        info = self.git.inspect(identity)
        pending = [item for item in state["git_intents"] if item.get("status") == "pending"]
        unresolved = False
        for intent in pending:
            if intent.get("kind") == "checkpoint":
                matches = []
                operation_state = self.preparations.operations.read()
                for checkpoint in operation_state["checkpoints"]:
                    if (
                        checkpoint.get("preparation_id") == state["preparation_id"]
                        and checkpoint.get("tree_sha") == intent.get("tree_sha")
                        and checkpoint.get("commit_sha")
                    ):
                        actual_tree = self.git.tree_sha(
                            identity.checkout_root, checkpoint["commit_sha"]
                        )
                        if actual_tree == intent["tree_sha"]:
                            matches.append(checkpoint)
                if len(matches) != 1 or info["head_sha"] != matches[0]["commit_sha"]:
                    unresolved = True
                    continue
                checkpoint = matches[0]
                self.store.update(
                    execution_id,
                    "git.checkpoint_reconciled",
                    {
                        "milestone_id": intent["milestone_id"],
                        "commit_sha": checkpoint["commit_sha"],
                        "tree_sha": intent["tree_sha"],
                    },
                    lambda current, saved=checkpoint, saved_intent=intent: _finish_checkpoint(
                        current, saved_intent["milestone_id"], saved, saved_intent["tree_sha"]
                    ),
                )
            elif intent.get("kind") == "push":
                remote = prep["proposal"].get("remote")
                if (
                    not remote
                    or info["head_sha"] != intent.get("sha")
                    or not info["working_tree"]["clean"]
                ):
                    unresolved = True
                    continue
                try:
                    remote_sha = self.git.remote_state(
                        identity.checkout_root, remote, state["branch"], push=True
                    )
                except GitOperationError:
                    unresolved = True
                    continue
                if remote_sha != intent.get("sha"):
                    unresolved = True
                    continue
                self.store.update(
                    execution_id,
                    "publication.reconciled",
                    {"branch": state["branch"], "remote_sha": remote_sha},
                    lambda current: _mark_publication_verified(current, remote_sha),
                )
            else:
                unresolved = True

        current = self.get(execution_id)
        if current["current_milestone"] is not None or current["current_task"] is not None:
            unresolved = True
        if not info["working_tree"]["clean"]:
            unresolved = True
        try:
            quota = await self.quotas.request_stop(execution_id, "execution_reconciled")
        except Exception as exc:
            self.store.update(
                execution_id,
                "execution.reconciliation_failed",
                {"reason": "quota_interruption_unconfirmed"},
                lambda value: (
                    _record_budget_close(value, "UNCONFIRMED", "execution_reconciled"),
                    _transition_execution(value, "INTERRUPTION_UNCONFIRMED"),
                    _stop_current_task(value, "INTERRUPTION_UNCONFIRMED"),
                    value.update({"stop_reason": "quota_interruption_unconfirmed"}),
                ),
            )
            raise ExecutionError("quota interruption could not be reconciled") from exc
        if (
            quota.get("status") != "PAUSED"
            or quota.get("interruption", {}).get("confirmed") is not True
        ):
            self.store.update(
                execution_id,
                "budget.close_unconfirmed",
                {"reason": "execution_reconciled", "quota_status": quota.get("status")},
                lambda value: _record_budget_close(value, "UNCONFIRMED", "execution_reconciled"),
            )
            return self.store.update(
                execution_id,
                "execution.interruption_unconfirmed",
                {"quota_status": quota.get("status")},
                lambda value: (
                    _transition_execution(value, "INTERRUPTION_UNCONFIRMED"),
                    _stop_current_task(value, "INTERRUPTION_UNCONFIRMED"),
                ),
            )
        self.store.update(
            execution_id,
            "budget.tracking_closed",
            {"reason": "execution_reconciled", "confirmed": True},
            lambda value: _record_budget_close(
                value,
                "CLOSED" if value["state"] == "COMPLETED" else "PAUSED",
                "execution_reconciled",
            ),
        )
        current = self.get(execution_id)
        if unresolved:
            return current
        if current["state"] != "COMPLETED":
            return self.store.update(
                execution_id,
                "execution.reconciled_paused",
                {"last_validated_sha": current["last_validated_sha"]},
                lambda value: (
                    _transition_execution(value, "PAUSED"),
                    value.update({"stop_reason": None}),
                ),
            )
        return current

    def recover_abandoned(self) -> None:
        """Block records that looked live after a process restart; never auto-resume."""
        try:
            with self.store.active_lease():
                for folder in self.store.root.iterdir():
                    if not folder.is_dir() or not ID_PATTERN.fullmatch(folder.name):
                        continue
                    state_path = folder / "state.json"
                    if not state_path.exists():
                        continue
                    stored = AtomicJsonStore(
                        state_path, default_factory=_default_state, validator=_validate_store
                    )
                    envelope = stored.read()
                    state = envelope["state"]
                    if not isinstance(state, dict):
                        continue
                    last_event = self.store._last_event_sequence(folder.name)
                    if state["state"] not in ACTIVE_STATES and last_event == envelope["sequence"]:
                        continue
                    lock_path = folder / ".event-state.lock"
                    fd = os.open(
                        lock_path,
                        os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
                        0o600,
                    )
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX)
                        timestamp = _now()
                        _transition_execution(state, "RECOVERY_REQUIRED")
                        state["stop_reason"] = "process_restart_requires_reconciliation"
                        state["updated_at"] = timestamp
                        sequence = max(last_event, envelope["sequence"]) + 1
                        self.store._append_event(
                            folder.name,
                            {
                                "schema_version": 1,
                                "sequence": sequence,
                                "timestamp": timestamp,
                                "execution_id": folder.name,
                                "event": "execution.recovery_required",
                                "state": "RECOVERY_REQUIRED",
                                "details": {"reason": state["stop_reason"]},
                            },
                        )
                        stored.replace({"schema_version": 1, "sequence": sequence, "state": state})
                    finally:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                        os.close(fd)
        except ExecutionError:
            # A different process owns the supervisor lease; leave its state alone.
            return

    async def reconcile_startup(self) -> None:
        """Close quota admission for every recovered execution before serving requests."""
        for folder in self.store.root.iterdir():
            if not folder.is_dir() or not ID_PATTERN.fullmatch(folder.name):
                continue
            try:
                state = self.get(folder.name)
            except ExecutionError, StorageError, KeyError:
                continue
            if state["state"] != "RECOVERY_REQUIRED":
                continue
            await self._close_budget_tracking(
                folder.name, "execution_process_restart_requires_reconciliation", terminal=False
            )

    def start_live(self, _execution_id: str) -> None:
        raise AutonomyDisabledError(
            "live autonomous inference is disabled pending human risk authorization"
        )

    async def resume(self, execution_id: str) -> dict[str, Any]:
        state = self.get(execution_id)
        _assert_authorization_integrity(state)
        if state["state"] != "PAUSED":
            raise ExecutionError("only a confirmed paused execution can be resumed")
        if state["current_milestone"] is not None or state["current_task"] is not None:
            self.store.update(
                execution_id,
                "execution.recovery_required",
                {"reason": "pause_during_task_requires_reconciliation"},
                lambda current: (
                    _transition_execution(current, "RECOVERY_REQUIRED"),
                    current.update({"stop_reason": "pause_during_task_requires_reconciliation"}),
                ),
            )
            raise ExecutionError("paused task state requires reconciliation before resuming")
        info = self.git.inspect(self.git.inspect_repository(Path(state["worktree_path"])))
        if info["head_sha"] != state["last_validated_sha"] or not info["working_tree"]["clean"]:
            raise ExecutionError("worktree must be reconciled before resuming")
        quota = await self.quotas.resume(execution_id)
        if quota.get("status") != "READY":
            raise ExecutionError("quota supervisor did not durably reopen admission")
        resumed = self.store.update(
            execution_id,
            "execution.resume_authorized",
            {"last_validated_sha": state["last_validated_sha"]},
            lambda current: (
                _transition_execution(current, "READY"),
                current.update({"stop_reason": None}),
                _record_budget_close(current, "OPEN", "manual_resume"),
            ),
        )
        self._memory_blocked.discard(execution_id)
        return resumed

    async def simulate(self, execution_id: str, script: SimulationScript) -> dict[str, Any]:
        """Exercise the complete supervisor using data-only role outputs and real Git."""
        if not isinstance(script, SimulationScript):
            raise AutonomyDisabledError("only the versioned data-only simulation is supported")
        with self.store.active_lease():
            return await self._simulate_locked(execution_id, script)

    async def _simulate_locked(self, execution_id: str, script: SimulationScript) -> dict[str, Any]:
        state = self.get(execution_id)
        if state["state"] != "READY" or state["mode"] != "simulation":
            raise ExecutionError("only an explicitly authorized simulation can start")
        if set(script.milestones) != set(state["milestone_order"]):
            raise ExecutionError("simulation must supply one output for every authorized milestone")
        await self._preflight(state)
        self.store.update(
            execution_id,
            "execution.started",
            {"mode": "simulation"},
            lambda current: _transition_execution(current, "RUNNING"),
        )
        try:
            for milestone_id in state["milestone_order"]:
                current = self.get(execution_id)
                if milestone_id in current["completed_milestones"]:
                    continue
                milestone = current["milestones"][milestone_id]
                if any(
                    dep not in current["completed_milestones"] for dep in milestone["depends_on"]
                ):
                    raise ExecutionError("milestone dependencies are not completed")
                await self._run_milestone(
                    execution_id, milestone_id, script.milestones[milestone_id]
                )
            current = self.get(execution_id)
            if len(current["completed_milestones"]) != len(current["milestone_order"]):
                raise ExecutionError("not all plan milestones reached a verified completion")
            if current["authorization"]["policy"]["allow_publish"]:
                await self._publish(execution_id)
            else:
                self.store.update(
                    execution_id,
                    "execution.completed",
                    {"last_validated_sha": current["last_validated_sha"]},
                    lambda value: _transition_execution(value, "COMPLETED"),
                )
            await self._close_budget_tracking(execution_id, "execution_completed", terminal=True)
            return self.get(execution_id)
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                await self._block_after_interruption(execution_id, "supervisor_cancelled")
                raise
            latest = self.get(execution_id)
            if latest["state"] not in {
                "BLOCKED",
                "FAILED",
                "PUBLICATION_PENDING",
                "RECOVERY_REQUIRED",
                "INTERRUPTION_UNCONFIRMED",
                "PAUSED",
                "STOPPING",
            }:
                status = (
                    "BLOCKED" if isinstance(exc, (ExecutionError, BudgetPolicyError)) else "FAILED"
                )
                reason = _safe_error(exc)
                self.store.update(
                    execution_id,
                    "execution.stopped",
                    {"reason": reason},
                    lambda value, saved_reason=reason, saved_status=status: (
                        _transition_execution(value, saved_status),
                        _fail_current_task(
                            value, "BLOCKED" if saved_status == "BLOCKED" else "FAILED"
                        ),
                        value.update({"stop_reason": saved_reason}),
                    ),
                )
            latest = self.get(execution_id)
            if latest["state"] in {
                "BLOCKED",
                "FAILED",
                "PUBLICATION_PENDING",
                "RECOVERY_REQUIRED",
            }:
                await self._close_budget_tracking(
                    execution_id, latest.get("stop_reason") or "execution_stopped", terminal=True
                )
            raise

    async def _close_budget_tracking(
        self, execution_id: str, reason: str, *, terminal: bool
    ) -> dict[str, Any]:
        try:
            quota = await self.quotas.request_stop(execution_id, reason)
            confirmed = (
                quota.get("status") == "PAUSED"
                and quota.get("interruption", {}).get("confirmed") is True
            )
        except Exception:
            quota = {"status": "UNCONFIRMED"}
            confirmed = False
        status = ("CLOSED" if terminal else "PAUSED") if confirmed else "UNCONFIRMED"
        try:
            return self.store.update(
                execution_id,
                "budget.tracking_closed" if confirmed else "budget.close_unconfirmed",
                {"reason": reason, "confirmed": confirmed, "quota_status": quota.get("status")},
                lambda state: _record_budget_close(state, status, reason),
            )
        except StorageError, ExecutionError:
            # The current execution status already prevents admission. A failed
            # write is surfaced by the JSONL/event sequence integrity check later.
            raise

    async def _preflight(self, state: dict[str, Any]) -> None:
        current = self.get(state["execution_id"])
        _assert_authorization_integrity(current)
        if current["execution_id"] in self._memory_blocked:
            raise ExecutionError("execution is blocked in memory pending durable reconciliation")
        if current["state"] not in {"READY", "RUNNING"}:
            raise ExecutionError("execution admission is closed")
        plan = self._load_plan(current)
        if plan.plan_hash != current["plan"]["bindings"]["plan_hash"]:
            raise ExecutionError("execution plan no longer matches its human authorization")
        project = self.projects.get(current["project_id"])
        if str(project.common_git_dir) != current["plan"]["bindings"]["repository"]:
            raise ExecutionError("registered repository no longer matches execution authorization")
        prep = self.preparations.get_preparation(current["preparation_id"])
        if (
            prep["project_id"] != current["project_id"]
            or prep["worktree_path"] != current["worktree_path"]
            or prep["proposal"]["target_branch"] != current["branch"]
            or prep["proposal"]["base_sha"] != current["base_sha"]
            or prep["proposal"]["remote"] != current["remote"]
        ):
            raise ExecutionError("prepared worktree identity no longer matches authorization")
        identity = self.git.inspect_repository(Path(current["worktree_path"]))
        git = self.git.inspect(identity)
        if (
            str(identity.common_git_dir) != current["plan"]["bindings"]["repository"]
            or git["current_branch"] != current["branch"]
            or git["head_sha"] != current["last_validated_sha"]
        ):
            raise ExecutionError("worktree branch or base changed after authorization")
        quota = await self.quotas.status(refresh_if_stale=True)
        record = self.quotas.execution(state["execution_id"])
        if (
            not quota.get("available")
            or quota.get("ordinary_usage_allowed") is not True
            or record.get("status") not in {"READY", "RUNNING"}
            or record.get("current_authorization_id")
            != state["plan"]["bindings"]["budget_authorization_id"]
        ):
            raise BudgetPolicyError("fresh quota and the bound budget authorization are required")

    async def _run_milestone(
        self, execution_id: str, milestone_id: str, simulation: SimulationMilestone
    ) -> None:
        state = self.get(execution_id)
        milestone = state["milestones"][milestone_id]
        spec = self._load_plan(state)
        plan_milestone = next(
            item for item in spec.manifest["milestones"] if item["id"] == milestone_id
        )
        spec_text = spec.files[plan_milestone["specification"]].decode("utf-8")
        criteria = milestone["criteria"]
        scope_policy = MilestoneScope.model_validate(
            state["authorization"]["policy"]["milestones"][milestone_id]
        )
        worktree = Path(state["worktree_path"])
        identity = self.git.inspect_repository(worktree)
        initial_git = self.git.inspect(identity)
        if (
            initial_git["head_sha"] != state["last_validated_sha"]
            or not initial_git["working_tree"]["clean"]
        ):
            raise ExecutionError("worktree must be clean at the last validated SHA")
        self.store.update(
            execution_id,
            "milestone.ready",
            {"milestone_id": milestone_id},
            lambda current: (
                _set_milestone(current, milestone_id, "READY"),
                current.update({"current_milestone": milestone_id}),
            ),
        )
        self._record_continuity(
            execution_id,
            milestone_id,
            ContractRole.ORCHESTRATOR,
            f"Plan {milestone['title']} against its original specification and criteria.",
            pending_work=["propose one authorized Implementer task"],
            evidence_refs=[f"git:{state['last_validated_sha']}"],
            recovery_state="new Orchestrator context for this milestone",
        )

        task_id = f"{milestone_id[:48]}.implementation"
        orchestrator_session = _simulation_session(execution_id, milestone_id, "orchestrator")
        self.store.update(
            execution_id,
            "role.session_created",
            {
                "milestone_id": milestone_id,
                "role": "orchestrator",
                "session_ref": orchestrator_session,
            },
            lambda current: _append_session(
                current, orchestrator_session, milestone_id, "orchestrator"
            ),
        )
        before_orchestrator = snapshot_worktree(self.git, worktree)
        self.store.update(
            execution_id,
            "milestone.orchestrating",
            {"milestone_id": milestone_id},
            lambda current: _set_milestone(current, milestone_id, "ORCHESTRATING"),
        )
        _write_simulated_files(worktree, simulation.orchestrator_files)
        after_orchestrator = snapshot_worktree(self.git, worktree)
        _compare_role_scope(
            "orchestrator", before_orchestrator, after_orchestrator, authorized_paths=frozenset()
        )
        await self._preflight(self.get(execution_id))
        task_json = simulation.task_proposal or _default_task_proposal(
            state,
            milestone_id,
            task_id,
            scope_policy,
            criteria,
            spec_text,
            plan_milestone["specification"],
            milestone["initial_efforts"]["implementer"],
        )
        if task_json.get("requesting_role") != ContractRole.ORCHESTRATOR.value:
            raise ExecutionError("only an authorized Orchestrator can propose a task")
        task_json = {**task_json, "requesting_role": ContractRole.ORCHESTRATOR}
        task = TaskRequest.model_validate(task_json)
        permission = ContractPermission(
            approval_policy="never",
            sandbox="workspace-write",
            network_access=False,
            additional_roots=[],
            allow_publish=False,
        )
        effort = milestone["initial_efforts"]["implementer"]
        authorization = TaskAuthorization(
            execution_id=execution_id,
            milestone_id=milestone_id,
            allowed_task_ids=[task.task_id],
            authorized_scope=scope_policy.implementer_paths,
            authorized_acceptance_criteria=[item["id"] for item in criteria],
            required_constraints=["no-recursive-delegation", "no-publication"],
            allowed_deliverables=scope_policy.deliverables,
            recipient_role="implementer",
            base_sha=state["last_validated_sha"],
            workspace=str(worktree.resolve(strict=True)),
            effort=effort,
            permission=permission,
            authorized_references=[plan_milestone["specification"]],
        )
        try:
            validate_task_authorization(task, authorization)
        except ValueError as exc:
            raise ExecutionError("Orchestrator task proposal exceeds its authorization") from exc
        if set(task.acceptance_criteria) != {item["id"] for item in criteria}:
            raise ExecutionError("Orchestrator cannot replace or omit original acceptance criteria")
        if task.scope != scope_policy.implementer_paths:
            raise ExecutionError("Orchestrator task scope must match the human-approved scope")
        self.store.update(
            execution_id,
            "task.authorized",
            {"milestone_id": milestone_id, "task_id": task.task_id},
            lambda current: _authorize_task(current, task),
        )
        self._record_continuity(
            execution_id,
            milestone_id,
            ContractRole.IMPLEMENTER,
            task.objective,
            pending_work=[f"implement and verify: {item['id']}" for item in criteria],
            evidence_refs=[plan_milestone["specification"], f"git:{state['last_validated_sha']}"],
            recovery_state=f"task {task.task_id} authorized at the current base SHA",
        )
        attempt = 0
        max_corrections = state["authorization"]["policy"]["max_correction_cycles"]
        while True:
            await self._preflight(self.get(execution_id))
            task_snapshot = snapshot_worktree(self.git, worktree)
            implementer_session = _simulation_session(execution_id, milestone_id, "implementer")
            self.store.update(
                execution_id,
                "role.session_created",
                {
                    "milestone_id": milestone_id,
                    "role": "implementer",
                    "session_ref": implementer_session,
                },
                lambda current: _append_session(
                    current, implementer_session, milestone_id, "implementer"
                ),
            )
            self.store.update(
                execution_id,
                "milestone.implementing" if attempt == 0 else "milestone.correcting",
                {"milestone_id": milestone_id, "attempt": attempt},
                lambda current: (
                    _set_milestone(
                        current, milestone_id, "IMPLEMENTING" if attempt == 0 else "CORRECTING"
                    ),
                    _transition_task(
                        current, "IMPLEMENTING" if attempt == 0 else "CORRECTING"
                    ),
                ),
            )
            revision = simulation.implementation_revisions[
                min(attempt, len(simulation.implementation_revisions) - 1)
            ]
            _write_simulated_files(worktree, revision)
            interim = snapshot_worktree(self.git, worktree)
            _compare_role_scope(
                "implementer",
                task_snapshot,
                interim,
                authorized_paths=frozenset(scope_policy.implementer_paths),
            )
            deliverables = check_deliverables(worktree, tuple(task.expected_deliverables))
            if not deliverables["complete"]:
                raise ExecutionError("authorized implementation deliverables are missing")
            result = ImplementerResult(
                schema_version="1.0",
                execution_id=execution_id,
                milestone_id=milestone_id,
                task_id=task.task_id,
                work_summary=f"Simulation implemented {len(revision)} authorized file(s).",
                changed_files=sorted(revision),
                checks=[],
                continuity="",
            )
            self.store.write_result(
                execution_id,
                f"implementer-{milestone_id}-{attempt}.json",
                result.model_dump(mode="json"),
            )
            self.store.update(
                execution_id,
                "implementer.completed",
                {
                    "milestone_id": milestone_id,
                    "attempt": attempt,
                    "changed_paths": sorted(revision),
                },
                lambda current: current["attempts"].append(
                    {
                        "milestone_id": milestone_id,
                        "attempt": attempt,
                        "implementer_session": implementer_session,
                        "result": "completed",
                        "changed_paths": sorted(revision),
                        "tree_sha": interim.tree_sha,
                    }
                ),
            )
            self.store.update(
                execution_id,
                "task.implementation_completed",
                {"milestone_id": milestone_id, "task_id": task.task_id, "attempt": attempt},
                lambda current: _transition_task(current, "VALIDATING"),
            )
            self._record_continuity(
                execution_id,
                milestone_id,
                ContractRole.VALIDATOR,
                f"Independently review {milestone['title']} against the original criteria.",
                completed_work=[f"changed path: {path}" for path in sorted(revision)],
                pending_work=["inspect the worktree and run required checks"],
                evidence_refs=[f"git/tree:{interim.tree_sha}", plan_milestone["specification"]],
                recovery_state="Validator receives no Implementer conversation or narrative",
            )
            checks: list[dict[str, Any]] = []
            await self._preflight(self.get(execution_id))
            validator_session = _simulation_session(execution_id, milestone_id, "validator")
            self.store.update(
                execution_id,
                "role.session_created",
                {
                    "milestone_id": milestone_id,
                    "role": "validator",
                    "session_ref": validator_session,
                },
                lambda current: _append_session(
                    current, validator_session, milestone_id, "validator"
                ),
            )
            validator_auth = TaskAuthorization(
                execution_id=execution_id,
                milestone_id=milestone_id,
                allowed_task_ids=[f"{milestone_id[:53]}.validation"],
                authorized_scope=scope_policy.validator_evidence_paths,
                authorized_acceptance_criteria=[item["id"] for item in criteria],
                allowed_deliverables=scope_policy.validator_evidence_paths,
                recipient_role="validator",
                base_sha=state["last_validated_sha"],
                workspace=str(worktree.resolve(strict=True)),
                effort=milestone["initial_efforts"]["validator"],
                permission=permission,
                authorized_references=[plan_milestone["specification"]],
            )
            validator_task = TaskRequest(
                schema_version="1.0",
                execution_id=execution_id,
                milestone_id=milestone_id,
                task_id=f"{milestone_id[:53]}.validation",
                requesting_role=ContractRole.ORCHESTRATOR,
                recipient_role="validator",
                objective=(
                    f"Independently verify {milestone['title']} against the original criteria."
                ),
                scope=validator_auth.authorized_scope,
                constraints=["no-production-writes", "no-publication"],
                acceptance_criteria=[item["id"] for item in criteria],
                references=[plan_milestone["specification"]],
                base_sha=state["last_validated_sha"],
                workspace=str(worktree.resolve(strict=True)),
                effort=validator_auth.effort,
                permission=permission,
                expected_deliverables=validator_auth.allowed_deliverables,
            )
            validate_task_authorization(validator_task, validator_auth)
            # Deliberately pass no implementer narrative or conversation to Validator.
            validator_before = snapshot_worktree(self.git, worktree)
            _write_simulated_files(worktree, simulation.validator_files)
            validator_after = snapshot_worktree(self.git, worktree)
            _compare_role_scope(
                "validator",
                validator_before,
                validator_after,
                authorized_paths=frozenset(scope_policy.validator_evidence_paths),
            )
            review_snapshot = validator_after
            self.store.update(
                execution_id,
                "milestone.validating",
                {
                    "milestone_id": milestone_id,
                    "attempt": attempt,
                    "tree_sha": review_snapshot.tree_sha,
                },
                lambda current: _set_milestone(current, milestone_id, "VALIDATING"),
            )
            checks = await self._run_checks(
                execution_id, state, milestone_id, plan_milestone, review_snapshot.tree_sha
            )
            await self._preflight(self.get(execution_id))
            objective_ref = f"artifact:objective-{milestone_id}-{attempt}"
            self.store.write_result(
                execution_id,
                f"objective-{milestone_id}-{attempt}.json",
                {
                    "milestone_id": milestone_id,
                    "tree_sha": review_snapshot.tree_sha,
                    "criteria": criteria,
                    "checks": checks,
                },
            )
            try:
                validator_output = _simulation_validator_result(
                    execution_id=execution_id,
                    milestone_id=milestone_id,
                    task_id=validator_task.task_id,
                    reviewed_tree_sha=review_snapshot.tree_sha,
                    criteria=criteria,
                    checks=checks,
                    simulation=simulation,
                    attempt=attempt,
                    objective_ref=objective_ref,
                )
            except ValueError as exc:
                raise ExecutionError(
                    "Validator result does not satisfy its output contract"
                ) from exc
            available_refs = {f"command:{item['command_id']}" for item in checks}
            available_refs.add(objective_ref)
            validator_ref = self.store.write_result(
                execution_id,
                f"validator-{milestone_id}-{attempt}.json",
                validator_output.model_dump(mode="json"),
            )
            available_refs.add(validator_ref)
            assessment = assess_validator_approval(
                validator_output,
                execution_id=execution_id,
                milestone_id=milestone_id,
                task_id=validator_task.task_id,
                current_tree_sha=review_snapshot.tree_sha,
                required_criterion_ids={item["id"] for item in criteria},
                required_check_ids=set(milestone["required_checks"]),
                verified_checks={
                    item["command_id"]: CommandEvidence.model_validate(
                        {key: value for key, value in item.items() if key != "tree_sha"}
                    )
                    for item in checks
                },
                available_evidence_refs=available_refs,
            )
            self.store.update(
                execution_id,
                "validator.result",
                {
                    "milestone_id": milestone_id,
                    "attempt": attempt,
                    "verdict": validator_output.verdict.value,
                    "tree_sha": review_snapshot.tree_sha,
                    "approval_ready": assessment.approval_ready,
                },
                lambda current: current["findings"].extend(
                    finding.model_dump(mode="json") for finding in validator_output.findings
                ),
            )
            self.store.update(
                execution_id,
                "task.validation_completed",
                {
                    "milestone_id": milestone_id,
                    "task_id": task.task_id,
                    "attempt": attempt,
                    "tree_sha": review_snapshot.tree_sha,
                    "approval_ready": assessment.approval_ready,
                },
                lambda current: _transition_task(
                    current,
                    "CHECKPOINTING"
                    if assessment.approval_ready
                    else "CORRECTION_REQUIRED"
                    if validator_output.verdict == ValidatorVerdict.CHANGES_REQUIRED
                    and attempt < max_corrections
                    else "BLOCKED",
                ),
            )
            self._record_continuity(
                execution_id,
                milestone_id,
                ContractRole.ORCHESTRATOR,
                f"Coordinate the next deterministic step for {milestone['title']}.",
                completed_work=[f"Validator verdict: {validator_output.verdict.value}"],
                pending_work=(
                    ["request a bounded correction"]
                    if validator_output.verdict == ValidatorVerdict.CHANGES_REQUIRED
                    else ["checkpoint the exact approved tree"]
                    if assessment.approval_ready
                    else ["block and report missing criteria or evidence"]
                ),
                findings=[finding.finding_id for finding in validator_output.findings],
                evidence_refs=validator_output.evidence_refs,
                recovery_state=f"reviewed tree SHA {review_snapshot.tree_sha}",
            )
            if assessment.approval_ready:
                await self._checkpoint(execution_id, milestone_id, review_snapshot.tree_sha)
                return
            if (
                validator_output.verdict == ValidatorVerdict.CHANGES_REQUIRED
                and attempt < max_corrections
            ):
                attempt += 1
                continue
            reason = "validator approval gate failed: " + ", ".join(
                [
                    *assessment.missing_criteria,
                    *assessment.missing_checks,
                    *assessment.unknown_evidence_refs,
                ]
                or [validator_output.verdict.value]
            )
            self.store.update(
                execution_id,
                "milestone.blocked",
                {"milestone_id": milestone_id, "reason": reason},
                lambda current: _set_milestone_and_execution(
                    current, milestone_id, "BLOCKED", "BLOCKED", reason
                ),
            )
            raise ExecutionError(reason)

    async def _run_checks(
        self,
        execution_id: str,
        state: dict[str, Any],
        milestone_id: str,
        plan_milestone: dict[str, Any],
        expected_tree_sha: str,
    ) -> list[dict[str, Any]]:
        policy = state["authorization"]["policy"]
        approved = set(policy["approved_command_ids"].get(milestone_id, []))
        recorded: list[dict[str, Any]] = []
        workspace = Path(state["worktree_path"])
        commands = plan_milestone.get("validation", {}).get("commands", [])
        for command in commands:
            if command["id"] not in approved:
                continue
            try:
                argv = tuple(shlex.split(command["command"], posix=True))
                authorized = authorize_check(
                    workspace=workspace,
                    command_id=command["id"],
                    argv=argv,
                    cwd=command["cwd"],
                    timeout_seconds=command["timeout_seconds"],
                    approved_commands=frozenset({argv}),
                    required=command["required"],
                )
                evidence = await asyncio.to_thread(run_authorized_check, authorized)
            except (ValueError, CheckExecutionError) as exc:
                raise ExecutionError("an authorized validation command could not complete") from exc
            before = self.git.inspect(self.git.inspect_repository(workspace))
            if before["head_sha"] != state["last_validated_sha"]:
                raise ExecutionError("validation command changed the worktree HEAD")
            after = snapshot_worktree(self.git, workspace)
            if after.tree_sha != expected_tree_sha:
                raise ExecutionError("validation command changed the reviewed worktree tree")
            if evidence["exit_code"] != 0 and command["required"]:
                self.store.update(
                    execution_id,
                    "validation.failed",
                    {
                        "milestone_id": milestone_id,
                        "command_id": command["id"],
                        "exit_code": evidence["exit_code"],
                    },
                    lambda current: (
                        _set_milestone_and_execution(
                            current, milestone_id, "FAILED", "BLOCKED", "required_validation_failed"
                        ),
                        _transition_task(current, "FAILED"),
                    ),
                )
                raise ExecutionError("required validation command failed")
            check_row = {**evidence, "tree_sha": expected_tree_sha}
            recorded.append(evidence)
            self.store.update(
                execution_id,
                "validation.completed",
                {
                    "milestone_id": milestone_id,
                    "command_id": command["id"],
                    "exit_code": evidence["exit_code"],
                    "tree_sha": expected_tree_sha,
                },
                lambda current: current["checks"].append(check_row),
            )
        return recorded

    async def _checkpoint(
        self, execution_id: str, milestone_id: str, approved_tree_sha: str
    ) -> None:
        state = self.get(execution_id)
        workspace = Path(state["worktree_path"])
        identity = self.git.inspect_repository(workspace)
        info = self.git.inspect(identity)
        if info["head_sha"] != state["last_validated_sha"]:
            raise ExecutionError("worktree changed after Validator approval")
        changed = sorted({item["path"] for item in info["working_tree"]["changes"]})
        if changed:
            preview = self.preparations.checkpoint_preview(
                state["preparation_id"], changed, f"Implement {milestone_id}"
            )
            if preview["tree_sha"] != approved_tree_sha:
                raise ExecutionError("checkpoint tree differs from the approved Validator tree")
            intent = {
                "kind": "checkpoint",
                "milestone_id": milestone_id,
                "head_sha": preview["head_sha"],
                "tree_sha": approved_tree_sha,
                "files": changed,
                "message": f"Implement {milestone_id}",
                "authorization_digest": preview["authorization_digest"],
                "status": "pending",
            }
            self.store.update(
                execution_id,
                "milestone.checkpointing",
                {"milestone_id": milestone_id, "tree_sha": approved_tree_sha},
                lambda current: _set_milestone(current, milestone_id, "CHECKPOINTING"),
            )
            self.store.update(
                execution_id,
                "git.checkpoint_intent",
                {"milestone_id": milestone_id, "tree_sha": approved_tree_sha},
                lambda current: current["git_intents"].append(intent),
            )
            try:
                checkpoint = self.preparations.create_checkpoint(
                    state["preparation_id"],
                    files=changed,
                    message=f"Implement {milestone_id}",
                    authorization_digest=preview["authorization_digest"],
                )
            except PreparationError as exc:
                self.store.update(
                    execution_id,
                    "git.checkpoint_ambiguous",
                    {"milestone_id": milestone_id},
                    lambda current: (
                        _transition_execution(current, "RECOVERY_REQUIRED"),
                        current.update({"stop_reason": "checkpoint_outcome_ambiguous"}),
                    ),
                )
                raise ExecutionError(
                    "checkpoint requires reconciliation; it was not repeated"
                ) from exc
            actual_tree = self.git.tree_sha(identity.checkout_root, checkpoint["commit_sha"])
            if actual_tree != approved_tree_sha:
                self.store.update(
                    execution_id,
                    "git.checkpoint_mismatch",
                    {"milestone_id": milestone_id, "commit_sha": checkpoint["commit_sha"]},
                    lambda current: (
                        _transition_execution(current, "RECOVERY_REQUIRED"),
                        current.update({"stop_reason": "checkpoint_tree_mismatch"}),
                    ),
                )
                raise ExecutionError("created checkpoint tree differs from Validator approval")
            post_commit = self.git.inspect(identity)
            if (
                post_commit["head_sha"] != checkpoint["commit_sha"]
                or not post_commit["working_tree"]["clean"]
            ):
                self.store.update(
                    execution_id,
                    "git.checkpoint_worktree_requires_recovery",
                    {"milestone_id": milestone_id, "commit_sha": checkpoint["commit_sha"]},
                    lambda current: (
                        _transition_execution(current, "RECOVERY_REQUIRED"),
                        current.update({"stop_reason": "worktree_changed_during_checkpoint"}),
                    ),
                )
                raise ExecutionError(
                    "checkpoint tree was committed but the worktree requires reconciliation"
                )
            try:
                self.store.update(
                    execution_id,
                    "git.checkpoint_created",
                    {
                        "milestone_id": milestone_id,
                        "commit_sha": checkpoint["commit_sha"],
                        "tree_sha": actual_tree,
                    },
                    lambda current: _finish_checkpoint(
                        current, milestone_id, checkpoint, actual_tree
                    ),
                )
            except StorageError as exc:
                self.store.update(
                    execution_id,
                    "git.checkpoint_state_requires_reconciliation",
                    {"milestone_id": milestone_id},
                    lambda current: (
                        _transition_execution(current, "RECOVERY_REQUIRED"),
                        current.update({"stop_reason": "checkpoint_commit_persist_not_confirmed"}),
                    ),
                )
                raise ExecutionError(
                    "checkpoint exists but execution state requires reconciliation"
                ) from exc
            return
        self.store.update(
            execution_id,
            "milestone.completed_without_changes",
            {"milestone_id": milestone_id, "tree_sha": approved_tree_sha},
            lambda current: _complete_milestone(
                current, milestone_id, current["last_validated_sha"], None, approved_tree_sha
            ),
        )

    async def _publish(self, execution_id: str) -> None:
        state = self.get(execution_id)
        _assert_authorization_integrity(state)
        if not state["authorization"]["policy"]["allow_publish"]:
            raise ExecutionError("publication was not explicitly authorized")
        if len(state["completed_milestones"]) != len(state["milestone_order"]):
            raise ExecutionError("publication requires all milestones to pass")
        await self._preflight(state)
        info = self.git.inspect(self.git.inspect_repository(Path(state["worktree_path"])))
        if info["head_sha"] != state["last_validated_sha"] or not info["working_tree"]["clean"]:
            raise ExecutionError("publication requires the exact clean approved worktree")
        self.store.update(
            execution_id,
            "publication.pending",
            {"branch": state["branch"], "sha": state["last_validated_sha"]},
            lambda current: _record_publication_intent(current),
        )
        try:
            preview = self.preparations.push_preview(state["preparation_id"])
            if preview["local_sha"] != state["last_validated_sha"]:
                raise ExecutionError("push target differs from the last approved checkpoint")
            result = self.preparations.push(
                state["preparation_id"], preview["authorization_digest"]
            )
        except (PreparationError, GitOperationError) as exc:
            self.store.update(
                execution_id,
                "publication.reconciliation_required",
                {"reason": "push_outcome_or_remote_state_unverified"},
                lambda current: current["publication"].update({"state": "RECONCILIATION_REQUIRED"}),
            )
            raise ExecutionError("publication requires remote reconciliation") from exc
        if result["sha"] != state["last_validated_sha"]:
            raise ExecutionError("remote SHA differs from the authorized checkpoint")
        self.store.update(
            execution_id,
            "publication.verified",
            {"branch": result["branch"], "remote_sha": result["sha"]},
            lambda current: _mark_publication_verified(current, result["sha"]),
        )

    async def request_pause(
        self, execution_id: str, reason: str = "manual_pause"
    ) -> dict[str, Any]:
        state = self.get(execution_id)
        if state["state"] not in {"RUNNING", "READY"}:
            raise ExecutionError("execution cannot be paused from its current state")
        # Close admission in this process before attempting durable writes or
        # waiting for the quota supervisor to interrupt its managed sessions.
        self._memory_blocked.add(execution_id)
        try:
            self.store.update(
                execution_id,
                "execution.stopping",
                {"reason": reason},
                lambda current: (
                    _transition_execution(current, "STOPPING"),
                    current.update({"stop_reason": reason}),
                ),
            )
        except Exception:
            # A failed durable stop record must not skip the best-effort
            # interruption of sessions already owned by the quota supervisor.
            try:
                await self.quotas.request_stop(execution_id, reason)
            except Exception:
                pass
            raise
        try:
            quota = await self.quotas.request_stop(execution_id, reason)
        except Exception:
            self.store.update(
                execution_id,
                "budget.close_unconfirmed",
                {"reason": reason},
                lambda current: _record_budget_close(current, "UNCONFIRMED", reason),
            )
            self.store.update(
                execution_id,
                "execution.interruption_unconfirmed",
                {"reason": reason},
                lambda current: (
                    _transition_execution(current, "INTERRUPTION_UNCONFIRMED"),
                    _stop_current_task(current, "INTERRUPTION_UNCONFIRMED"),
                ),
            )
            raise
        confirmed = (
            quota.get("status") == "PAUSED"
            and quota.get("interruption", {}).get("confirmed") is True
        )
        self.store.update(
            execution_id,
            "execution.pause_result",
            {"confirmed": confirmed, "quota_status": quota.get("status")},
            lambda current: (
                _record_budget_close(current, "PAUSED" if confirmed else "UNCONFIRMED", reason),
                _transition_execution(
                    current, "PAUSED" if confirmed else "INTERRUPTION_UNCONFIRMED"
                ),
                _stop_current_task(
                    current, "PAUSED" if confirmed else "INTERRUPTION_UNCONFIRMED"
                ),
            ),
        )
        return self.get(execution_id)

    async def _block_after_interruption(self, execution_id: str, reason: str) -> None:
        self._memory_blocked.add(execution_id)
        try:
            self.store.update(
                execution_id,
                "execution.interrupted",
                {"reason": reason},
                lambda current: _mark_interruption_unconfirmed(current, reason),
            )
            await self._close_budget_tracking(execution_id, reason, terminal=False)
        except Exception:
            return

    def _load_plan(self, state: dict[str, Any]) -> ValidatedPlan:
        _record, plan = self.plans.verify(state["project_id"], state["plan"]["snapshot_id"])
        validated = validate_files(plan.files)
        if (
            plan.plan_hash != state["plan"]["plan_hash"]
            or validated.plan_hash != state["plan"]["plan_hash"]
            or validated.manifest != plan.manifest
        ):
            raise ExecutionError("managed plan snapshot changed after authorization")
        return validated


def _default_task_proposal(
    state: dict[str, Any],
    milestone_id: str,
    task_id: str,
    scope: MilestoneScope,
    criteria: list[dict[str, Any]],
    spec_text: str,
    specification: str,
    initial_effort: str,
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "execution_id": state["execution_id"],
        "milestone_id": milestone_id,
        "task_id": task_id,
        "requesting_role": "orchestrator",
        "recipient_role": "implementer",
        "parent_task_id": None,
        "objective": f"Implement the authorized milestone: {spec_text[:1200]}",
        "scope": scope.implementer_paths,
        "constraints": ["no-recursive-delegation", "no-publication"],
        "acceptance_criteria": [item["id"] for item in criteria],
        "references": [specification],
        "base_sha": state["last_validated_sha"],
        "workspace": state["worktree_path"],
        "model": CODEX_MODEL,
        "effort": initial_effort,
        "permission": {
            "approval_policy": "never",
            "sandbox": "workspace-write",
            "network_access": False,
            "additional_roots": [],
            "allow_publish": False,
            "explicit_full_access_authorization": False,
            "explicit_network_authorization": False,
            "explicit_roots_authorization": False,
        },
        "expected_deliverables": scope.deliverables,
    }


def _simulation_validator_result(
    *,
    execution_id: str,
    milestone_id: str,
    task_id: str,
    reviewed_tree_sha: str,
    criteria: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    simulation: SimulationMilestone,
    attempt: int,
    objective_ref: str,
) -> ValidatorResult:
    verdict = simulation.validator_verdicts[min(attempt, len(simulation.validator_verdicts) - 1)]
    covered = simulation.covered_criteria
    evidence = simulation.reported_evidence_refs
    findings = (
        simulation.findings_by_attempt[min(attempt, len(simulation.findings_by_attempt) - 1)]
        if simulation.findings_by_attempt
        else simulation.findings
    )
    return ValidatorResult(
        schema_version="1.0",
        execution_id=execution_id,
        milestone_id=milestone_id,
        task_id=task_id,
        verdict=verdict,
        reviewed_tree_sha=reviewed_tree_sha,
        criteria_covered=covered or [],
        findings=findings,
        evidence_refs=evidence or [],
    )


def _compare_role_scope(
    role: str,
    before,
    after,
    *,
    authorized_paths: frozenset[str],
) -> dict[str, Any]:
    try:
        return compare_role_scope(role, before, after, authorized_paths=authorized_paths)
    except ValidatorScopeError as exc:
        raise ExecutionError(f"{role.title()} changed paths outside its authorized scope") from exc


def _extract_criteria(milestone_id: str, markdown: str) -> list[dict[str, Any]]:
    criteria: list[dict[str, Any]] = []
    active = False
    for line_number, line in enumerate(markdown.splitlines(), start=1):
        if re.match(r"^#{1,6}\s+.*(?:acceptance|criterios de aceptaci[oó]n)", line, re.I):
            active = True
            continue
        if active and line.startswith("#"):
            break
        if active and re.match(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", line):
            text = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", "", line).strip()
            if text:
                criterion_id = f"{milestone_id}-AC{len(criteria) + 1:02d}"
                if len(criterion_id) > 80:
                    raise ExecutionError("derived acceptance criterion identity is too long")
                criteria.append({"id": criterion_id, "text": text, "line": line_number})
    return criteria


def _plan_commands(plan: ValidatedPlan) -> dict[str, dict[str, dict[str, Any]]]:
    result: dict[str, dict[str, dict[str, Any]]] = {}
    for milestone in plan.manifest["milestones"]:
        entries: dict[str, dict[str, Any]] = {}
        for command in milestone.get("validation", {}).get("commands", []):
            try:
                argv = shlex.split(command["command"], posix=True)
            except ValueError as exc:
                raise ExecutionError("plan validation command cannot be parsed safely") from exc
            if not argv or any("\x00" in item for item in argv):
                raise ExecutionError("plan validation command is empty or invalid")
            entries[command["id"]] = {**command, "argv": argv}
        result[milestone["id"]] = entries
    return result


def _initial_effort(manifest: dict[str, Any], milestone_id: str, role: str) -> str:
    item = next(m for m in manifest["milestones"] if m["id"] == milestone_id)
    override = item.get("reasoning", {}).get(role, {})
    return override.get("initial", manifest["defaults"]["reasoning"][role]["initial"])


def _profile_audit(
    manifest: dict[str, Any],
    milestone: dict[str, Any],
    milestone_id: str,
    role: str,
    execution_id: str,
) -> dict[str, Any]:
    role_enum = AgentRole(role)
    if role_enum == AgentRole.ORCHESTRATOR:
        tags = ("milestone", "delegate")
        sandbox = "read-only"
    elif role_enum == AgentRole.IMPLEMENTER:
        title = milestone["title"].casefold()
        tag = "frontend" if any(word in title for word in ("ui", "front", "visual")) else "backend"
        tags = (tag, "debug")
        sandbox = "workspace-write"
    else:
        tags = ("review", "debug")
        sandbox = "workspace-write"
    profile = resolve_profile(
        role_enum,
        milestone_id,
        manifest,
        supported_reasoning_efforts=ALLOWED_EFFORTS,
        skill_ids=select_skill_ids(role_enum, tags),
        permission=PermissionProfile(sandbox=sandbox),
        execution_id=execution_id,
    )
    return {
        "profile_id": profile.profile_id,
        "role": role,
        "model": profile.model,
        "service_tier": profile.service_tier,
        "initial_effort": profile.initial_effort,
        "max_effort": profile.max_effort,
        "allowed_efforts": sorted(profile.allowed_efforts, key=EFFORT_RANK.__getitem__),
        "effort_effective": None,
        "effort_confirmation": "not_observed_in_simulation",
        "permission_requested": {
            "approval_policy": profile.permission.approval_policy,
            "sandbox": profile.permission.sandbox,
            "network_access": profile.permission.network_access,
            "additional_roots": list(profile.permission.additional_roots),
        },
        "skill_ids": list(profile.skill_ids),
        "skill_bundle_sha256": profile.skill_bundle_sha256,
        "configuration_source": "validated_plan_and_versioned_role_catalog",
    }


def _initial_effort_ledger(
    profiles: dict[str, dict[str, dict[str, Any]]],
) -> dict[str, dict[str, dict[str, Any]]]:
    return {
        milestone_id: {
            role: {
                "initial": profile["initial_effort"],
                "maximum": profile["max_effort"],
                "allowed": list(profile["allowed_efforts"]),
                "current": profile["initial_effort"],
                "escalation_status": "AVAILABLE",
                "reservation": None,
                "history": [],
            }
            for role, profile in role_profiles.items()
        }
        for milestone_id, role_profiles in profiles.items()
    }


def _validate_effort_ledger(
    ledger: Any,
    profiles: dict[str, dict[str, dict[str, Any]]],
    milestone_order: list[str],
) -> None:
    roles = {role.value for role in AgentRole}
    if not isinstance(ledger, dict) or set(ledger) != set(milestone_order):
        raise ValueError("execution effort ledger milestones are invalid")
    for milestone_id in milestone_order:
        milestone_ledger = ledger[milestone_id]
        if not isinstance(milestone_ledger, dict) or set(milestone_ledger) != roles:
            raise ValueError("execution effort ledger roles are invalid")
        for role in roles:
            entry = milestone_ledger[role]
            profile = profiles.get(milestone_id, {}).get(role)
            if not isinstance(profile, dict) or not isinstance(entry, dict) or set(entry) != {
                "initial",
                "maximum",
                "allowed",
                "current",
                "escalation_status",
                "reservation",
                "history",
            }:
                raise ValueError("execution effort ledger entry is invalid")
            allowed = entry["allowed"]
            if (
                not isinstance(allowed, list)
                or not allowed
                or len(allowed) != len(set(allowed))
                or any(item not in ALLOWED_EFFORTS for item in allowed)
                or entry["initial"] != profile.get("initial_effort")
                or entry["maximum"] != profile.get("max_effort")
                or set(allowed) != set(profile.get("allowed_efforts", []))
                or entry["initial"] not in allowed
                or entry["maximum"] not in allowed
                or entry["current"] not in allowed
                or EFFORT_RANK[entry["current"]] < EFFORT_RANK[entry["initial"]]
            ):
                raise ValueError("execution effort authorization does not match its profile")
            status = entry["escalation_status"]
            if status not in {"AVAILABLE", "RESERVED", "USED", "AMBIGUOUS"}:
                raise ValueError("execution effort escalation status is invalid")
            reservation = entry["reservation"]
            if status in {"RESERVED", "AMBIGUOUS"}:
                if (
                    not isinstance(reservation, dict)
                    or set(reservation)
                    != {"operation_id", "requested_effort", "reason", "status", "created_at"}
                    and set(reservation)
                    != {
                        "operation_id",
                        "requested_effort",
                        "reason",
                        "status",
                        "created_at",
                        "updated_at",
                    }
                    or not isinstance(reservation.get("operation_id"), str)
                    or not ID_PATTERN.fullmatch(reservation["operation_id"])
                    or reservation.get("requested_effort") not in allowed
                    or EFFORT_RANK[reservation["requested_effort"]]
                    <= EFFORT_RANK[entry["current"]]
                    or not isinstance(reservation.get("reason"), str)
                    or reservation.get("status")
                    != ("AMBIGUOUS" if status == "AMBIGUOUS" else "PENDING")
                ):
                    raise ValueError("execution effort reservation is invalid")
                _parse_timestamp(reservation["created_at"])
                if "updated_at" in reservation:
                    _parse_timestamp(reservation["updated_at"])
            elif reservation is not None:
                raise ValueError("settled effort ledger retains a reservation")
            if (status == "AVAILABLE" and entry["current"] != entry["initial"]) or (
                status == "USED" and entry["current"] == entry["initial"]
            ):
                raise ValueError("execution effort escalation state is inconsistent")
            if not isinstance(entry["history"], list) or len(entry["history"]) > 256:
                raise ValueError("execution effort history is invalid")


def _write_simulated_files(worktree: Path, files: dict[str, str]) -> None:
    root = worktree.resolve(strict=True)
    for relative, content in files.items():
        _validate_repo_path(relative)
        target = root.joinpath(*PurePosixPath(relative).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        resolved_parent = target.parent.resolve(strict=True)
        try:
            resolved_parent.relative_to(root)
        except ValueError as exc:
            raise ExecutionError("simulation path escapes the authorized worktree") from exc
        if target.is_symlink():
            raise ExecutionError("simulation cannot overwrite a symlink")
        target.write_text(content, encoding="utf-8")


def _simulation_session(execution_id: str, milestone_id: str, role: str) -> str:
    return f"sim:{execution_id}:{milestone_id}:{role}:{uuid4()}"


def _append_session(state: dict[str, Any], session_ref: str, milestone_id: str, role: str) -> None:
    profile = state["role_profiles"][milestone_id][role]
    state["sessions"].append(
        {
            "session_ref": session_ref,
            "milestone_id": milestone_id,
            "role": role,
            "mode": "simulation",
            "model_requested": profile["model"],
            "service_tier_requested": profile["service_tier"],
            "effort_requested": profile["initial_effort"],
            "effort_effective": None,
            "effort_confirmation": "not_observed_in_simulation",
            "permission_requested": profile["permission_requested"],
            "skill_ids": profile["skill_ids"],
            "skill_bundle_sha256": profile["skill_bundle_sha256"],
            "simulated": True,
        }
    )


def _set_milestone(state: dict[str, Any], milestone_id: str, milestone_state: str) -> None:
    if milestone_state not in MILESTONE_STATES:
        raise ExecutionError("invalid milestone transition")
    previous = state["milestones"][milestone_id]["state"]
    allowed = {
        "PENDING": {"READY"},
        "READY": {"ORCHESTRATING", "BLOCKED"},
        "ORCHESTRATING": {"IMPLEMENTING", "BLOCKED"},
        "IMPLEMENTING": {"VALIDATING", "BLOCKED", "FAILED"},
        "VALIDATING": {"CORRECTING", "CHECKPOINTING", "BLOCKED", "FAILED"},
        "CORRECTING": {"VALIDATING", "BLOCKED", "FAILED"},
        "CHECKPOINTING": {"COMPLETED", "BLOCKED", "FAILED"},
        "COMPLETED": set(),
        "BLOCKED": set(),
        "FAILED": set(),
    }
    if milestone_state not in allowed[previous]:
        raise ExecutionError(f"invalid milestone transition {previous} -> {milestone_state}")
    state["milestones"][milestone_id]["state"] = milestone_state


def _set_milestone_and_execution(
    state: dict[str, Any],
    milestone_id: str,
    milestone_state: str,
    execution_state: str,
    reason: str,
) -> None:
    previous = state["milestones"][milestone_id]["state"]
    if (
        milestone_state in MILESTONE_STATES
        and milestone_state in {"BLOCKED", "FAILED"}
        and previous not in {"COMPLETED", "BLOCKED", "FAILED"}
    ):
        state["milestones"][milestone_id]["state"] = milestone_state
    _transition_execution(state, execution_state)
    state["stop_reason"] = reason


def _finish_checkpoint(
    state: dict[str, Any], milestone_id: str, checkpoint: dict[str, Any], tree_sha: str
) -> None:
    for intent in reversed(state["git_intents"]):
        if (
            intent.get("kind") == "checkpoint"
            and intent.get("milestone_id") == milestone_id
            and intent.get("status") == "pending"
        ):
            intent["status"] = "verified"
            intent["commit_sha"] = checkpoint["commit_sha"]
            break
    state["checkpoints"].append({"milestone_id": milestone_id, **checkpoint, "tree_sha": tree_sha})
    _complete_milestone(state, milestone_id, checkpoint["commit_sha"], checkpoint, tree_sha)


def _record_publication_intent(state: dict[str, Any]) -> None:
    intent = {
        "kind": "push",
        "branch": state["branch"],
        "remote": state["remote"],
        "sha": state["last_validated_sha"],
        "status": "pending",
    }
    _transition_execution(state, "PUBLICATION_PENDING")
    state["publication"] = {
        "state": "INTENT_RECORDED",
        "remote_sha": None,
        "intent": intent,
    }
    state["git_intents"].append(intent)


def _record_budget_close(state: dict[str, Any], status: str, reason: str) -> None:
    budget_close = state["budget_close"]
    history = budget_close.setdefault("history", [])
    entry = {"status": status, "reason": _safe_error(reason), "timestamp": _now()}
    if not history or history[-1] != entry:
        history.append(entry)
    if len(history) > 256:
        del history[:-256]
    budget_close.update({"status": status, "reason": _safe_error(reason)})


def _mark_publication_verified(state: dict[str, Any], remote_sha: str) -> None:
    for intent in reversed(state["git_intents"]):
        if intent.get("kind") == "push" and intent.get("status") == "pending":
            intent["status"] = "verified"
            intent["remote_sha"] = remote_sha
            break
    _transition_execution(state, "COMPLETED")
    state["publication"] = {
        "state": "VERIFIED",
        "remote_sha": remote_sha,
        "intent": state["publication"].get("intent"),
    }


def _complete_milestone(
    state: dict[str, Any],
    milestone_id: str,
    sha: str,
    checkpoint: dict[str, Any] | None,
    tree_sha: str,
) -> None:
    if state["milestones"][milestone_id]["state"] != "CHECKPOINTING":
        _set_milestone(state, milestone_id, "CHECKPOINTING")
    _set_milestone(state, milestone_id, "COMPLETED")
    state["last_validated_sha"] = sha
    state["milestones"][milestone_id]["validated_sha"] = sha
    state["milestones"][milestone_id]["validated_tree_sha"] = tree_sha
    state["milestones"][milestone_id]["checkpoint_id"] = (
        checkpoint.get("id") if checkpoint else None
    )
    state["completed_milestones"].append(milestone_id)
    if state["current_task"] is not None:
        if state["current_milestone"] != milestone_id:
            raise ExecutionError("completed milestone does not own the active task")
        _transition_task(state, "COMPLETED")
    milestone = state["milestones"][milestone_id]
    state["continuity"].append(
        ContinuityPacket(
            schema_version="1.0",
            execution_id=state["execution_id"],
            milestone_id=milestone_id,
            role=ContractRole.ORCHESTRATOR,
            objective=f"Continue the approved plan after {milestone['title']}.",
            specification_refs=[milestone["specification"]],
            constraints=["preserve-human-approved-scope", "no-agent-publication"],
            base_sha=sha,
            workspace=state["worktree_path"],
            decisions=[],
            completed_work=["Validator approval gate passed", f"checkpoint SHA {sha}"],
            pending_work=[],
            findings=[],
            evidence_refs=[f"git:{sha}", f"git/tree:{tree_sha}"],
            recovery_state="milestone completed with exact validated tree",
        ).model_dump(mode="json")
    )
    state["current_milestone"] = None
    state["current_task"] = None
    state["current_task_state"] = None


def _transition_execution(state: dict[str, Any], new_state: str) -> None:
    previous = state.get("state")
    if new_state not in EXECUTION_STATES:
        raise ExecutionError("invalid execution state")
    if previous == new_state:
        return
    if new_state not in EXECUTION_TRANSITIONS.get(previous, set()):
        raise ExecutionError(f"invalid execution transition {previous} -> {new_state}")
    state["state"] = new_state


def _authorize_task(state: dict[str, Any], task: TaskRequest) -> None:
    if state["current_task"] is not None or state["current_task_state"] is not None:
        raise ExecutionError("only one task may be active in an execution")
    if any(item["task_id"] == task.task_id for item in state["tasks"]):
        raise ExecutionError("task identity was already used in this execution")
    state["current_milestone"] = task.milestone_id
    state["current_task"] = task.task_id
    state["current_task_state"] = "AUTHORIZED"
    state["tasks"].append(
        {
            "task_id": task.task_id,
            "milestone_id": task.milestone_id,
            "requesting_role": task.requesting_role.value,
            "recipient_role": task.recipient_role,
            "status": "AUTHORIZED",
            "base_sha": task.base_sha,
            "workspace": task.workspace,
            "effort_requested": task.effort,
            "scope": list(task.scope),
            "created_at": _now(),
            "updated_at": _now(),
            "history": ["AUTHORIZED"],
        }
    )


def _transition_task(state: dict[str, Any], new_state: str) -> None:
    task_id = state.get("current_task")
    previous = state.get("current_task_state")
    if task_id is None or previous is None:
        raise ExecutionError("there is no active task to transition")
    if new_state not in TASK_STATES:
        raise ExecutionError("invalid task state")
    if previous != new_state and new_state not in TASK_TRANSITIONS.get(previous, set()):
        raise ExecutionError(f"invalid task transition {previous} -> {new_state}")
    task = next((item for item in reversed(state["tasks"]) if item["task_id"] == task_id), None)
    if task is None:
        raise ExecutionError("active task record is missing")
    task["status"] = new_state
    task["updated_at"] = _now()
    task.setdefault("history", []).append(new_state)
    state["current_task_state"] = new_state


def _stop_current_task(state: dict[str, Any], new_state: str) -> None:
    if state.get("current_task") is None:
        return
    if state.get("current_task_state") in {"COMPLETED", "BLOCKED", "FAILED"}:
        return
    _transition_task(state, new_state)


def _fail_current_task(state: dict[str, Any], new_state: str) -> None:
    if state.get("current_task") is None:
        return
    if state.get("current_task_state") in {"COMPLETED", "BLOCKED", "FAILED"}:
        return
    if new_state not in TASK_TRANSITIONS.get(state["current_task_state"], set()):
        new_state = "BLOCKED"
    _transition_task(state, new_state)


def _mark_interruption_unconfirmed(state: dict[str, Any], reason: str) -> None:
    current = state["state"]
    if current in {"RUNNING", "STOPPING", "PAUSED"}:
        _transition_execution(state, "INTERRUPTION_UNCONFIRMED")
    elif current == "READY":
        _transition_execution(state, "STOPPING")
        _transition_execution(state, "INTERRUPTION_UNCONFIRMED")
    elif current not in {"RECOVERY_REQUIRED", "INTERRUPTION_UNCONFIRMED"}:
        # Do not let a stale stop result overwrite an independently terminal
        # or blocked state.
        return
    _stop_current_task(state, "INTERRUPTION_UNCONFIRMED")
    state["stop_reason"] = _safe_error(reason)


def _assert_authorization_integrity(state: dict[str, Any]) -> None:
    plan = state.get("plan")
    authorization = state.get("authorization")
    if not isinstance(plan, dict) or not isinstance(authorization, dict):
        raise ExecutionError("execution authorization record is invalid")
    bindings = plan.get("bindings")
    digest = authorization.get("digest")
    if not isinstance(bindings, dict) or not isinstance(digest, str):
        raise ExecutionError("execution authorization binding is unavailable")
    calculated = hashlib.sha256(_canonical(bindings)).hexdigest()
    if (
        not hmac.compare_digest(calculated, digest)
        or not hmac.compare_digest(digest, str(plan.get("authorization_digest", "")))
        or bindings.get("execution_id") != state.get("execution_id")
        or bindings.get("project_id") != state.get("project_id")
        or bindings.get("plan_snapshot_id") != plan.get("snapshot_id")
        or bindings.get("plan_hash") != plan.get("plan_hash")
        or bindings.get("preparation_id") != state.get("preparation_id")
        or bindings.get("branch") != state.get("branch")
        or bindings.get("base_sha") != state.get("base_sha")
        or bindings.get("worktree_path") != state.get("worktree_path")
        or bindings.get("remote") != state.get("remote")
        or bindings.get("role_profiles") != state.get("role_profiles")
        or bindings.get("policy") != authorization.get("policy")
        or state.get("mode") != "simulation"
    ):
        raise ExecutionError("execution state differs from its human-authorized binding")
    required_permissions = {
        "approval_policy": "never",
        "orchestrator_sandbox": "read-only",
        "implementer_sandbox": "workspace-write",
        "validator_sandbox": "workspace-write",
        "network_access": False,
        "additional_roots": [],
        "native_delegation": "disabled-at-process-and-thread-requested",
        "allow_publish_in_agent_session": False,
    }
    if bindings.get("permissions") != required_permissions:
        raise ExecutionError("execution permission binding differs from the supported profile")


def _validate_repo_path(path: str) -> None:
    if (
        not isinstance(path, str)
        or not path
        or len(path) > 512
        or path.startswith("/")
        or "\\" in path
        or "\x00" in path
        or any(part in {"", ".", "..", ".git", ".gitmodules"} for part in path.split("/"))
    ):
        raise ValueError("execution scope path is unsafe")


def _is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        result = value[:6000]
        for pattern in SECRET_TEXT_PATTERNS:
            result = pattern.sub("[REDACTED]", result)
        return result
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value[:2048]]
    if isinstance(value, dict):
        forbidden = {"prompt", "conversation", "transcript", "credential", "token", "payload"}
        return {
            str(key)[:128]: _sanitize_value(item)
            for key, item in list(value.items())[:2048]
            if str(key).casefold() not in forbidden
        }
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:1000]


def _atomic_write(path: Path, payload: bytes) -> None:
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    fd = -1
    try:
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            fd = -1
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        raise StorageError("execution result could not be persisted") from exc
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _parse_timestamp(value: Any) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError("execution timestamp is invalid")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("execution timestamp must include a timezone")


def _safe_error(exc: BaseException) -> str:
    return _sanitize_value(str(exc)) or type(exc).__name__
