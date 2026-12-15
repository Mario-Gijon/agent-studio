from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from agent_studio.agents.configuration import (
    ALLOWED_EFFORTS,
    EXPECTED_SKILLS,
    AgentConfigurationError,
    AgentRole,
    PermissionProfile,
    available_skill_ids,
    resolve_profile,
    select_skill_ids,
    validate_resolved_profile,
)
from agent_studio.agents.contracts import (
    CommandEvidence,
    ContinuityPacket,
    ContractRole,
    FindingSeverity,
    ImplementerResult,
    OrchestratorSummary,
    TaskAuthorization,
    TaskRequest,
    ValidationFinding,
    ValidatorResult,
    ValidatorVerdict,
    assess_validator_approval,
    validate_task_authorization,
    validate_validator_tree,
    validator_result_matches,
)
from agent_studio.agents.service import CatalogUnavailableError, resolve_live_profile
from agent_studio.agents.tools import (
    CheckExecutionError,
    authorize_check,
    check_deliverables,
    run_authorized_check,
)
from agent_studio.agents.validation import (
    ValidatorScopeError,
    WorktreeSnapshot,
    compare_role_scope,
    compare_validator_scope,
    snapshot_worktree,
)
from agent_studio.projects.git import GitService

ROOT = Path(__file__).resolve().parents[2]
PLAN = yaml.safe_load((ROOT / "docs/planning/agent-studio-mvp/plan.yaml").read_text())
SUPPORTED = {"low", "medium", "high", "xhigh"}


def test_catalog_has_exactly_thirteen_valid_role_specific_skills() -> None:
    assert available_skill_ids() == EXPECTED_SKILLS
    all_files = sorted((ROOT / "backend/src/agent_studio/agents/data/skills").glob("*/SKILL.md"))
    assert len(all_files) == 13
    for path in all_files:
        content = path.read_text()
        assert content.startswith("---\nname:")
        for heading in ("Recipients", "Triggers", "Procedure", "Restrictions", "Expected output"):
            assert f"## {heading}" in content


def test_versioned_json_schemas_are_valid_and_forbid_extra_fields() -> None:
    schema_paths = sorted((ROOT / "schemas").glob("agent-*-v1.schema.json"))
    assert len(schema_paths) == 7
    for path in schema_paths:
        schema = json.loads(path.read_text())
        Draft202012Validator.check_schema(schema)
        if path.name != "agent-profiles-v1.schema.json":
            assert schema["additionalProperties"] is False
    profiles_schema = json.loads((ROOT / "schemas/agent-profiles-v1.schema.json").read_text())
    profiles = json.loads(
        (ROOT / "backend/src/agent_studio/agents/data/profiles-v1.json").read_text()
    )
    Draft202012Validator(profiles_schema).validate(profiles)


def test_project_milestone_ids_match_plan_v1_across_examples_and_contracts() -> None:
    identifier_pattern = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
    ids = ("EX.01", "DEMO.01", "GEO.01", "UI.02B", "FIX.05.2")
    plan_schema = json.loads((ROOT / "schemas/plan-v1.schema.json").read_text())
    for example in (
        ROOT / "examples/plan-v1-minimal/plan.yaml",
        ROOT / "examples/plan-v1-complete/plan.yaml",
    ):
        plan = yaml.safe_load(example.read_text())
        Draft202012Validator(plan_schema).validate(plan)
        for milestone in plan["milestones"]:
            resolve_profile(
                "implementer",
                milestone["id"],
                plan,
                supported_reasoning_efforts=SUPPORTED,
            )

    for milestone_id in ids:
        assert re.fullmatch(identifier_pattern, milestone_id)
        plan = {
            "defaults": {
                "model": "gpt-6-luna",
                "reasoning": {
                    role.value: {"initial": "low", "max": "medium"}
                    for role in AgentRole
                },
            },
            "milestones": [{"id": milestone_id}],
        }
        resolve_profile(
            "implementer",
            milestone_id,
            plan,
            supported_reasoning_efforts=SUPPORTED,
        )
        task = _task(milestone_id=milestone_id)
        authorization = TaskAuthorization(
            execution_id="exec-001",
            milestone_id=milestone_id,
            allowed_task_ids=[task.task_id],
            authorized_scope=task.scope,
            authorized_acceptance_criteria=task.acceptance_criteria,
            allowed_deliverables=task.expected_deliverables,
            recipient_role="implementer",
            base_sha=task.base_sha,
            workspace=task.workspace,
            effort=task.effort,
            permission=task.permission,
        )
        implementer = ImplementerResult(
            schema_version="1.0",
            execution_id="exec-001",
            milestone_id=milestone_id,
            task_id=task.task_id,
            work_summary="Worked on the authorized task",
        )
        validator = ValidatorResult(
            schema_version="1.0",
            execution_id="exec-001",
            milestone_id=milestone_id,
            task_id=task.task_id,
            verdict=ValidatorVerdict.INCOMPLETE,
            reviewed_tree_sha="a" * 40,
        )
        summary = OrchestratorSummary(
            schema_version="1.0",
            execution_id="exec-001",
            milestone_id=milestone_id,
            state="in_progress",
        )
        continuity = ContinuityPacket(
            schema_version="1.0",
            execution_id="exec-001",
            milestone_id=milestone_id,
            role=ContractRole.IMPLEMENTER,
            objective="Continue the authorized task",
            base_sha="a" * 40,
            workspace="/tmp/worktree",
        )
        objects = (
            ("agent-task-v1.schema.json", task),
            ("agent-task-authorization-v1.schema.json", authorization),
            ("agent-implementer-result-v1.schema.json", implementer),
            ("agent-validator-result-v1.schema.json", validator),
            ("agent-orchestrator-summary-v1.schema.json", summary),
            ("agent-continuity-packet-v1.schema.json", continuity),
        )
        for filename, model in objects:
            schema = json.loads((ROOT / "schemas" / filename).read_text())
            Draft202012Validator(schema).validate(model.model_dump(mode="json"))


def test_profile_resolution_uses_milestone_overrides_and_selects_context() -> None:
    selected = select_skill_ids("implementer", ("backend", "debug"))
    profile = resolve_profile(
        "implementer",
        "AS.03",
        PLAN,
        supported_reasoning_efforts=SUPPORTED,
        skill_ids=selected,
    )
    assert profile.model == "gpt-6-luna"
    assert profile.service_tier == "default"
    assert profile.initial_effort == profile.max_effort == "xhigh"
    assert profile.allowed_efforts == {"xhigh"}
    assert set(profile.skill_ids) == {"backend-development", "automated-testing", "debugging"}
    assert "task-delegation" not in profile.skill_bundle
    assert len(profile.skill_bundle_sha256) == 64


def test_profile_resolver_rejects_malformed_plan_and_skill_tags() -> None:
    with pytest.raises(AgentConfigurationError, match="reasoning effort"):
        resolve_profile(
            "implementer",
            "AS.03",
            {
                "defaults": {
                    "model": "gpt-6-luna",
                    "reasoning": {"implementer": {"initial": [], "max": "high"}},
                },
                "milestones": [{"id": "AS.03"}],
            },
            supported_reasoning_efforts=SUPPORTED,
        )
    with pytest.raises(AgentConfigurationError, match="model must be explicitly fixed"):
        resolve_profile(
            "implementer",
            "AS.03",
            {
                "defaults": {
                    "model": "gpt-6-fast",
                    "reasoning": {"implementer": {"initial": "high", "max": "high"}},
                },
                "milestones": [{"id": "AS.03"}],
            },
            supported_reasoning_efforts=SUPPORTED,
        )
    with pytest.raises(AgentConfigurationError, match="tuple of strings"):
        select_skill_ids("implementer", ("backend", None))  # type: ignore[arg-type]


def test_role_profiles_are_distinct_and_permissions_do_not_escalate() -> None:
    profiles = {
        role: resolve_profile(
            role,
            "AS.02",
            PLAN,
            supported_reasoning_efforts=SUPPORTED,
            execution_id="profile-validation-test",
        )
        for role in AgentRole
    }
    assert profiles[AgentRole.ORCHESTRATOR].permission.sandbox == "read-only"
    assert profiles[AgentRole.IMPLEMENTER].permission.sandbox == "workspace-write"
    assert profiles[AgentRole.VALIDATOR].permission.sandbox == "workspace-write"
    assert profiles[AgentRole.ORCHESTRATOR].initial_effort == "medium"
    assert profiles[AgentRole.IMPLEMENTER].initial_effort == "high"
    assert profiles[AgentRole.VALIDATOR].max_effort == "xhigh"
    validate_resolved_profile(profiles[AgentRole.IMPLEMENTER])
    with pytest.raises(AgentConfigurationError, match="Role is not authorized"):
        resolve_profile(
            "orchestrator",
            "AS.02",
            PLAN,
            supported_reasoning_efforts=SUPPORTED,
            skill_ids=("software-development",),
        )
    with pytest.raises(AgentConfigurationError, match="explicit authorization"):
        resolve_profile(
            "implementer",
            "AS.02",
            PLAN,
            supported_reasoning_efforts=SUPPORTED,
            permission=PermissionProfile(sandbox="danger-full-access"),
        )
    full_access = resolve_profile(
        "implementer",
        "AS.02",
        PLAN,
        supported_reasoning_efforts=SUPPORTED,
        permission=PermissionProfile(
            sandbox="danger-full-access",
            explicit_full_access_authorization=True,
        ),
    )
    assert full_access.permission.explicit_full_access_authorization
    assert full_access.permission.sandbox == "danger-full-access"
    with pytest.raises(AgentConfigurationError, match="widens"):
        resolve_profile(
            "orchestrator",
            "AS.02",
            PLAN,
            supported_reasoning_efforts=SUPPORTED,
            permission=PermissionProfile(sandbox="workspace-write"),
        )


def test_profile_rejects_unavailable_or_out_of_policy_effort() -> None:
    altered_plan = copy.deepcopy(PLAN)
    milestone = next(item for item in altered_plan["milestones"] if item["id"] == "AS.03")
    milestone["reasoning"]["implementer"] = {"initial": "max", "max": "max"}
    with pytest.raises(AgentConfigurationError, match="not authorized"):
        resolve_profile(
            "implementer",
            "AS.03",
            altered_plan,
            supported_reasoning_efforts={*SUPPORTED, "max"},
        )
    with pytest.raises(AgentConfigurationError, match="unavailable"):
        resolve_profile(
            "validator",
            "AS.03",
            PLAN,
            supported_reasoning_efforts={"low", "medium", "high"},
        )
    assert "xhigh" in ALLOWED_EFFORTS
    assert "max" not in ALLOWED_EFFORTS
    with pytest.raises(AgentConfigurationError, match="Unknown agent role"):
        select_skill_ids("unrecognized", ("backend",))


@pytest.mark.asyncio
async def test_live_profile_uses_only_visible_luna_efforts() -> None:
    class Catalog:
        connected = True

        async def list_models(self) -> list[dict[str, object]]:
            return [
                {
                    "model": "gpt-6-luna",
                    "hidden": False,
                    "supportedReasoningEfforts": [
                        {"reasoningEffort": "high"},
                        {"reasoningEffort": "xhigh"},
                        {"reasoningEffort": "max"},
                    ],
                },
                {"model": "another-model", "hidden": False},
            ]

    profile = await resolve_live_profile(
        Catalog(),
        "implementer",
        "AS.03",
        PLAN,
        skill_ids=("backend-development",),
    )
    assert profile.model == "gpt-6-luna"
    assert profile.allowed_efforts == {"xhigh"}
    assert "max" not in profile.allowed_efforts

    class HiddenCatalog(Catalog):
        async def list_models(self) -> list[dict[str, object]]:
            return [{"model": "gpt-6-luna", "hidden": True}]

    with pytest.raises(CatalogUnavailableError, match="missing, hidden"):
        await resolve_live_profile(HiddenCatalog(), "implementer", "AS.03", PLAN)


def _task(**overrides: object) -> TaskRequest:
    values: dict[str, object] = {
        "schema_version": "1.0",
        "execution_id": "exec-001",
        "milestone_id": "AS.03",
        "task_id": "implement-contracts",
        "requesting_role": "orchestrator",
        "recipient_role": "implementer",
        "objective": "Add bounded task contract tests",
        "scope": ["backend/src/agent_studio/agents"],
        "constraints": ["No inference"],
        "acceptance_criteria": ["AS03-AC05"],
        "references": ["docs/planning/agent-studio-mvp/milestones/AS.03.md"],
        "base_sha": "a" * 40,
        "workspace": "/tmp/worktree",
        "model": "gpt-6-luna",
        "effort": "high",
        "permission": {
            "approval_policy": "never",
            "sandbox": "workspace-write",
            "network_access": False,
            "additional_roots": [],
            "allow_publish": False,
        },
        "expected_deliverables": ["tests"],
    }
    values.update(overrides)
    values["requesting_role"] = ContractRole.ORCHESTRATOR
    return TaskRequest.model_validate(values)


def test_task_contract_and_backend_authorization_reject_widening() -> None:
    task = _task()
    authorization = TaskAuthorization(
        execution_id="exec-001",
        milestone_id="AS.03",
        allowed_task_ids=["implement-contracts"],
        authorized_scope=["backend/src/agent_studio/agents"],
        authorized_acceptance_criteria=["AS03-AC05"],
        required_constraints=["No inference"],
        allowed_deliverables=["tests"],
        recipient_role="implementer",
        base_sha="a" * 40,
        workspace="/tmp/worktree",
        effort="high",
        permission=task.permission,
        authorized_references=["docs/planning/agent-studio-mvp/milestones/AS.03.md"],
    )
    validate_task_authorization(task, authorization)
    nested_scope = task.model_copy(
        update={"scope": ["backend/src/agent_studio/agents/contracts.py"]}
    )
    validate_task_authorization(nested_scope, authorization)
    with pytest.raises(ValueError, match="exceeds"):
        validate_task_authorization(
            task.model_copy(update={"effort": "xhigh"}), authorization
        )
    with pytest.raises(ValueError, match="exceeds"):
        validate_task_authorization(
            task.model_copy(update={"scope": ["backend/src/other"]}), authorization
        )
    with pytest.raises(ValidationError, match="worker"):
        TaskRequest.model_validate_json(
            json.dumps({**task.model_dump(), "requesting_role": "worker"})
        )
    with pytest.raises(ValidationError, match="recursive"):
        _task(parent_task_id="parent")
    with pytest.raises(ValidationError, match="relative path"):
        _task(references=["../../outside.md"])
    with pytest.raises(ValidationError, match="task scope"):
        _task(scope=["../outside"])
    with pytest.raises(ValidationError, match="task scope"):
        _task(scope=["https://example.invalid/path"])
    with pytest.raises(ValidationError, match="task scope"):
        _task(scope=[".git/config"])
    with pytest.raises(ValidationError, match="task reference"):
        _task(references=["https://example.invalid/path"])
    with pytest.raises(ValidationError, match="workspace must be canonical"):
        _task(workspace="/tmp/../outside")
    with pytest.raises(ValidationError, match="workspace must be canonical"):
        _task(workspace="/tmp//worktree")
    with pytest.raises(ValidationError):
        _task(permission={**task.permission.model_dump(), "allow_publish": True})
    with pytest.raises(ValidationError):
        _task(unreviewed_permission=True)
    with pytest.raises(ValidationError, match="changed file path"):
        ImplementerResult(
            schema_version="1.0",
            execution_id="exec-001",
            milestone_id="AS.03",
            task_id="task",
            work_summary="Done",
            changed_files=["https://example.invalid/file"],
        )
    with pytest.raises(ValidationError, match="additional writable roots"):
        _task(
            permission={
                **task.permission.model_dump(),
                "additional_roots": ["/home/user"],
            }
        )


def test_continuity_packet_is_bounded_and_independent_from_conversation() -> None:
    packet = ContinuityPacket(
        schema_version="1.0",
        execution_id="exec-001",
        milestone_id="AS.03",
        role=ContractRole.VALIDATOR,
        objective="Review the current implementation",
        specification_refs=["docs/planning/agent-studio-mvp/milestones/AS.03.md"],
        constraints=["Do not edit production"],
        base_sha="b" * 40,
        workspace="/tmp/review",
        decisions=["Use independent session"],
        completed_work=["Contracts created"],
        pending_work=["Run focused tests"],
        findings=[],
        evidence_refs=["git/tree:abcd"],
    )
    assert packet.role.value == "validator"
    assert packet.evidence_refs == ["git/tree:abcd"]
    with pytest.raises(ValidationError):
        ContinuityPacket(**{**packet.model_dump(), "conversation": "private chat"})
    with pytest.raises(ValidationError, match="continuity reference"):
        ContinuityPacket(**{**packet.model_dump(), "evidence_refs": ["https://example.invalid"]})


def test_validator_findings_verdicts_and_tree_binding() -> None:
    for verdict in ValidatorVerdict:
        result = ValidatorResult(
            schema_version="1.0",
            execution_id="exec-001",
            milestone_id="AS.03",
            task_id="review",
            verdict=verdict,
            reviewed_tree_sha="c" * 40,
            criteria_covered=["AS03-AC05"],
            findings=[],
        )
        assert validate_validator_tree(result, "c" * 40)
        assert not validate_validator_tree(result, "d" * 40)
    finding = ValidationFinding(
        finding_id="SEC-001",
        criterion_id="AS03-AC03",
        severity=FindingSeverity.BLOCKING,
        description="A role can use a broader permission",
        file="backend/src/example.py",
        line=3,
        reproduction_steps=["Resolve the profile with a widened sandbox"],
        expected="The profile is rejected",
        observed="The profile was accepted",
    )

    approved = ValidatorResult(
        schema_version="1.0",
        execution_id="exec-001",
        milestone_id="AS.03",
        task_id="review",
        verdict=ValidatorVerdict.APPROVED,
        reviewed_tree_sha="c" * 40,
        criteria_covered=["AS03-AC05"],
    )
    assert validator_result_matches(
        approved,
        execution_id="exec-001",
        milestone_id="AS.03",
        task_id="review",
        current_tree_sha="c" * 40,
    )
    assert not validator_result_matches(
        approved,
        execution_id="other-execution",
        milestone_id="AS.03",
        task_id="review",
        current_tree_sha="c" * 40,
    )
    assert not validator_result_matches(
        approved,
        execution_id="exec-001",
        milestone_id="AS.03",
        task_id="review",
        current_tree_sha="d" * 40,
    )
    with pytest.raises(ValidationError, match="blocking or major finding"):
        ValidatorResult(
            schema_version="1.0",
            execution_id="exec-001",
            milestone_id="AS.03",
            task_id="review",
            verdict=ValidatorVerdict.APPROVED,
            reviewed_tree_sha="c" * 40,
            findings=[finding],
        )
    major = finding.model_copy(update={"severity": FindingSeverity.MAJOR})
    with pytest.raises(ValidationError, match="major finding"):
        ValidatorResult(
            schema_version="1.0",
            execution_id="exec-001",
            milestone_id="AS.03",
            task_id="review",
            verdict=ValidatorVerdict.APPROVED,
            reviewed_tree_sha="c" * 40,
            findings=[major],
        )


def test_validator_approval_requires_identity_tree_criteria_checks_and_real_evidence() -> None:
    result = ValidatorResult(
        schema_version="1.0",
        execution_id="exec-001",
        milestone_id="AS.03",
        task_id="review",
        verdict=ValidatorVerdict.APPROVED,
        reviewed_tree_sha="c" * 40,
        criteria_covered=["AC-01"],
        evidence_refs=["command:unit"],
    )
    check = CommandEvidence(
        command_id="unit",
        exit_code=0,
        duration_ms=25,
        stdout_bytes=0,
        stderr_bytes=0,
        stdout_sha256="d" * 64,
        stderr_sha256="e" * 64,
        truncated=False,
        required=True,
    )
    kwargs = {
        "execution_id": "exec-001",
        "milestone_id": "AS.03",
        "task_id": "review",
        "current_tree_sha": "c" * 40,
        "required_criterion_ids": {"AC-01"},
        "required_check_ids": {"unit"},
        "verified_checks": {"unit": check},
        "available_evidence_refs": {"command:unit"},
    }
    assessment = assess_validator_approval(result, **kwargs)
    assert assessment.identity_matches
    assert assessment.tree_matches
    assert assessment.approved_verdict
    assert assessment.required_criteria_covered
    assert assessment.required_checks_passed
    assert assessment.evidence_refs_exist
    assert assessment.no_blocking_findings
    assert assessment.approval_ready

    assert not assess_validator_approval(
        result,
        **{**kwargs, "required_criterion_ids": set()},
    ).required_criteria_covered
    assert not assess_validator_approval(
        result,
        **{**kwargs, "required_check_ids": {"integration"}},
    ).required_checks_passed
    failed_check = check.model_copy(update={"exit_code": 1})
    assert not assess_validator_approval(
        result,
        **{**kwargs, "verified_checks": {"unit": failed_check}},
    ).required_checks_passed
    assert not assess_validator_approval(
        result,
        **{**kwargs, "available_evidence_refs": set()},
    ).evidence_refs_exist
    assert not assess_validator_approval(
        result,
        **{**kwargs, "execution_id": "other"},
    ).identity_matches
    assert not assess_validator_approval(
        result,
        **{**kwargs, "current_tree_sha": "f" * 40},
    ).tree_matches
    incomplete = result.model_copy(update={"verdict": ValidatorVerdict.INCOMPLETE})
    assert not assess_validator_approval(incomplete, **kwargs).approved_verdict


def test_authorized_command_runner_is_exact_bounded_and_shell_free(tmp_path: Path) -> None:
    check_dir = tmp_path / "repo"
    check_dir.mkdir()
    command = ("git", "--version")
    check = authorize_check(
        workspace=check_dir,
        command_id="probe",
        argv=command,
        cwd=".",
        timeout_seconds=5,
        approved_commands=frozenset({command}),
    )
    result = run_authorized_check(check)
    assert result["exit_code"] == 0
    assert result["stdout_bytes"] > 0
    assert result["stdout_sha256"]
    assert "evidence" not in json.dumps(result)
    evidence = CommandEvidence.model_validate(result)
    assert evidence.required
    with pytest.raises(CheckExecutionError, match="authorization is invalid"):
        run_authorized_check(replace(check, argv=("touch", "marker")))
    with pytest.raises(CheckExecutionError, match="not explicitly authorized"):
        authorize_check(
            workspace=check_dir,
            command_id="unapproved",
            argv=("touch", "marker"),
            cwd=".",
            timeout_seconds=5,
            approved_commands=frozenset({command}),
        )
    with pytest.raises(CheckExecutionError, match="workspace-relative"):
        authorize_check(
            workspace=check_dir,
            command_id="traversal",
            argv=command,
            cwd="sub/../outside",
            timeout_seconds=5,
            approved_commands=frozenset({command}),
        )
    with pytest.raises(CheckExecutionError, match="workspace-relative"):
        authorize_check(
            workspace=check_dir,
            command_id="repeated-separator",
            argv=command,
            cwd="sub//dir",
            timeout_seconds=5,
            approved_commands=frozenset({command}),
        )
    with pytest.raises(CheckExecutionError, match="not explicitly authorized"):
        authorize_check(
            workspace=check_dir,
            command_id="large-argv",
            argv=("git", "x" * 32769),
            cwd=".",
            timeout_seconds=5,
            approved_commands=frozenset({("git", "x" * 32769)}),
        )
    with pytest.raises(CheckExecutionError, match="Command id"):
        authorize_check(
            workspace=check_dir,
            command_id="bad id",
            argv=command,
            cwd=".",
            timeout_seconds=5,
            approved_commands=frozenset({command}),
        )
    assert check_deliverables(check_dir, ("missing",))["complete"] is False
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    (check_dir / "linked.txt").symlink_to(outside)
    deliverables = check_deliverables(
        check_dir, ("../outside.txt", "linked.txt", "/etc/passwd")
    )
    assert deliverables["missing"] == ["../outside.txt", "linked.txt", "/etc/passwd"]


def test_authorized_command_timeout_is_bounded_and_reported(tmp_path: Path) -> None:
    check_dir = tmp_path / "repo"
    check_dir.mkdir()
    command = (sys.executable, "-c", "import time; time.sleep(2)")
    check = authorize_check(
        workspace=check_dir,
        command_id="bounded-sleep",
        argv=command,
        cwd=".",
        timeout_seconds=1,
        approved_commands=frozenset({command}),
    )
    with pytest.raises(CheckExecutionError, match="timed out"):
        run_authorized_check(check)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_validator_scope_uses_git_tree_and_blocks_production_changes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "work")
    _git(repo, "config", "user.name", "Agent Studio Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "app.py").write_text("value = 1\n")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "base")
    git = GitService()
    base = snapshot_worktree(git, repo)
    (repo / "app.py").write_text("value = 2\n")
    before = snapshot_worktree(git, repo)
    implemented = compare_role_scope(
        "implementer",
        base,
        before,
        authorized_paths=frozenset({"app.py"}),
    )
    assert implemented["changed_paths"] == ["app.py"]
    with pytest.raises(ValidatorScopeError, match="Orchestrator changed"):
        compare_role_scope(
            "orchestrator", base, before, authorized_paths=frozenset()
        )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text("def test_value(): assert True\n")
    after = snapshot_worktree(git, repo)
    scope = compare_validator_scope(
        before,
        after,
        authorized_evidence_paths=frozenset({"tests/test_app.py"}),
    )
    assert scope["approved_tree_sha"] == after.tree_sha
    assert "app.py" in before.changed_paths
    assert "tests/test_app.py" in after.changed_paths
    (repo / "app.py").write_text("value = 3\n")
    tampered = snapshot_worktree(git, repo)
    with pytest.raises(ValidatorScopeError, match="outside its authorized"):
        compare_validator_scope(
            after,
            tampered,
            authorized_evidence_paths=frozenset({"tests/test_app.py"}),
        )


def test_validator_cannot_widen_exact_evidence_paths_with_a_directory() -> None:
    before = WorktreeSnapshot(
        head_sha="a" * 40,
        tree_sha="b" * 40,
        entries={"tests/test_a.py": ("100644", "blob", "c" * 40)},
        changed_paths=frozenset({"tests/test_a.py"}),
    )
    after = WorktreeSnapshot(
        head_sha="a" * 40,
        tree_sha="d" * 40,
        entries={
            "tests/test_a.py": ("100644", "blob", "c" * 40),
            "tests/unauthorized.py": ("100644", "blob", "e" * 40),
        },
        changed_paths=frozenset({"tests/test_a.py", "tests/unauthorized.py"}),
    )
    with pytest.raises(ValidatorScopeError, match="outside its authorized scope"):
        compare_validator_scope(before, after, authorized_evidence_paths=frozenset({"tests"}))


def _git_repo_with_files(path: Path, files: dict[str, str]) -> GitService:
    path.mkdir()
    _git(path, "init", "-b", "work")
    _git(path, "config", "user.name", "Agent Studio Test")
    _git(path, "config", "user.email", "test@example.invalid")
    for relative, content in files.items():
        target = path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    _git(path, "add", ".")
    _git(path, "commit", "-m", "base")
    return GitService()


def test_validator_detects_deletion_of_previously_intact_production(tmp_path: Path) -> None:
    repo = tmp_path / "delete-intact"
    git = _git_repo_with_files(repo, {"app.py": "value = 1\n"})
    before = snapshot_worktree(git, repo)
    (repo / "app.py").unlink()
    after = snapshot_worktree(git, repo)
    assert "app.py" in before.entries
    assert "app.py" not in after.entries
    with pytest.raises(ValidatorScopeError, match="outside its authorized scope"):
        compare_validator_scope(
            before, after, authorized_evidence_paths=frozenset({"tests/test_app.py"})
        )


@pytest.mark.parametrize("restored_content", ["value = 1\n", "value = 2\n"])
def test_validator_cannot_restore_or_modify_implementer_deletion(
    tmp_path: Path, restored_content: str
) -> None:
    repo = tmp_path / "restore-deleted"
    git = _git_repo_with_files(repo, {"app.py": "value = 1\n"})
    (repo / "app.py").unlink()
    implementer_snapshot = snapshot_worktree(git, repo)
    assert "app.py" not in implementer_snapshot.entries
    (repo / "app.py").write_text(restored_content)
    validator_snapshot = snapshot_worktree(git, repo)
    with pytest.raises(ValidatorScopeError, match="outside its authorized scope"):
        compare_validator_scope(
            implementer_snapshot,
            validator_snapshot,
            authorized_evidence_paths=frozenset({"tests/test_app.py"}),
        )


def test_validator_test_only_edit_is_allowed_but_orchestrator_write_is_not(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "role-scope"
    git = _git_repo_with_files(repo, {"app.py": "value = 1\n"})
    before = snapshot_worktree(git, repo)
    (repo / "tests").mkdir()
    (repo / "tests/test_app.py").write_text("def test_value(): assert True\n")
    after = snapshot_worktree(git, repo)
    allowed = compare_validator_scope(
        before, after, authorized_evidence_paths=frozenset({"tests/test_app.py"})
    )
    assert allowed["changed_paths"] == ["tests/test_app.py"]
    with pytest.raises(ValidatorScopeError, match="Orchestrator changed"):
        compare_role_scope("orchestrator", before, after, authorized_paths=frozenset())


@pytest.mark.parametrize("change", ["mode", "type", "rename"])
def test_role_scope_detects_mode_type_and_rename_changes(
    tmp_path: Path, change: str
) -> None:
    repo = tmp_path / f"scope-{change}"
    git = _git_repo_with_files(repo, {"app.py": "value = 1\n", "target.py": "value = 2\n"})
    before = snapshot_worktree(git, repo)
    if change == "mode":
        (repo / "app.py").chmod(0o755)
    elif change == "type":
        (repo / "app.py").unlink()
        (repo / "app.py").symlink_to("target.py")
    else:
        (repo / "app.py").rename(repo / "renamed.py")
    after = snapshot_worktree(git, repo)
    with pytest.raises(ValidatorScopeError, match="outside its authorized scope"):
        compare_validator_scope(
            before,
            after,
            authorized_evidence_paths=frozenset({"renamed.py"}),
        )


def test_role_scope_rejects_git_metadata_as_an_authorized_path() -> None:
    snapshot = WorktreeSnapshot(
        head_sha="a" * 40,
        tree_sha="b" * 40,
        entries={},
        changed_paths=frozenset(),
    )
    with pytest.raises(ValidatorScopeError, match="unsafe path"):
        compare_validator_scope(
            snapshot,
            snapshot,
            authorized_evidence_paths=frozenset({".git/config"}),
        )
