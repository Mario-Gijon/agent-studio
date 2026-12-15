from __future__ import annotations

import asyncio
import os
import subprocess
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from agent_studio.agents.contracts import FindingSeverity, ValidatorVerdict
from agent_studio.executions import (
    AutonomyDisabledError,
    ExecutionError,
    ExecutionPolicy,
    ExecutionService,
    MilestoneScope,
    SimulationMilestone,
    SimulationScript,
)
from agent_studio.plans.importer import PlanSnapshotStore, validate_files
from agent_studio.projects.git import GitService
from agent_studio.projects.registry import ProjectRegistry, SettingsService
from agent_studio.projects.service import PreparationService, ProjectPlanService
from agent_studio.projects.state import OperationStore
from agent_studio.quotas import BudgetPolicyError
from agent_studio.storage import StorageError


def _git(path: Path, *args: str) -> str:
    env = os.environ.copy()
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    completed = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(path), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    if completed.returncode:
        raise AssertionError(completed.stderr.decode(errors="replace"))
    return completed.stdout.decode().strip()


class SimulationQuotas:
    def __init__(self, execution_id: str, project_id: str, plan_hash: str) -> None:
        self.record: dict[str, Any] = {
            "execution_id": execution_id,
            "project_id": project_id,
            "plan_hash": plan_hash,
            "status": "READY",
            "current_authorization_id": str(uuid4()),
            "interruption": {"confirmed": True},
        }

    async def status(self, *, refresh_if_stale: bool = True) -> dict[str, Any]:
        del refresh_if_stale
        return {"available": True, "ordinary_usage_allowed": True}

    def execution(self, execution_id: str) -> dict[str, Any]:
        if self.record["execution_id"] != execution_id:
            raise KeyError(execution_id)
        return dict(self.record)

    async def request_stop(self, execution_id: str, _reason: str) -> dict[str, Any]:
        assert execution_id == self.record["execution_id"]
        self.stop_requests = getattr(self, "stop_requests", 0) + 1
        self.record["status"] = "PAUSED"
        return dict(self.record)

    async def resume(self, execution_id: str) -> dict[str, Any]:
        assert execution_id == self.record["execution_id"]
        self.record["status"] = "READY"
        return dict(self.record)


def _repo(root: Path) -> tuple[Path, Path, str]:
    checkout = root / "checkout"
    bare = root / "remote.git"
    checkout.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main", str(checkout)], check=True, capture_output=True)
    _git(checkout, "config", "user.name", "Agent Studio Test")
    _git(checkout, "config", "user.email", "agent-studio@example.invalid")
    (checkout / "README.md").write_text("base\n", encoding="utf-8")
    _git(checkout, "add", "--", "README.md")
    _git(checkout, "commit", "--no-verify", "-m", "initial")
    base = _git(checkout, "rev-parse", "HEAD")
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    _git(checkout, "remote", "add", "origin", str(bare))
    _git(checkout, "push", "origin", "main")
    _git(checkout, "fetch", "origin")
    return checkout, bare, base


def _plan(validation_command: str = "git diff --check") -> Any:
    milestones = []
    files: dict[str, bytes] = {}
    previous: str | None = None
    for index in range(1, 4):
        milestone_id = f"SIM.{index:02d}"
        spec_path = f"milestones/{milestone_id}.md"
        files[spec_path] = (
            f"# {milestone_id}\n\n## Acceptance\n\n"
            f"- {milestone_id} behavior exists.\n- {milestone_id} is verified.\n"
        ).encode()
        item: dict[str, Any] = {
            "id": milestone_id,
            "title": f"Simulation milestone {index}",
            "specification": spec_path,
            "depends_on": [previous] if previous else [],
            "validation": {
                "commands": [
                    {
                        "id": f"check-{index}",
                        "cwd": ".",
                        "command": validation_command,
                        "required": True,
                        "timeout_seconds": 30,
                    }
                ]
            },
        }
        milestones.append(item)
        previous = milestone_id
    manifest = {
        "schema_version": "1.0",
        "project": {"name": "Execution simulation"},
        "implementation": {"id": "sim-run", "title": "Simulated run"},
        "git": {
            "base_branch": "main",
            "target_branch": "feat/sim-run",
            "commit_per_milestone": True,
            "auto_push": False,
            "auto_merge": False,
        },
        "defaults": {
            "model": "gpt-6-luna",
            "reasoning": {
                "orchestrator": {"initial": "low", "max": "medium"},
                "implementer": {"initial": "low", "max": "medium"},
                "validator": {"initial": "low", "max": "medium"},
            },
            "max_correction_cycles": 2,
        },
        "milestones": milestones,
    }
    import yaml

    files["plan.yaml"] = yaml.safe_dump(manifest, sort_keys=False).encode()
    files["PLAN.md"] = b"# Simulated plan\n\nThree dependent milestones for test only.\n"
    return validate_files(files)


def _harness(
    tmp_path: Path,
    *,
    execution_id: str = "run.sim01",
    validation_command: str = "git diff --check",
) -> tuple[ExecutionService, SimulationQuotas, dict[str, Any], list[str]]:
    checkout, _bare, _base = _repo(tmp_path / "repo")
    data = tmp_path / "data"
    projects = ProjectRegistry(path=data / "projects.json")
    settings = SettingsService(path=tmp_path / "config" / "settings.json")
    settings.update(worktree_root=str(tmp_path / "worktrees"))
    project = projects.register(checkout)
    snapshots = PlanSnapshotStore(data)
    plan_record = snapshots.import_plan(project.project_id, _plan(validation_command), "simulation")
    plan_service = ProjectPlanService(snapshots, projects)
    preparation = PreparationService(
        projects,
        settings,
        snapshots,
        OperationStore(data / "operations.json"),
    )
    proposed = preparation.propose(
        project.project_id,
        plan_record["id"],
        base_ref="main",
        target_branch=f"feat/{execution_id}",
        branch_mode="new",
        remote="origin",
    )
    preparation.authorize(proposed["preparation_id"], proposed["authorization_digest"])
    prepared = preparation.create_worktree(proposed["preparation_id"])
    quota = SimulationQuotas(execution_id, project.project_id, plan_record["plan_hash"])
    service = ExecutionService(
        projects=projects,
        plans=plan_service,
        preparations=preparation,
        quotas=quota,  # type: ignore[arg-type]
        data_dir=data,
        git=GitService(),
    )
    ids = ["SIM.01", "SIM.02", "SIM.03"]
    policy = ExecutionPolicy(
        milestones={
            milestone_id: MilestoneScope(
                implementer_paths=[f"src/{milestone_id.lower()}.txt"],
                deliverables=[f"src/{milestone_id.lower()}.txt"],
                validator_evidence_paths=[f"tests/evidence/{milestone_id.lower()}.txt"],
            )
            for milestone_id in ids
        },
        approved_command_ids={
            milestone_id: [f"check-{index}"] for index, milestone_id in enumerate(ids, 1)
        },
        allow_checkpoint_commits=True,
        allow_publish=True,
        max_correction_cycles=1,
    )
    proposal = service.propose(
        execution_id=execution_id,
        project_id=project.project_id,
        snapshot_id=plan_record["id"],
        preparation_id=prepared["id"],
        policy=policy,
    )
    service.authorize(execution_id, proposal["authorization"]["digest"])
    return service, quota, prepared, ids


def _approved_script(ids: list[str]) -> SimulationScript:
    return SimulationScript(
        schema_version="1.0",
        milestones={
            milestone_id: SimulationMilestone(
                implementation_revisions=[
                    {f"src/{milestone_id.lower()}.txt": f"{milestone_id} implemented\n"}
                ],
                validator_verdicts=[ValidatorVerdict.APPROVED],
                covered_criteria=[f"{milestone_id}-AC01", f"{milestone_id}-AC02"],
                reported_evidence_refs=[
                    f"command:check-{index}",
                ],
                validator_files={f"tests/evidence/{milestone_id.lower()}.txt": "reviewed\n"},
            )
            for index, milestone_id in enumerate(ids, 1)
        },
    )


@pytest.mark.asyncio
async def test_three_dependent_milestones_correct_checkpoint_publish_and_persist(
    tmp_path: Path,
) -> None:
    service, quota, prepared, ids = _harness(tmp_path)
    script = _approved_script(ids)
    first = script.milestones[ids[0]].model_copy(
        update={
            "implementation_revisions": [
                {f"src/{ids[0].lower()}.txt": "first attempt\n"},
                {f"src/{ids[0].lower()}.txt": "corrected implementation\n"},
            ],
            "validator_verdicts": [
                ValidatorVerdict.CHANGES_REQUIRED,
                ValidatorVerdict.APPROVED,
            ],
            "findings_by_attempt": [
                [
                    {
                        "finding_id": "SIM-001",
                        "criterion_id": f"{ids[0]}-AC01",
                        "severity": FindingSeverity.MAJOR,
                        "description": "The first implementation missed the required behavior.",
                        "reproduction_steps": ["Inspect the first attempt."],
                        "expected": "Requirement is implemented.",
                        "observed": "Requirement is absent.",
                    }
                ],
                [],
            ],
        }
    )
    script = script.model_copy(update={"milestones": {**script.milestones, ids[0]: first}})
    result = await service.simulate("run.sim01", script)

    assert result["state"] == "COMPLETED"
    assert result["completed_milestones"] == ids
    assert result["current_task"] is None
    assert result["current_task_state"] is None
    assert {task["status"] for task in result["tasks"]} == {"COMPLETED"}
    assert len(result["checkpoints"]) == 3
    assert quota.record["status"] == "PAUSED"
    assert result["publication"]["state"] == "VERIFIED"
    assert result["publication"]["remote_sha"] == result["last_validated_sha"]
    sessions = result["sessions"]
    orchestrators = [s for s in sessions if s["role"] == "orchestrator"]
    validators = [s for s in sessions if s["role"] == "validator"]
    assert len(orchestrators) == 3
    assert len({s["session_ref"] for s in orchestrators}) == 3
    assert len(validators) == 4  # One independent re-review after the correction.
    assert all(s["mode"] == "simulation" for s in sessions)
    assert all(s["effort_effective"] is None for s in sessions)
    assert all(s["effort_confirmation"] == "not_observed_in_simulation" for s in sessions)
    assert all(item["status"] == "verified" for item in result["git_intents"])
    assert service.get("run.sim01")["last_validated_sha"] == result["last_validated_sha"]
    events = service.events("run.sim01")
    assert [item["sequence"] for item in events] == list(range(1, len(events) + 1))
    assert (Path(service.store.root) / "run.sim01" / "plan" / "reference.json").is_file()
    assert prepared["worktree_path"] == result["worktree_path"]
    profiles = service.get("run.sim01")["role_profiles"][ids[0]]
    assert profiles["orchestrator"]["permission_requested"]["sandbox"] == "read-only"
    assert profiles["implementer"]["permission_requested"]["sandbox"] == "workspace-write"
    assert profiles["validator"]["permission_requested"]["sandbox"] == "workspace-write"
    assert all(profile["model"] == "gpt-6-luna" for profile in profiles.values())
    assert all(profile["service_tier"] == "default" for profile in profiles.values())
    packets = service.get("run.sim01")["continuity"]
    assert any(item["role"] == "validator" for item in packets)
    assert any(item["role"] == "implementer" for item in packets)
    assert all("conversation" not in item and "prompt" not in item for item in packets)


@pytest.mark.asyncio
async def test_exhausted_correction_cycles_block_without_checkpoint_or_push(
    tmp_path: Path,
) -> None:
    service, _quota, _prepared, ids = _harness(tmp_path)
    script = _approved_script(ids)
    first = script.milestones[ids[0]].model_copy(
        update={"validator_verdicts": [ValidatorVerdict.CHANGES_REQUIRED]}
    )
    script = script.model_copy(update={"milestones": {**script.milestones, ids[0]: first}})
    with pytest.raises(ExecutionError, match="approval gate failed"):
        await service.simulate("run.sim01", script)
    state = service.get("run.sim01")
    assert state["state"] == "BLOCKED"
    assert state["checkpoints"] == []
    assert state["publication"]["state"] == "NOT_REQUESTED"


@pytest.mark.asyncio
async def test_invalid_orchestrator_scope_is_rejected_before_implementation(
    tmp_path: Path,
) -> None:
    service, _quota, _prepared, ids = _harness(tmp_path)
    script = _approved_script(ids)
    proposal = {
        "schema_version": "1.0",
        "execution_id": "run.sim01",
        "milestone_id": ids[0],
        "task_id": "bad-task",
        "requesting_role": "orchestrator",
        "recipient_role": "implementer",
        "objective": "Try to widen the scope.",
        "scope": ["README.md"],
        "constraints": ["no-recursive-delegation", "no-publication"],
        "acceptance_criteria": [f"{ids[0]}-AC01", f"{ids[0]}-AC02"],
        "references": [f"milestones/{ids[0]}.md"],
        "base_sha": service.get("run.sim01")["base_sha"],
        "workspace": service.get("run.sim01")["worktree_path"],
        "model": "gpt-6-luna",
        "effort": "low",
        "permission": {
            "approval_policy": "never",
            "sandbox": "workspace-write",
            "network_access": False,
            "additional_roots": [],
            "allow_publish": False,
        },
        "expected_deliverables": ["README.md"],
    }
    bad = script.milestones[ids[0]].model_copy(update={"task_proposal": proposal})
    script = script.model_copy(update={"milestones": {**script.milestones, ids[0]: bad}})
    with pytest.raises(ExecutionError, match="exceeds its authorization"):
        await service.simulate("run.sim01", script)
    state = service.get("run.sim01")
    assert state["state"] == "BLOCKED"
    assert state["checkpoints"] == []


@pytest.mark.asyncio
async def test_validator_write_outside_evidence_scope_blocks_checkpoint(tmp_path: Path) -> None:
    service, _quota, _prepared, ids = _harness(tmp_path)
    script = _approved_script(ids)
    bad = script.milestones[ids[0]].model_copy(
        update={"validator_files": {"src/unauthorized.txt": "production mutation\n"}}
    )
    script = script.model_copy(update={"milestones": {**script.milestones, ids[0]: bad}})
    with pytest.raises(ExecutionError, match="outside its authorized scope"):
        await service.simulate("run.sim01", script)
    assert service.get("run.sim01")["checkpoints"] == []


@pytest.mark.asyncio
async def test_orchestrator_cannot_write_production_or_change_task_identity(
    tmp_path: Path,
) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    script = _approved_script(ids)
    first = script.milestones[ids[0]].model_copy(
        update={"orchestrator_files": {"src/unauthorized.txt": "production write\n"}}
    )
    script = script.model_copy(update={"milestones": {**script.milestones, ids[0]: first}})
    with pytest.raises(ExecutionError, match="Orchestrator changed paths"):
        await service.simulate("run.sim01", script)
    state = service.get("run.sim01")
    assert state["state"] == "BLOCKED"
    assert state["checkpoints"] == []
    assert (Path(prepared["worktree_path"]) / "src/unauthorized.txt").is_file()

    service, _quota, _prepared, ids = _harness(tmp_path / "second")
    script = _approved_script(ids)
    bad = script.milestones[ids[0]].model_copy(
        update={"task_proposal": {"requesting_role": "implementer"}}
    )
    script = script.model_copy(update={"milestones": {**script.milestones, ids[0]: bad}})
    with pytest.raises(ExecutionError, match="only an authorized Orchestrator"):
        await service.simulate("run.sim01", script)
    assert service.get("run.sim01")["checkpoints"] == []


@pytest.mark.asyncio
async def test_unreviewed_worktree_change_after_approval_blocks_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    original = service.preparations.checkpoint_preview
    changed = False

    def external_change(preparation_id, files, message):
        nonlocal changed
        if not changed:
            changed = True
            (Path(prepared["worktree_path"]) / "README.md").write_text(
                "external change after review\n", encoding="utf-8"
            )
        return original(preparation_id, files, message)

    monkeypatch.setattr(service.preparations, "checkpoint_preview", external_change)
    with pytest.raises(ExecutionError, match="worktree requires reconciliation"):
        await service.simulate("run.sim01", _approved_script(ids))
    state = service.get("run.sim01")
    assert state["state"] == "RECOVERY_REQUIRED"
    assert state["completed_milestones"] == []
    assert len(service.preparations.operations.read()["checkpoints"]) == 1
    assert (Path(prepared["worktree_path"]) / "README.md").read_text() == (
        "external change after review\n"
    )


@pytest.mark.asyncio
async def test_missing_criteria_and_nonexistent_evidence_never_approve(tmp_path: Path) -> None:
    service, _quota, _prepared, ids = _harness(tmp_path)
    script = _approved_script(ids)
    bad = script.milestones[ids[0]].model_copy(
        update={"covered_criteria": [], "reported_evidence_refs": ["artifact:not-present"]}
    )
    script = script.model_copy(update={"milestones": {**script.milestones, ids[0]: bad}})
    with pytest.raises(ExecutionError, match="approval gate failed"):
        await service.simulate("run.sim01", script)
    assert service.get("run.sim01")["checkpoints"] == []


@pytest.mark.asyncio
async def test_required_validation_failure_blocks_before_checkpoint(tmp_path: Path) -> None:
    service, _quota, _prepared, ids = _harness(tmp_path, validation_command="false")
    # This command exits nonzero naturally when the authorized worktree is dirty.
    script = _approved_script(ids)
    with pytest.raises(ExecutionError, match="required validation command failed"):
        await service.simulate("run.sim01", script)
    assert service.get("run.sim01")["checkpoints"] == []


@pytest.mark.asyncio
async def test_remote_divergence_prevents_publication(tmp_path: Path) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    bare = Path(prepared["proposal"]["remote_urls"]["fetch"][0])
    diverge = tmp_path / "diverge"
    subprocess.run(["git", "clone", str(bare), str(diverge)], check=True, capture_output=True)
    _git(diverge, "checkout", "-b", prepared["proposal"]["target_branch"])
    _git(diverge, "config", "user.name", "External")
    _git(diverge, "config", "user.email", "external@example.invalid")
    (diverge / "external.txt").write_text("remote divergence\n", encoding="utf-8")
    _git(diverge, "add", "--", "external.txt")
    _git(diverge, "commit", "--no-verify", "-m", "external change")
    _git(diverge, "push", "origin", prepared["proposal"]["target_branch"])
    with pytest.raises(ExecutionError, match="publication requires remote reconciliation"):
        await service.simulate("run.sim01", _approved_script(ids))
    state = service.get("run.sim01")
    assert state["completed_milestones"] == ids
    assert state["publication"]["state"] == "RECONCILIATION_REQUIRED"
    assert state["state"] == "PUBLICATION_PENDING"


@pytest.mark.asyncio
async def test_pause_resume_and_process_recovery_do_not_start_live_runtime(
    tmp_path: Path,
) -> None:
    service, quota, _prepared, _ids = _harness(tmp_path)
    paused = await service.request_pause("run.sim01")
    assert paused["state"] == "PAUSED"
    resumed = await service.resume("run.sim01")
    assert resumed["state"] == "READY"
    service.store.update(
        "run.sim01",
        "test.crash_marker",
        {},
        lambda state: state.update({"state": "RUNNING"}),
    )
    restarted = ExecutionService(
        projects=service.projects,
        plans=service.plans,
        preparations=service.preparations,
        quotas=quota,  # type: ignore[arg-type]
        data_dir=service.store.root.parent,
        git=service.git,
    )
    restarted.recover_abandoned()
    assert restarted.get("run.sim01")["state"] == "RECOVERY_REQUIRED"
    with pytest.raises(AutonomyDisabledError):
        restarted.start_live("run.sim01")


@pytest.mark.asyncio
async def test_failed_stop_persistence_still_closes_admission_and_requests_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, quota, _prepared, _ids = _harness(tmp_path)
    original = service.store.update

    def fail_stop(execution_id, event, details, mutate):
        if event == "execution.stopping":
            raise StorageError("simulated stop persistence failure")
        return original(execution_id, event, details, mutate)

    monkeypatch.setattr(service.store, "update", fail_stop)
    with pytest.raises(StorageError, match="stop persistence failure"):
        await service.request_pause("run.sim01")
    assert quota.stop_requests == 1
    with pytest.raises(ExecutionError, match="blocked in memory"):
        await service._preflight(service.get("run.sim01"))


@pytest.mark.asyncio
async def test_quota_preflight_blocks_simulation_before_any_role_session(tmp_path: Path) -> None:
    service, quota, _prepared, ids = _harness(tmp_path)
    quota.record["status"] = "PAUSED"
    with pytest.raises(BudgetPolicyError, match="fresh quota"):
        await service.simulate("run.sim01", _approved_script(ids))
    state = service.get("run.sim01")
    assert state["state"] == "READY"
    assert state["sessions"] == []
    assert state["checkpoints"] == []


@pytest.mark.asyncio
async def test_effort_escalation_is_reserved_atomically_and_survives_restart(
    tmp_path: Path,
) -> None:
    service, quota, _prepared, ids = _harness(tmp_path)
    milestone_id = ids[0]
    initial = service.get("run.sim01")["effort_ledger"][milestone_id]["implementer"]
    assert initial["current"] == "low"
    assert service.reserve_effort(
        "run.sim01", milestone_id, "implementer", "low", operation_id="same", reason="continue"
    ) == {"kind": "continuation", "effort": "low"}

    calls = await asyncio.gather(
        asyncio.to_thread(
            service.reserve_effort,
            "run.sim01",
            milestone_id,
            "implementer",
            "medium",
            operation_id="scale-a",
            reason="test concurrency",
        ),
        asyncio.to_thread(
            service.reserve_effort,
            "run.sim01",
            milestone_id,
            "implementer",
            "medium",
            operation_id="scale-b",
            reason="test concurrency",
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(item, dict) for item in calls) == 1
    assert sum(isinstance(item, ExecutionError) for item in calls) == 1
    state = service.get("run.sim01")
    reservation = state["effort_ledger"][milestone_id]["implementer"]["reservation"]
    assert reservation["status"] == "PENDING"
    operation_id = reservation["operation_id"]

    restarted = ExecutionService(
        projects=service.projects,
        plans=service.plans,
        preparations=service.preparations,
        quotas=quota,  # type: ignore[arg-type]
        data_dir=service.store.root.parent,
        git=service.git,
    )
    assert restarted.get("run.sim01")["effort_ledger"][milestone_id]["implementer"][
        "reservation"
    ]["operation_id"] == operation_id
    rejected = restarted.settle_effort(
        "run.sim01", milestone_id, "implementer", operation_id=operation_id, outcome="rejected"
    )
    assert rejected["current_effort"] == "low"
    assert rejected["escalation_status"] == "AVAILABLE"
    retry = restarted.reserve_effort(
        "run.sim01",
        milestone_id,
        "implementer",
        "medium",
        operation_id="scale-retry",
        reason="retry after explicit pre-send rejection",
    )
    assert retry["kind"] == "escalation_reserved"
    pending = restarted.settle_effort(
        "run.sim01", milestone_id, "implementer", operation_id="scale-retry", outcome="ambiguous"
    )
    assert pending["escalation_status"] == "AMBIGUOUS"
    with pytest.raises(ExecutionError, match="pending reconciliation"):
        restarted.reserve_effort(
            "run.sim01",
            milestone_id,
            "implementer",
            "medium",
            operation_id="scale-c",
            reason="must not duplicate ambiguous work",
        )
    settled = restarted.settle_effort(
        "run.sim01", milestone_id, "implementer", operation_id="scale-retry", outcome="accepted"
    )
    assert settled["current_effort"] == "medium"
    assert restarted.reserve_effort(
        "run.sim01",
        milestone_id,
        "implementer",
        "medium",
        operation_id="continue-after-scale",
        reason="continue at current effort",
    ) == {"kind": "continuation", "effort": "medium"}
    with pytest.raises(ExecutionError, match="cannot be reduced"):
        restarted.reserve_effort(
            "run.sim01",
            milestone_id,
            "implementer",
            "low",
            operation_id="downgrade",
            reason="unauthorized downgrade",
        )
    with pytest.raises(ExecutionError, match="outside the authorized profile"):
        restarted.reserve_effort(
            "run.sim01",
            milestone_id,
            "implementer",
            "high",
            operation_id="scale-again",
            reason="second escalation",
        )


@pytest.mark.asyncio
async def test_pause_during_validation_blocks_checkpoint_and_next_milestone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agent_studio.executions as execution_module

    service, _quota, _prepared, ids = _harness(tmp_path)
    started = threading.Event()
    release = threading.Event()
    original = execution_module.run_authorized_check

    def blocked_check(check):
        started.set()
        if not release.wait(timeout=5):
            raise RuntimeError("test release was not signalled")
        return original(check)

    monkeypatch.setattr(execution_module, "run_authorized_check", blocked_check)
    running = asyncio.create_task(service.simulate("run.sim01", _approved_script(ids)))
    try:
        assert await asyncio.wait_for(asyncio.to_thread(started.wait, 3), timeout=4)
        paused = await service.request_pause("run.sim01")
        assert paused["state"] == "PAUSED"
    finally:
        release.set()
    with pytest.raises(ExecutionError, match="admission is closed|blocked in memory"):
        await running
    state = service.get("run.sim01")
    assert state["completed_milestones"] == []
    assert state["checkpoints"] == []
    assert state["milestones"][ids[1]]["state"] == "PENDING"
    assert state["current_task_state"] == "PAUSED"
    assert state["tasks"][-1]["status"] == "PAUSED"


@pytest.mark.asyncio
async def test_commit_crash_reconciles_registered_checkpoint_without_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, quota, prepared, ids = _harness(tmp_path)
    original_update = service.store.update
    failed = False

    def crash_after_git_effect(execution_id, event, details, mutate):
        nonlocal failed
        if event == "git.checkpoint_created" and not failed:
            failed = True
            raise StorageError("simulated persistence crash after checkpoint")
        return original_update(execution_id, event, details, mutate)

    monkeypatch.setattr(service.store, "update", crash_after_git_effect)
    with pytest.raises(ExecutionError, match="requires reconciliation"):
        await service.simulate("run.sim01", _approved_script(ids))
    monkeypatch.setattr(service.store, "update", original_update)
    state = service.get("run.sim01")
    assert state["git_intents"][-1]["status"] == "pending"
    service.recover_abandoned()
    assert service.get("run.sim01")["state"] == "RECOVERY_REQUIRED"
    recovered = await service.reconcile("run.sim01")
    assert recovered["state"] == "PAUSED"
    assert recovered["completed_milestones"] == [ids[0]]
    assert len(service.preparations.operations.read()["checkpoints"]) == 1
    await service.resume("run.sim01")
    completed = await service.simulate("run.sim01", _approved_script(ids))
    assert completed["state"] == "COMPLETED"
    assert completed["completed_milestones"] == ids
    assert len(service.preparations.operations.read()["checkpoints"]) == 3
    assert quota.record["status"] == "PAUSED"
    assert prepared["id"] == completed["preparation_id"]


@pytest.mark.asyncio
async def test_push_crash_reconciles_remote_sha_without_repeating_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    original_update = service.store.update
    failed = False

    def crash_after_remote_effect(execution_id, event, details, mutate):
        nonlocal failed
        if event == "publication.verified" and not failed:
            failed = True
            raise StorageError("simulated persistence crash after push")
        return original_update(execution_id, event, details, mutate)

    monkeypatch.setattr(service.store, "update", crash_after_remote_effect)
    with pytest.raises(StorageError, match="simulated persistence crash"):
        await service.simulate("run.sim01", _approved_script(ids))
    monkeypatch.setattr(service.store, "update", original_update)
    pending = service.get("run.sim01")
    assert pending["state"] == "PUBLICATION_PENDING"
    assert pending["publication"]["state"] == "INTENT_RECORDED"
    remote = service.git.remote_state(
        Path(prepared["worktree_path"]), "origin", prepared["proposal"]["target_branch"]
    )
    assert remote == pending["last_validated_sha"]
    service.recover_abandoned()
    recovered = await service.reconcile("run.sim01")
    assert recovered["state"] == "COMPLETED"
    assert recovered["publication"]["state"] == "VERIFIED"
    assert recovered["publication"]["remote_sha"] == remote


def test_execution_state_rejects_illegal_transition() -> None:
    from agent_studio.executions import _transition_execution

    state = {"state": "COMPLETED"}
    with pytest.raises(ExecutionError, match="invalid execution transition"):
        _transition_execution(state, "RUNNING")


@pytest.mark.asyncio
async def test_duplicate_supervisor_run_is_rejected_by_process_lease(tmp_path: Path) -> None:
    service, _quota, _prepared, ids = _harness(tmp_path)
    script = _approved_script(ids)
    first = asyncio.create_task(service.simulate("run.sim01", script))
    await asyncio.sleep(0)
    with pytest.raises(ExecutionError, match="another Agent Studio execution supervisor"):
        await service.simulate("run.sim01", script)
    await first
