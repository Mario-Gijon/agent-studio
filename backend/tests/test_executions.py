from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from agent_studio.agents.contracts import FindingSeverity, ValidatorVerdict
from agent_studio.agents.validation import snapshot_worktree
from agent_studio.codex.app_server import CodexAppServer
from agent_studio.codex.executor import CodexRoleExecutor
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
from agent_studio.projects.git import GitOperationError, GitService
from agent_studio.projects.registry import ProjectRegistry, SettingsService
from agent_studio.projects.service import PreparationError, PreparationService, ProjectPlanService
from agent_studio.projects.state import OperationStore
from agent_studio.quotas import BudgetPolicyError
from agent_studio.storage import StorageError

JSONRPC_EXECUTION_SERVER = (
    Path(__file__).parent / "fixtures" / "codex_app_server_0175_simulator.py"
).read_text(encoding="utf-8")


class ProtocolSimulationAppServer(CodexAppServer):
    @property
    def protocol_simulation(self) -> bool:
        return True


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

    async def close_execution(self, execution_id: str, reason: str) -> dict[str, Any]:
        result = await self.request_stop(execution_id, reason)
        if result["interruption"].get("confirmed") is True:
            self.record["status"] = "CLOSED"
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
            "evidence": (
                {
                    "screenshots": {
                        "enabled": True,
                        "viewports": [{"width": 390, "height": 844}],
                    },
                    "console_errors": True,
                }
                if index == 1
                else {}
            ),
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
    codex_server: CodexAppServer | None = None,
    role_permissions: dict[str, dict[str, dict[str, Any]]] | None = None,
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
        codex_server=codex_server,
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
        role_permissions=role_permissions or {},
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


def _protocol_server() -> CodexAppServer:
    command = (
        sys.executable,
        "-u",
        "-c",
        JSONRPC_EXECUTION_SERVER,
        "--disable",
        "multi_agent",
        "--disable",
        "multi_agent_v2",
        "test-server",
    )
    server = ProtocolSimulationAppServer(command=command, request_timeout=5, turn_start_timeout=5)
    server.turn_start_gate = lambda *_args, **_kwargs: None
    server.turn_start_dispatch_guard = lambda *_args, **_kwargs: None
    server.turn_start_result_handler = lambda *_args, **_kwargs: None
    return server


def test_protocol_simulation_executor_rejects_regular_app_server() -> None:
    with pytest.raises(ValueError, match="requires a simulated App Server adapter"):
        CodexRoleExecutor(CodexAppServer(), evidence_mode="codex_protocol_simulation")


def test_evidence_requirements_are_preserved_per_milestone(tmp_path: Path) -> None:
    service, _quota, _prepared, _ids = _harness(tmp_path)
    first = service.get("run.sim01")["milestones"]["SIM.01"]
    second = service.get("run.sim01")["milestones"]["SIM.02"]
    assert first["evidence_requirements"]["screenshots"]["viewports"] == [
        {"width": 390, "height": 844}
    ]
    assert first["evidence_requirements"]["console_errors"] is True
    assert second["evidence_requirements"] == {}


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
async def test_supervisor_uses_codex_app_server_jsonrpc_simulation_for_three_milestones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _protocol_server()
    rpc_log = tmp_path / "rpc-methods.log"
    monkeypatch.setenv("AGENT_STUDIO_TEST_RPC_LOG", str(rpc_log))
    service, _quota, _prepared, ids = _harness(tmp_path, codex_server=server)
    monkeypatch.setenv("AGENT_STUDIO_TEST_CORRECTION", "1")
    await server.start()
    try:
        result = await service._exercise_codex_protocol(
            "run.sim01",
            CodexRoleExecutor(server, event_timeout=5, evidence_mode="codex_protocol_simulation"),
        )
    finally:
        await server.close()

    assert result["state"] == "COMPLETED"
    assert result["completed_milestones"] == ids
    assert len(result["checkpoints"]) == 3
    assert len(result["sessions"]) == 11
    assert len({session["thread_id"] for session in result["sessions"]}) == 11
    assert {session["role"] for session in result["sessions"]} == {
        "orchestrator",
        "implementer",
        "validator",
    }
    assert {session["mode"] for session in result["sessions"]} == {"codex_protocol_simulation"}
    assert {turn["source"] for turn in result["role_turns"]} == {"codex_protocol_simulation"}
    assert all(turn["status"] == "completed" for turn in result["role_turns"])
    assert all(turn["effective_effort_confirmed"] is False for turn in result["role_turns"])
    assert all(turn["usage"] for turn in result["role_turns"])
    assert any(
        finding.get("finding_id") == "FIXTURE.MISSING-BEHAVIOR" for finding in result["findings"]
    )
    assert len([turn for turn in result["role_turns"] if turn["role"] == "orchestrator"]) == 4
    methods = rpc_log.read_text(encoding="utf-8").splitlines()
    assert methods.count("thread/start") == 11
    assert methods.count("turn/start") == len(result["role_turns"])
    assert all(
        entry["current"] == entry["initial"]
        for milestone in result["effort_ledger"].values()
        for entry in milestone.values()
    )


@pytest.mark.asyncio
async def test_context_exhaustion_uses_one_budgeted_native_compaction_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _protocol_server()
    rpc_log = tmp_path / "context-rpc-methods.log"
    monkeypatch.setenv("AGENT_STUDIO_TEST_CONTEXT_RECOVERY", "1")
    monkeypatch.setenv("AGENT_STUDIO_TEST_RPC_LOG", str(rpc_log))
    service, _quota, _prepared, ids = _harness(tmp_path, codex_server=server)
    await server.start()
    try:
        result = await service._exercise_codex_protocol(
            "run.sim01",
            CodexRoleExecutor(server, event_timeout=5, evidence_mode="codex_protocol_simulation"),
        )
    finally:
        await server.close()

    assert result["state"] == "COMPLETED"
    assert result["completed_milestones"] == ids
    operations = [
        turn for turn in result["role_turns"] if turn.get("operation_kind") == "compaction"
    ]
    assert len(operations) == 1
    assert operations[0]["status"] == "completed"
    assert operations[0]["turn_id"] is None
    assert any(turn["status"] == "failed" for turn in result["role_turns"])
    assert any(turn["compacted"] for turn in result["role_turns"])
    methods = rpc_log.read_text(encoding="utf-8").splitlines()
    assert methods.count("thread/compact/start") == 1
    assert methods.count("turn/start") == len(result["role_turns"]) - 1


@pytest.mark.asyncio
async def test_repeated_context_exhaustion_pauses_with_changes_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _protocol_server()
    monkeypatch.setenv("AGENT_STUDIO_TEST_CONTEXT_RECOVERY", "1")
    monkeypatch.setenv("AGENT_STUDIO_TEST_CONTEXT_ALWAYS", "1")
    service, _quota, prepared, ids = _harness(tmp_path, codex_server=server)
    await server.start()
    try:
        with pytest.raises(ExecutionError, match="Codex role turn exhausted context"):
            await service._exercise_codex_protocol(
                "run.sim01",
                CodexRoleExecutor(
                    server, event_timeout=5, evidence_mode="codex_protocol_simulation"
                ),
            )
    finally:
        await server.close()

    state = service.get("run.sim01")
    assert state["state"] == "PAUSED"
    assert state["completed_milestones"] == []
    assert state["current_task_state"] == "PAUSED"
    assert (
        len([turn for turn in state["role_turns"] if turn.get("operation_kind") == "compaction"])
        == 1
    )
    assert (Path(prepared["worktree_path"]) / f"src/{ids[0].lower()}.txt").read_text(
        encoding="utf-8"
    ) == "partial implementation\n"


@pytest.mark.asyncio
async def test_invalid_codex_structured_result_blocks_without_python_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _protocol_server()
    rpc_log = tmp_path / "invalid-result-rpc-methods.log"
    monkeypatch.setenv("AGENT_STUDIO_TEST_INVALID_RESULT", "1")
    monkeypatch.setenv("AGENT_STUDIO_TEST_RPC_LOG", str(rpc_log))
    service, _quota, _prepared, _ids = _harness(tmp_path, codex_server=server)
    await server.start()
    try:
        with pytest.raises(ExecutionError, match="structured result violates its output contract"):
            await service._exercise_codex_protocol(
                "run.sim01",
                CodexRoleExecutor(
                    server, event_timeout=5, evidence_mode="codex_protocol_simulation"
                ),
            )
    finally:
        await server.close()

    state = service.get("run.sim01")
    assert state["state"] == "BLOCKED"
    assert state["checkpoints"] == []
    assert state["findings"] == []
    assert len(state["role_turns"]) == 2
    assert rpc_log.read_text(encoding="utf-8").splitlines().count("turn/start") == 2
    with pytest.raises(AutonomyDisabledError):
        service.start_live("run.sim01")


@pytest.mark.asyncio
async def test_human_authorized_network_and_roots_reach_codex_session_profile(
    tmp_path: Path,
) -> None:
    additional_root = (tmp_path / "approved-shared").resolve()
    additional_root.mkdir()
    server = _protocol_server()
    permissions = {
        "SIM.01": {
            "implementer": {
                "approval_policy": "never",
                "sandbox": "workspace-write",
                "network_access": True,
                "additional_roots": [str(additional_root)],
                "explicit_network_authorization": True,
                "explicit_roots_authorization": True,
            }
        }
    }
    service, _quota, prepared, ids = _harness(
        tmp_path, codex_server=server, role_permissions=permissions
    )
    await server.start()
    try:
        session = await service._create_role_session(
            "run.sim01",
            ids[0],
            "implementer",
            "TASK.PERMISSION",
            0,
            CodexRoleExecutor(server),
        )
        managed = server._owned_session(session.thread_id or "")
    finally:
        await server.close()

    assert managed.policy_confirmed is True
    assert managed.sandbox == "workspace-write"
    assert managed.permission_requested is not None
    assert managed.permission_requested.network_access is True
    assert managed.permission_requested.additional_roots == (str(additional_root),)
    state = service.get("run.sim01")
    role_permission = state["sessions"][-1]["permission_requested"]
    assert role_permission["network_access"] is True
    assert role_permission["additional_roots"] == [str(additional_root)]
    assert prepared["worktree_path"] == managed.workspace.as_posix()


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
    with pytest.raises(ExecutionError, match="structured result violates its output contract"):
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
async def test_no_change_checkpoint_rechecks_approved_tree_identity(tmp_path: Path) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    state = service.get("run.sim01")
    workspace = Path(prepared["worktree_path"])
    changed = workspace / f"src/{ids[0].lower()}.txt"
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text("approved then removed\n", encoding="utf-8")
    approved_sha = snapshot_worktree(service.git, workspace).tree_sha
    changed.unlink()
    service.store.update(
        "run.sim01",
        "test.checkpointing_without_changes",
        {},
        lambda value: value["milestones"][ids[0]].update({"state": "CHECKPOINTING"}),
    )

    with pytest.raises(ExecutionError, match="no-change checkpoint tree differs"):
        await service._checkpoint("run.sim01", ids[0], approved_sha)
    assert service.get("run.sim01")["completed_milestones"] == []
    assert state["branch"] == service.get("run.sim01")["branch"]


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
    state = service.get("run.sim01")
    assert state["checkpoints"] == []
    assert len(state["checks"]) == 1
    check = state["checks"][0]
    assert check["milestone_id"] == ids[0]
    assert check["command_id"] == "check-1"
    assert check["exit_code"] != 0
    assert check["duration_ms"] >= 0
    failed_event = next(
        event for event in service.events("run.sim01") if event["event"] == "validation.failed"
    )
    assert failed_event["details"]["tree_sha"] == check["tree_sha"]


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
    assert state["completed_milestones"] == [ids[0]]
    assert state["publication"]["state"] == "RECONCILIATION_REQUIRED"
    assert state["state"] == "PUBLICATION_PENDING"
    assert state["publication"]["history"][-1]["state"] == "BLOCKED_BEFORE_PUSH"
    assert state["publication"]["history"][-1]["identity"]["milestone_id"] == ids[0]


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
async def test_definitive_cancel_closes_admission_and_preserves_worktree(
    tmp_path: Path,
) -> None:
    service, quota, prepared, _ids = _harness(tmp_path)
    preserved = Path(prepared["worktree_path"]) / "pending-review.txt"
    preserved.parent.mkdir(parents=True, exist_ok=True)
    preserved.write_text("keep this work for inspection\n", encoding="utf-8")

    result = await service.request_cancel("run.sim01")

    assert result["state"] == "CANCELLED"
    assert result["budget_close"]["status"] == "CLOSED"
    assert result["stop_reason"] == "user_cancelled"
    assert preserved.read_text(encoding="utf-8") == "keep this work for inspection\n"
    assert quota.record["status"] == "CLOSED"
    with pytest.raises(ExecutionError, match="only a confirmed paused execution"):
        await service.resume("run.sim01")
    assert (await service.request_cancel("run.sim01"))["state"] == "CANCELLED"


@pytest.mark.asyncio
async def test_definitive_cancel_remains_unconfirmed_when_owned_work_is_ambiguous(
    tmp_path: Path,
) -> None:
    service, quota, _prepared, _ids = _harness(tmp_path)

    async def ambiguous_close(_execution_id: str, _reason: str) -> dict[str, Any]:
        quota.record["status"] = "INTERRUPTION_UNCONFIRMED"
        quota.record["interruption"] = {"confirmed": False}
        return dict(quota.record)

    quota.close_execution = ambiguous_close  # type: ignore[method-assign]
    result = await service.request_cancel("run.sim01")

    assert result["state"] == "INTERRUPTION_UNCONFIRMED"
    assert result["budget_close"]["status"] == "UNCONFIRMED"
    assert result["state"] != "CANCELLED"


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
async def test_budget_renewal_requires_explicit_binding_and_preserves_execution_identity(
    tmp_path: Path,
) -> None:
    service, quota, _prepared, _ids = _harness(tmp_path)
    before = service.get("run.sim01")
    old_id = before["budget_authorization"]["current_id"]
    new_id = str(uuid4())
    quota.record["current_authorization_id"] = new_id
    renewed = service.reauthorize_budget("run.sim01")

    assert renewed["state"] == "READY"
    assert renewed["budget_authorization"]["current_id"] == new_id
    assert renewed["authorization"]["digest"] == before["authorization"]["digest"]
    assert renewed["plan"] == before["plan"]
    assert renewed["sessions"] == []
    assert renewed["checkpoints"] == []
    history = renewed["budget_authorization"]["history"]
    assert history[-1]["old_authorization_id"] == old_id
    assert history[-1]["new_authorization_id"] == new_id
    assert history[-1]["consumption_observed"]["interruption"]["confirmed"] is True
    await service._preflight(renewed)

    quota.record["current_authorization_id"] = str(uuid4())
    with pytest.raises(BudgetPolicyError, match="bound budget authorization"):
        await service._preflight(renewed)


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
    assert (
        restarted.get("run.sim01")["effort_ledger"][milestone_id]["implementer"]["reservation"][
            "operation_id"
        ]
        == operation_id
    )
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
        assert await asyncio.wait_for(asyncio.to_thread(started.wait, 10), timeout=12)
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
async def test_interrupted_dirty_task_is_reconciled_and_resumed_without_new_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agent_studio.executions as execution_module

    service, quota, prepared, ids = _harness(tmp_path)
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
        assert await asyncio.wait_for(asyncio.to_thread(started.wait, 10), timeout=12)
        await service.request_pause("run.sim01")
    finally:
        release.set()
    with pytest.raises(ExecutionError, match="admission is closed|blocked in memory"):
        await running

    paused = service.get("run.sim01")
    task_id = paused["current_task"]
    attempt = paused["tasks"][-1]["attempt"]
    pending_path = Path(prepared["worktree_path"]) / f"src/{ids[0].lower()}.txt"
    assert pending_path.is_file()
    service.store.update(
        "run.sim01",
        "test.simulated_process_loss",
        {},
        lambda state: state.update({"state": "RUNNING"}),
    )
    service.recover_abandoned()
    reconciled = await service.reconcile("run.sim01")
    assert reconciled["state"] == "PAUSED"
    assert reconciled["recovery_classification"]["class"] == "A"
    assert reconciled["current_task"] == task_id
    assert reconciled["tasks"][-1]["attempt"] == attempt
    assert pending_path.is_file()

    resumed = await service.resume("run.sim01")
    assert resumed["state"] == "READY"
    assert resumed["current_task"] == task_id
    assert resumed["tasks"][-1]["attempt"] == attempt
    monkeypatch.setattr(execution_module, "run_authorized_check", original)
    completed = await service.simulate("run.sim01", _approved_script(ids))
    assert completed["state"] == "COMPLETED"
    assert completed["completed_milestones"] == ids
    assert [task["task_id"] for task in completed["tasks"]].count(task_id) == 1
    assert (
        next(task for task in completed["tasks"] if task["task_id"] == task_id)["attempt"]
        == attempt
    )
    assert quota.record["status"] == "PAUSED"


@pytest.mark.parametrize("classification", ["B", "C", "D"])
@pytest.mark.asyncio
async def test_ambiguous_foreign_and_unreconcilable_work_remain_blocked(
    tmp_path: Path, classification: str
) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    state = service.get("run.sim01")
    task_id = "task.recovery"
    scope = [f"src/{ids[0].lower()}.txt"]

    def install_interrupted_task(current: dict[str, Any]) -> None:
        current["state"] = "RECOVERY_REQUIRED"
        current["current_milestone"] = ids[0]
        current["current_task"] = task_id
        current["current_task_state"] = "PAUSED"
        current["milestones"][ids[0]]["state"] = "PAUSED"
        current["budget_close"]["status"] = "PAUSED"
        current["tasks"].append(
            {
                "task_id": task_id,
                "milestone_id": ids[0],
                "status": "PAUSED",
                "history": ["IMPLEMENTING", "PAUSED"],
                "scope": scope,
                "attempt": 0,
            }
        )
        if classification == "B":
            current["role_turns"].append(
                {
                    "task_id": task_id,
                    "thread_id": "runtime-unknown",
                    "turn_id": "turn-unknown",
                    "status": "inProgress",
                }
            )
        elif classification == "D":
            current["worktree_path"] = str(Path(state["plan"]["bindings"]["repository"]).parent)

    service.store.update("run.sim01", "test.install_interrupted_task", {}, install_interrupted_task)
    worktree = Path(prepared["worktree_path"])
    preserved = worktree / "README.md"
    if classification == "C":
        preserved.write_text("unrelated user work\n", encoding="utf-8")

    reconciled = await service.reconcile("run.sim01")
    assert reconciled["state"] == "RECOVERY_REQUIRED"
    assert reconciled["recovery_classification"]["class"] == classification
    assert preserved.read_text(encoding="utf-8") == (
        "unrelated user work\n" if classification == "C" else "base\n"
    )


@pytest.mark.asyncio
async def test_restart_reconciles_persisted_codex_ownership_before_dirty_task_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agent_studio.executions as execution_module

    runtime_state = tmp_path / "app-server-state.json"
    monkeypatch.setenv("AGENT_STUDIO_TEST_STATE_FILE", str(runtime_state))
    monkeypatch.setenv("AGENT_STUDIO_TEST_RESUME_FAILURE", "1")
    server_before = _protocol_server()
    rpc_log = tmp_path / "restart-rpc-methods.log"
    monkeypatch.setenv("AGENT_STUDIO_TEST_RPC_LOG", str(rpc_log))
    service, quota, prepared, ids = _harness(tmp_path, codex_server=server_before)
    started = threading.Event()
    release = threading.Event()
    original_check = execution_module.run_authorized_check

    def blocked_check(check):
        started.set()
        if not release.wait(timeout=5):
            raise RuntimeError("test release was not signalled")
        return original_check(check)

    monkeypatch.setattr(execution_module, "run_authorized_check", blocked_check)
    await server_before.start()
    running = asyncio.create_task(
        service._exercise_codex_protocol(
            "run.sim01",
            CodexRoleExecutor(
                server_before, event_timeout=5, evidence_mode="codex_protocol_simulation"
            ),
        )
    )
    try:
        assert await asyncio.wait_for(asyncio.to_thread(started.wait, 10), timeout=12)
        await service.request_pause("run.sim01")
    finally:
        release.set()
    with pytest.raises(ExecutionError, match="admission is closed|blocked in memory"):
        await running
    await server_before.close()

    old_state = service.get("run.sim01")
    task_id = old_state["current_task"]
    attempt = old_state["tasks"][-1]["attempt"]
    service.store.update(
        "run.sim01",
        "test.simulated_app_restart",
        {},
        lambda state: state.update({"state": "RUNNING"}),
    )
    service.recover_abandoned()

    server_after = _protocol_server()
    restarted = ExecutionService(
        projects=service.projects,
        plans=service.plans,
        preparations=service.preparations,
        quotas=quota,  # type: ignore[arg-type]
        data_dir=service.store.root.parent,
        git=service.git,
        codex_server=server_after,
    )
    await server_after.start()
    try:
        reconciled = await restarted.reconcile("run.sim01")
        assert reconciled["state"] == "PAUSED"
        assert "thread/turns/list" in rpc_log.read_text(encoding="utf-8").splitlines()
        assert reconciled["recovery_classification"]["class"] == "A"
        assert reconciled["current_task"] == task_id
        restored = server_after.managed_sessions_for_execution("run.sim01")
        assert len(restored) == 2
        superseded = [item for item in reconciled["sessions"] if item.get("status") == "superseded"]
        assert len(superseded) == 1
        superseded_thread_id = superseded[0]["thread_id"]
        resumed = await restarted.resume("run.sim01")
        assert resumed["tasks"][-1]["attempt"] == attempt
        monkeypatch.setattr(execution_module, "run_authorized_check", original_check)
        completed = await restarted._exercise_codex_protocol(
            "run.sim01",
            CodexRoleExecutor(
                server_after, event_timeout=5, evidence_mode="codex_protocol_simulation"
            ),
        )
    finally:
        await server_after.close()

    assert completed["state"] == "COMPLETED"
    assert completed["completed_milestones"] == ids
    assert [task["task_id"] for task in completed["tasks"]].count(task_id) == 1
    assert completed["tasks"][0]["attempt"] == attempt
    assert any(
        item.get("replaces_thread_id") == superseded_thread_id for item in completed["sessions"]
    )
    assert Path(prepared["worktree_path"]).is_dir()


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
async def test_commit_effect_before_preparation_registration_is_reconciled_by_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    operations = service.preparations.operations
    original_append = operations.append_checkpoint

    def crash_before_registration(_checkpoint):
        raise StorageError("simulated operation-store crash after Git commit")

    monkeypatch.setattr(operations, "append_checkpoint", crash_before_registration)
    with pytest.raises(ExecutionError, match="requires reconciliation"):
        await service.simulate("run.sim01", _approved_script(ids))
    monkeypatch.setattr(operations, "append_checkpoint", original_append)
    pending = service.get("run.sim01")
    intent = pending["git_intents"][-1]
    assert intent["status"] == "pending"
    head = service.git.inspect(service.git.inspect_repository(Path(prepared["worktree_path"])))
    assert head["head_sha"] != intent["head_sha"]

    service.recover_abandoned()
    recovered = await service.reconcile("run.sim01")
    assert recovered["state"] == "PAUSED"
    assert recovered["completed_milestones"] == [ids[0]]
    records = service.preparations.operations.read()["checkpoints"]
    assert len(records) == 1
    assert records[0]["intent_identity"] == intent["identity"]
    assert (
        service.git.inspect(service.git.inspect_repository(Path(prepared["worktree_path"]))) == head
    )


@pytest.mark.asyncio
async def test_checkpoint_intent_without_git_effect_stays_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    original = service.preparations.create_checkpoint

    def crash_before_commit(*_args, **_kwargs):
        raise PreparationError("simulated crash before commit")

    monkeypatch.setattr(service.preparations, "create_checkpoint", crash_before_commit)
    with pytest.raises(ExecutionError, match="requires reconciliation"):
        await service.simulate("run.sim01", _approved_script(ids))
    monkeypatch.setattr(service.preparations, "create_checkpoint", original)
    before = service.git.inspect(service.git.inspect_repository(Path(prepared["worktree_path"])))
    service.recover_abandoned()
    recovered = await service.reconcile("run.sim01")
    after = service.git.inspect(service.git.inspect_repository(Path(prepared["worktree_path"])))
    assert recovered["state"] == "RECOVERY_REQUIRED"
    assert recovered["git_intents"][-1]["status"] == "pending"
    assert before["head_sha"] == after["head_sha"]
    assert len(service.preparations.operations.read()["checkpoints"]) == 0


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
    assert recovered["state"] == "PAUSED"
    assert recovered["publication"]["state"] == "VERIFIED"
    assert recovered["publication"]["remote_sha"] == remote
    assert recovered["completed_milestones"] == [ids[0]]
    assert [item["state"] for item in recovered["publication"]["history"]] == ["VERIFIED"]
    await service.resume("run.sim01")
    completed = await service.simulate("run.sim01", _approved_script(ids))
    assert completed["state"] == "COMPLETED"
    assert completed["completed_milestones"] == ids
    assert len(completed["checkpoints"]) == 3
    operations = service.preparations.operations.read()
    assert len([item for item in operations["events"] if item["action"] == "push"]) == 3


@pytest.mark.asyncio
async def test_push_intent_without_remote_effect_stays_blocked_and_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    original_push = service.preparations.push

    def crash_before_push(*_args, **_kwargs):
        raise GitOperationError("simulated transport failure before push")

    monkeypatch.setattr(service.preparations, "push", crash_before_push)
    with pytest.raises(ExecutionError, match="publication requires remote reconciliation"):
        await service.simulate("run.sim01", _approved_script(ids))
    monkeypatch.setattr(service.preparations, "push", original_push)
    pending = service.get("run.sim01")
    remote_before = service.git.remote_state(
        Path(prepared["worktree_path"]),
        "origin",
        prepared["proposal"]["target_branch"],
        push=True,
    )
    assert pending["state"] == "PUBLICATION_PENDING"
    service.recover_abandoned()
    recovered = await service.reconcile("run.sim01")
    remote_after = service.git.remote_state(
        Path(prepared["worktree_path"]),
        "origin",
        prepared["proposal"]["target_branch"],
        push=True,
    )
    assert recovered["state"] == "RECOVERY_REQUIRED"
    assert recovered["git_intents"][-1]["status"] == "pending"
    assert remote_after == remote_before


@pytest.mark.parametrize("crash_milestone", ["SIM.02", "SIM.03"])
@pytest.mark.asyncio
async def test_restart_after_checkpoint_publishes_completed_milestone_before_advancing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    crash_milestone: str,
) -> None:
    service, _quota, prepared, ids = _harness(tmp_path)
    original_run_milestone = service._run_milestone
    crash_after_index = ids.index(crash_milestone)

    async def crash_after_checkpoint(execution_id, milestone_id, executor):
        await original_run_milestone(execution_id, milestone_id, executor)
        if milestone_id == crash_milestone:
            service.store.update(
                execution_id,
                "test.process_restarted_after_checkpoint",
                {"milestone_id": milestone_id},
                lambda current: current.update(
                    {
                        "state": "RECOVERY_REQUIRED",
                        "stop_reason": "process_restart_requires_reconciliation",
                    }
                ),
            )
            raise RuntimeError("simulated process loss before publication intent")

    monkeypatch.setattr(service, "_run_milestone", crash_after_checkpoint)
    with pytest.raises(RuntimeError, match="simulated process loss"):
        await service.simulate("run.sim01", _approved_script(ids))
    monkeypatch.setattr(service, "_run_milestone", original_run_milestone)

    interrupted = service.get("run.sim01")
    assert interrupted["state"] == "RECOVERY_REQUIRED"
    assert interrupted["completed_milestones"] == ids[: crash_after_index + 1]
    assert [item["milestone_id"] for item in interrupted["publication"]["history"]] == ids[
        :crash_after_index
    ]
    assert len(interrupted["checkpoints"]) == crash_after_index + 1

    reconciled = await service.reconcile("run.sim01")
    assert reconciled["state"] == "PAUSED"
    await service.resume("run.sim01")
    completed = await service.simulate("run.sim01", _approved_script(ids))

    assert completed["state"] == "COMPLETED"
    assert completed["completed_milestones"] == ids
    assert [item["milestone_id"] for item in completed["checkpoints"]] == ids
    assert [item["milestone_id"] for item in completed["publication"]["history"]] == ids
    assert all(item["state"] == "VERIFIED" for item in completed["publication"]["history"])
    operations = service.preparations.operations.read()
    assert len([item for item in operations["events"] if item["action"] == "push"]) == len(ids)
    remote = service.git.remote_state(
        Path(prepared["worktree_path"]), "origin", prepared["proposal"]["target_branch"]
    )
    assert remote == completed["last_validated_sha"]


def test_execution_state_rejects_illegal_transition() -> None:
    from agent_studio.executions import _transition_execution

    state = {"state": "COMPLETED"}
    with pytest.raises(ExecutionError, match="invalid execution transition"):
        _transition_execution(state, "RUNNING")


def test_execution_store_list_snapshot_and_event_cursor(tmp_path: Path) -> None:
    service, _quota, _prepared, _ids = _harness(tmp_path)
    state, sequence = service.store.read_snapshot("run.sim01")
    assert state["execution_id"] == "run.sim01"
    assert sequence == service.events("run.sim01")[-1]["sequence"]
    assert [item["execution_id"] for item in service.list()] == ["run.sim01"]

    service.store.record("run.sim01", "test.snapshot_update", {"safe": True})
    changed_state, changed_sequence = service.store.wait_for_change(
        "run.sim01", sequence, timeout=1
    )
    assert changed_state["execution_id"] == "run.sim01"
    assert changed_sequence == sequence + 1
    events = service.events_after("run.sim01", sequence)
    assert [item["event"] for item in events] == ["test.snapshot_update"]
    event_state, event_sequence, event_page = service.store.read_events_snapshot(
        "run.sim01", sequence
    )
    assert event_state["execution_id"] == "run.sim01"
    assert event_sequence == sequence + 1
    assert [item["sequence"] for item in event_page] == [event_sequence]


def test_execution_lease_does_not_block_stream_event_waiters(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    service, _quota, _prepared, _ids = _harness(tmp_path)
    _state, sequence = service.store.read_snapshot("run.sim01")
    with ThreadPoolExecutor(max_workers=1) as pool, service.store.active_lease():
        waiter = pool.submit(service.store.wait_for_change, "run.sim01", sequence, 1)
        service.store.record("run.sim01", "test.stream_update", {"state": "READY"})
        _updated_state, updated_sequence = waiter.result(timeout=1)
    assert updated_sequence == sequence + 1


@pytest.mark.asyncio
async def test_duplicate_supervisor_run_is_rejected_by_process_lease(tmp_path: Path) -> None:
    service, _quota, _prepared, ids = _harness(tmp_path)
    script = _approved_script(ids)
    first = asyncio.create_task(service.simulate("run.sim01", script))
    await asyncio.sleep(0)
    with pytest.raises(ExecutionError, match="another Agent Studio execution supervisor"):
        await service.simulate("run.sim01", script)
    await first
