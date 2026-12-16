"""Strict, versioned task and result contracts for supervised sessions."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_studio.agents.configuration import (
    ALLOWED_EFFORTS,
    CODEX_MODEL,
    MILESTONE_ID_PATTERN,
)


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ContractRole(StrEnum):
    ORCHESTRATOR = "orchestrator"
    IMPLEMENTER = "implementer"
    VALIDATOR = "validator"


class ContractPermission(ContractModel):
    approval_policy: Literal["never"]
    sandbox: Literal["read-only", "workspace-write", "danger-full-access"]
    network_access: bool = False
    additional_roots: list[str] = Field(default_factory=list, max_length=4)
    allow_publish: Literal[False] = False
    explicit_full_access_authorization: bool = False
    explicit_network_authorization: bool = False
    explicit_roots_authorization: bool = False

    @model_validator(mode="after")
    def reject_unavailable_permissions(self) -> ContractPermission:
        if self.sandbox == "danger-full-access":
            if not self.explicit_full_access_authorization:
                raise ValueError("full access requires explicit authorization")
            if self.network_access or self.additional_roots:
                raise ValueError("full access cannot confirm separate network or root policies")
        if self.sandbox == "read-only" and (self.network_access or self.additional_roots):
            raise ValueError("read-only does not support network or writable-root overrides")
        if self.network_access and not self.explicit_network_authorization:
            raise ValueError("network access requires explicit authorization")
        if self.additional_roots and not self.explicit_roots_authorization:
            raise ValueError("additional writable roots require explicit authorization")
        if len(set(self.additional_roots)) != len(self.additional_roots):
            raise ValueError("additional writable roots must be unique")
        if any(not _safe_absolute_workspace(root) for root in self.additional_roots):
            raise ValueError("additional writable roots must be canonical absolute paths")
        return self


class TaskRequest(ContractModel):
    schema_version: Literal["1.0"]
    execution_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    milestone_id: str = Field(pattern=MILESTONE_ID_PATTERN)
    task_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    requesting_role: ContractRole
    recipient_role: Literal["implementer", "validator"]
    parent_task_id: str | None = None
    objective: str = Field(min_length=1, max_length=2000)
    scope: list[str] = Field(min_length=1, max_length=64)
    constraints: list[str] = Field(default_factory=list, max_length=64)
    acceptance_criteria: list[str] = Field(min_length=1, max_length=64)
    references: list[str] = Field(default_factory=list, max_length=128)
    base_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    workspace: str = Field(min_length=1, max_length=4096)
    model: Literal["gpt-6-luna"] = CODEX_MODEL
    effort: str
    effort_escalation_reason: str | None = Field(default=None, max_length=1000)
    permission: ContractPermission
    expected_deliverables: list[str] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_request(self) -> TaskRequest:
        if self.effort not in ALLOWED_EFFORTS:
            raise ValueError("unsupported reasoning effort")
        if self.effort_escalation_reason is not None and not self.effort_escalation_reason.strip():
            raise ValueError("effort escalation reason must contain a technical justification")
        if self.requesting_role != ContractRole.ORCHESTRATOR:
            raise ValueError("only Orchestrator can issue a delegated task")
        if self.parent_task_id is not None:
            raise ValueError("recursive task delegation is disabled")
        if not _safe_absolute_workspace(self.workspace):
            raise ValueError("workspace must be canonical absolute path")
        if any(not _safe_repo_path(item) for item in self.scope):
            raise ValueError("task scope must contain repository-relative paths")
        if any(not _safe_reference(item) for item in self.references):
            raise ValueError("task reference must be a relative path or immutable identifier")
        if any(not _safe_repo_path(item) for item in self.expected_deliverables):
            raise ValueError("expected deliverables must contain repository-relative paths")
        return self


class TaskAuthorization(ContractModel):
    execution_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    milestone_id: str = Field(pattern=MILESTONE_ID_PATTERN)
    allowed_task_ids: list[str] = Field(min_length=1, max_length=64)
    authorized_scope: list[str] = Field(min_length=1, max_length=64)
    authorized_acceptance_criteria: list[str] = Field(min_length=1, max_length=64)
    required_constraints: list[str] = Field(default_factory=list, max_length=64)
    allowed_deliverables: list[str] = Field(min_length=1, max_length=64)
    recipient_role: Literal["implementer", "validator"]
    base_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    workspace: str = Field(min_length=2, max_length=4096)
    effort: str = Field(pattern=r"^(low|medium|high|xhigh)$")
    permission: ContractPermission
    authorized_references: list[str] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def validate_paths(self) -> TaskAuthorization:
        paths = self.authorized_scope + self.allowed_deliverables
        if any(not _safe_repo_path(path) for path in paths) or any(
            not _safe_reference(reference) for reference in self.authorized_references
        ):
            raise ValueError("authorization contains a non-relative path")
        if not _safe_absolute_workspace(self.workspace):
            raise ValueError("authorization workspace must be canonical and absolute")
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", task_id)
               for task_id in self.allowed_task_ids):
            raise ValueError("authorization contains an invalid task id")
        return self


class CommandEvidence(ContractModel):
    command_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    exit_code: int = Field(ge=-255, le=255)
    duration_ms: int = Field(ge=0, le=605_000)
    stdout_bytes: int = Field(ge=0, le=2**63 - 1)
    stderr_bytes: int = Field(ge=0, le=2**63 - 1)
    stdout_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    stderr_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    truncated: bool
    required: bool


class ImplementerResult(ContractModel):
    schema_version: Literal["1.0"]
    execution_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    milestone_id: str = Field(pattern=MILESTONE_ID_PATTERN)
    task_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    work_summary: str = Field(min_length=1, max_length=4000)
    changed_files: list[str] = Field(default_factory=list, max_length=512)
    checks: list[CommandEvidence] = Field(default_factory=list, max_length=128)
    limitations: list[str] = Field(default_factory=list, max_length=64)
    pending_problems: list[str] = Field(default_factory=list, max_length=64)
    evidence_refs: list[str] = Field(default_factory=list, max_length=128)
    continuity: str = Field(default="", max_length=6000)

    @model_validator(mode="after")
    def validate_paths(self) -> ImplementerResult:
        if any(not _safe_repo_path(path) for path in self.changed_files):
            raise ValueError("changed file path must be repository-relative")
        if any(not _safe_reference(item) for item in self.evidence_refs):
            raise ValueError("evidence reference is invalid")
        return self


class ValidatorVerdict(StrEnum):
    APPROVED = "APPROVED"
    CHANGES_REQUIRED = "CHANGES_REQUIRED"
    BLOCKED = "BLOCKED"
    INCOMPLETE = "INCOMPLETE"


class FindingSeverity(StrEnum):
    BLOCKING = "blocking"
    MAJOR = "major"
    MINOR = "minor"


class ValidationFinding(ContractModel):
    finding_id: str = Field(pattern=r"^[A-Z][A-Z0-9._-]{2,39}$")
    criterion_id: str = Field(min_length=1, max_length=80)
    severity: FindingSeverity
    description: str = Field(min_length=1, max_length=3000)
    file: str | None = None
    line: int | None = Field(default=None, ge=1)
    reproduction_steps: list[str] = Field(min_length=1, max_length=32)
    expected: str = Field(min_length=1, max_length=2000)
    observed: str = Field(min_length=1, max_length=2000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def validate_file(self) -> ValidationFinding:
        if self.file is not None and not _safe_repo_path(self.file):
            raise ValueError("finding file must be a repository-relative path")
        if self.line is not None and self.file is None:
            raise ValueError("finding line requires a file")
        if any(not _safe_reference(item) for item in self.evidence_refs):
            raise ValueError("finding evidence reference is invalid")
        return self


class ValidatorResult(ContractModel):
    schema_version: Literal["1.0"]
    execution_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    milestone_id: str = Field(pattern=MILESTONE_ID_PATTERN)
    task_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    verdict: ValidatorVerdict
    reviewed_tree_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    criteria_covered: list[str] = Field(default_factory=list, max_length=128)
    findings: list[ValidationFinding] = Field(default_factory=list, max_length=256)
    optional_suggestions: list[str] = Field(default_factory=list, max_length=128)
    evidence_refs: list[str] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def approved_without_blockers(self) -> ValidatorResult:
        if self.verdict == ValidatorVerdict.APPROVED and any(
            finding.severity in {FindingSeverity.BLOCKING, FindingSeverity.MAJOR}
            for finding in self.findings
        ):
            raise ValueError("APPROVED cannot contain a blocking or major finding")
        if any(not _safe_reference(item) for item in self.evidence_refs):
            raise ValueError("validator evidence reference is invalid")
        return self


class OrchestratorSummary(ContractModel):
    schema_version: Literal["1.0"]
    execution_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    milestone_id: str = Field(pattern=MILESTONE_ID_PATTERN)
    state: Literal["completed", "blocked", "incomplete", "in_progress"]
    tasks_completed: list[str] = Field(default_factory=list, max_length=128)
    decisions: list[str] = Field(default_factory=list, max_length=64)
    pending_findings: list[str] = Field(default_factory=list, max_length=128)
    blocking_reason: str | None = Field(default=None, max_length=2000)
    result_refs: list[str] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def validate_references(self) -> OrchestratorSummary:
        if any(not _safe_reference(item) for item in self.result_refs):
            raise ValueError("orchestrator result reference is invalid")
        return self


class ContinuityPacket(ContractModel):
    schema_version: Literal["1.0"]
    execution_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    milestone_id: str = Field(pattern=MILESTONE_ID_PATTERN)
    role: ContractRole
    objective: str = Field(min_length=1, max_length=2000)
    specification_refs: list[str] = Field(default_factory=list, max_length=64)
    constraints: list[str] = Field(default_factory=list, max_length=64)
    base_sha: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    workspace: str = Field(min_length=2, max_length=4096)
    decisions: list[str] = Field(default_factory=list, max_length=64)
    completed_work: list[str] = Field(default_factory=list, max_length=64)
    pending_work: list[str] = Field(default_factory=list, max_length=64)
    findings: list[str] = Field(default_factory=list, max_length=64)
    evidence_refs: list[str] = Field(default_factory=list, max_length=128)
    recovery_state: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def validate_references(self) -> ContinuityPacket:
        if any(
            not _safe_reference(item)
            for item in self.specification_refs + self.evidence_refs
        ):
            raise ValueError("continuity reference is invalid")
        if not _safe_absolute_workspace(self.workspace):
            raise ValueError("continuity workspace must be canonical and absolute")
        return self


def validate_task_authorization(task: TaskRequest, authorization: TaskAuthorization) -> None:
    """Reject any task proposal that widens an independently prepared authorization."""
    exact = (
        task.execution_id == authorization.execution_id
        and task.milestone_id == authorization.milestone_id
        and task.task_id in authorization.allowed_task_ids
        and task.recipient_role == authorization.recipient_role
        and task.base_sha == authorization.base_sha
        and task.workspace == authorization.workspace
        and task.effort == authorization.effort
        and task.permission == authorization.permission
        and set(task.references).issubset(authorization.authorized_references)
        and all(
            any(_path_is_within_scope(path, scope) for scope in authorization.authorized_scope)
            for path in task.scope
        )
        and set(task.acceptance_criteria).issubset(
            authorization.authorized_acceptance_criteria
        )
        and set(authorization.required_constraints).issubset(task.constraints)
        and set(task.expected_deliverables).issubset(authorization.allowed_deliverables)
    )
    if not exact:
        raise ValueError("Task proposal exceeds or differs from backend authorization")


def validate_validator_tree(result: ValidatorResult, current_tree_sha: str) -> bool:
    """Return true only when the verdict reviews the current deterministic tree."""
    if not re.fullmatch(r"[0-9a-f]{40,64}", current_tree_sha):
        return False
    return result.reviewed_tree_sha == current_tree_sha


def validator_result_matches(
    result: ValidatorResult,
    *,
    execution_id: str,
    milestone_id: str,
    task_id: str,
    current_tree_sha: str,
) -> bool:
    """Check identity and tree only; this is deliberately not an approval gate."""
    return (
        result.execution_id == execution_id
        and result.milestone_id == milestone_id
        and result.task_id == task_id
        and validate_validator_tree(result, current_tree_sha)
    )


@dataclass(frozen=True)
class ValidatorApprovalAssessment:
    """Independent checks required before a Validator result can be actionable."""

    identity_matches: bool
    tree_matches: bool
    approved_verdict: bool
    required_criteria_covered: bool
    required_checks_passed: bool
    evidence_refs_exist: bool
    no_blocking_findings: bool
    missing_criteria: tuple[str, ...]
    missing_checks: tuple[str, ...]
    unknown_evidence_refs: tuple[str, ...]

    @property
    def approval_ready(self) -> bool:
        return all(
            (
                self.identity_matches,
                self.tree_matches,
                self.approved_verdict,
                self.required_criteria_covered,
                self.required_checks_passed,
                self.evidence_refs_exist,
                self.no_blocking_findings,
            )
        )


def assess_validator_approval(
    result: ValidatorResult,
    *,
    execution_id: str,
    milestone_id: str,
    task_id: str,
    current_tree_sha: str,
    required_criterion_ids: set[str] | frozenset[str],
    required_check_ids: set[str] | frozenset[str],
    verified_checks: Mapping[str, CommandEvidence],
    available_evidence_refs: set[str] | frozenset[str],
) -> ValidatorApprovalAssessment:
    """Assess a Validator result without treating agent claims as tool evidence.

    ``verified_checks`` and ``available_evidence_refs`` must be populated by
    backend-owned tool/persistence records. Agent-declared result fields alone
    are not objective evidence and never authorize publication or closure.
    """
    required_criteria = frozenset(required_criterion_ids)
    covered_criteria = frozenset(result.criteria_covered)
    missing_criteria = tuple(sorted(required_criteria - covered_criteria))
    missing_checks = tuple(
        sorted(
            check_id
            for check_id in required_check_ids
            if (
                (evidence := verified_checks.get(check_id)) is None
                or evidence.command_id != check_id
                or evidence.exit_code != 0
                or evidence.truncated
                or not evidence.required
            )
        )
    )
    refs = set(result.evidence_refs)
    refs.update(ref for finding in result.findings for ref in finding.evidence_refs)
    unknown_refs = tuple(sorted(refs - set(available_evidence_refs)))
    identity_matches = (
        result.execution_id == execution_id
        and result.milestone_id == milestone_id
        and result.task_id == task_id
    )
    return ValidatorApprovalAssessment(
        identity_matches=identity_matches,
        tree_matches=validate_validator_tree(result, current_tree_sha),
        approved_verdict=result.verdict == ValidatorVerdict.APPROVED,
        required_criteria_covered=bool(required_criteria) and not missing_criteria,
        required_checks_passed=not missing_checks,
        evidence_refs_exist=bool(result.evidence_refs) and not unknown_refs,
        no_blocking_findings=not any(
            finding.severity in {FindingSeverity.BLOCKING, FindingSeverity.MAJOR}
            for finding in result.findings
        ),
        missing_criteria=missing_criteria,
        missing_checks=missing_checks,
        unknown_evidence_refs=unknown_refs,
    )


def _safe_reference(value: str) -> bool:
    if _safe_repo_path(value):
        return True
    if not isinstance(value, str) or "\x00" in value or "\\" in value:
        return False
    patterns = (
        r"git/tree:[0-9a-f]{4,64}",
        r"git:[0-9a-f]{40,64}",
        r"(?:event|command|artifact):[A-Za-z0-9][A-Za-z0-9._-]{0,127}",
    )
    return any(re.fullmatch(pattern, value) for pattern in patterns)


def _safe_repo_path(value: str) -> bool:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or "\\" in value
        or ":" in value
        or value.startswith("/")
    ):
        return False
    parts = value.split("/")
    return all(
        part not in {"", ".", "..", ".git", ".gitmodules"}
        for part in parts
    )


def _path_is_within_scope(path: str, scope: str) -> bool:
    return path == scope or path.startswith(scope.rstrip("/") + "/")


def _safe_absolute_workspace(value: str) -> bool:
    if (
        not isinstance(value, str)
        or len(value) < 2
        or len(value) > 4096
        or not value.startswith("/")
        or value.startswith("//")
        or "\x00" in value
        or "\\" in value
    ):
        return False
    parts = value.split("/")[1:]
    if value.endswith("/") or any(part in {"", ".", ".."} for part in parts):
        return False
    return str(PurePosixPath(value)) == value
