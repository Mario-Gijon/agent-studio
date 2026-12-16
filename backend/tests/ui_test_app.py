"""Disposable UI test server backed by the real supervisor and a fake App Server."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import yaml
from fastapi import HTTPException, Request

import agent_studio.api as api_module
import agent_studio.local_security as local_security
from agent_studio.api import create_app
from agent_studio.codex.app_server import CodexAppServer, CodexUnavailableError
from agent_studio.codex.executor import CodexRoleExecutor, RoleExecutionError
from agent_studio.executions import AutonomyDisabledError, ExecutionError
from agent_studio.plans.importer import validate_files
from agent_studio.projects.registry import SettingsService

ROOT = Path(tempfile.mkdtemp(prefix="agent-studio-ui-test-"))
DATA_HOME = ROOT / "xdg-data"
CONFIG_HOME = ROOT / "xdg-config"
_ui_port = os.environ.get("AGENT_STUDIO_E2E_UI_PORT", "5174")
if not _ui_port.isdecimal() or not 1024 <= int(_ui_port) <= 65535:
    raise RuntimeError("E2E UI port must be an unprivileged TCP port")
_test_ui_origin = f"http://127.0.0.1:{_ui_port}"
local_security.ALLOWED_UI_ORIGINS = local_security.ALLOWED_UI_ORIGINS | {_test_ui_origin}
api_module.ALLOWED_UI_ORIGINS = local_security.ALLOWED_UI_ORIGINS
os.environ["XDG_DATA_HOME"] = str(DATA_HOME)
os.environ["XDG_CONFIG_HOME"] = str(CONFIG_HOME)
os.environ["AGENT_STUDIO_TEST_STATE_FILE"] = str(ROOT / "simulator-threads.json")
os.environ["AGENT_STUDIO_TEST_RPC_LOG"] = str(ROOT / "simulator-rpc.log")
os.environ["AGENT_STUDIO_TEST_DELAY_SECONDS"] = "0.65"

CHECKOUT = ROOT / "sample-repository"
REMOTE = ROOT / "sample-remote.git"
PLAN_ARCHIVE = ROOT / "sample-plan.zip"
BLOCKED_PLAN_ARCHIVE = ROOT / "blocked-plan.zip"
SIMULATOR = Path(__file__).parent / "fixtures" / "codex_app_server_0175_simulator.py"


def _git(path: Path, *args: str) -> str:
    environment = os.environ.copy()
    environment["GIT_CONFIG_GLOBAL"] = os.devnull
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    completed = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(path), *args],
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError("could not create disposable Git fixture")
    return completed.stdout.decode(errors="replace").strip()


def _make_fixture() -> tuple[str, str]:
    CHECKOUT.mkdir(parents=True)
    REMOTE.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--bare", str(REMOTE)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(CHECKOUT)], check=True, capture_output=True)
    _git(CHECKOUT, "config", "user.name", "Agent Studio UI Fixture")
    _git(CHECKOUT, "config", "user.email", "ui-fixture@example.invalid")
    (CHECKOUT / "README.md").write_text("Disposable UI flow fixture.\n", encoding="utf-8")
    _git(CHECKOUT, "add", "README.md")
    _git(CHECKOUT, "commit", "-m", "Create disposable UI fixture")
    _git(CHECKOUT, "remote", "add", "origin", str(REMOTE))
    _git(CHECKOUT, "push", "-u", "origin", "main")

    SettingsService().update(worktree_root=str(ROOT / "worktrees"))
    files: dict[str, bytes] = {
        "PLAN.md": (
            b"# UI flow fixture\n\n"
            b"Three dependent milestones for the isolated UI test environment.\n"
        ),
    }
    milestones: list[dict[str, Any]] = []
    previous: str | None = None
    for index in range(1, 4):
        milestone_id = f"SIM.0{index}"
        files[f"milestones/{milestone_id}.md"] = (
            f"# {milestone_id}\n\n## Acceptance\n\n"
            f"- {milestone_id} behavior exists.\n- {milestone_id} is verified.\n"
        ).encode()
        milestones.append(
            {
                "id": milestone_id,
                "title": f"Simulated milestone {index}",
                "specification": f"milestones/{milestone_id}.md",
                "depends_on": [previous] if previous else [],
                "validation": {
                    "commands": [
                        {
                            "id": f"check-{index}",
                            "cwd": ".",
                            "command": "git diff --check",
                            "required": True,
                            "timeout_seconds": 30,
                        }
                    ]
                },
            }
        )
        previous = milestone_id
    manifest = {
        "schema_version": "1.0",
        "project": {"name": "Disposable UI test project"},
        "implementation": {
            "id": "ui-simulated-flow",
            "title": "UI simulated flow",
            "description": "Temporary three milestone integration test.",
        },
        "git": {
            "base_branch": "main",
            "target_branch": "feat/ui-simulated-flow",
            "commit_per_milestone": True,
            "auto_push": True,
            "auto_merge": False,
        },
        "defaults": {
            "model": "gpt-6-luna",
            "reasoning": {
                role: {"initial": "low", "max": "medium"}
                for role in ("orchestrator", "implementer", "validator")
            },
            "max_correction_cycles": 1,
        },
        "milestones": milestones,
    }
    files["plan.yaml"] = yaml.safe_dump(manifest, sort_keys=False).encode()
    validated = validate_files(files)
    with zipfile.ZipFile(PLAN_ARCHIVE, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative, content in files.items():
            archive.writestr(relative, content)
    blocked_files = dict(files)
    blocked_manifest = yaml.safe_load(blocked_files["plan.yaml"])
    blocked_manifest["implementation"]["id"] = "ui-blocked-flow"
    blocked_manifest["implementation"]["title"] = "UI blocked flow"
    blocked_manifest["milestones"][0]["validation"]["commands"][0]["command"] = "false"
    blocked_files["plan.yaml"] = yaml.safe_dump(blocked_manifest, sort_keys=False).encode()
    validate_files(blocked_files)
    with zipfile.ZipFile(BLOCKED_PLAN_ARCHIVE, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative, content in blocked_files.items():
            archive.writestr(relative, content)
    return validated.plan_hash


PLAN_HASH = _make_fixture()
atexit.register(shutil.rmtree, ROOT, ignore_errors=True)


class ProtocolSimulationAppServer(CodexAppServer):
    def __init__(self) -> None:
        command = (
            sys.executable,
            "-u",
            str(SIMULATOR),
            "--disable",
            "multi_agent",
            "--disable",
            "multi_agent_v2",
        )
        super().__init__(
            command=command, request_timeout=8, startup_timeout=8, turn_start_timeout=8
        )

    @property
    def protocol_simulation(self) -> bool:
        return True


def _with_temp_cleanup(original: Any) -> Any:
    @asynccontextmanager
    async def lifespan(application: Any):
        try:
            async with original(application):
                yield
        finally:
            shutil.rmtree(ROOT, ignore_errors=True)

    return lifespan


app = create_app(
    server_factory=ProtocolSimulationAppServer,
    quota_data_dir=ROOT / "quota",
    execution_data_dir=ROOT / "executions",
)
app.router.lifespan_context = _with_temp_cleanup(app.router.lifespan_context)


def _authorize_test_mutation(request: Request) -> None:
    from agent_studio.api import _require_mutation

    _require_mutation(request)


@app.get("/api/v1/test/environment")
def test_environment() -> dict[str, Any]:
    return {
        "isolated": True,
        "kind": "simulated_app_server",
        "quota_data": "synthetic",
        "fixture_repo_path": str(CHECKOUT),
        "fixture_remote_path": str(REMOTE),
        "fixture_plan_archive": str(PLAN_ARCHIVE),
        "fixture_blocked_plan_archive": str(BLOCKED_PLAN_ARCHIVE),
    }


@app.post("/api/v1/test/executions/{execution_id}/simulate")
async def simulate_protocol(execution_id: str, request: Request) -> dict[str, Any]:
    _authorize_test_mutation(request)
    service = request.app.state.executions
    server = request.app.state.codex_server
    if not server.protocol_simulation or not isinstance(server, ProtocolSimulationAppServer):
        raise HTTPException(
            status_code=423, detail="Only the isolated JSON-RPC simulator can start here"
        )
    try:
        executor = CodexRoleExecutor(
            server, event_timeout=8, evidence_mode="codex_protocol_simulation"
        )
        return await service._exercise_codex_protocol(execution_id, executor)
    except AutonomyDisabledError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ExecutionError, RoleExecutionError, CodexUnavailableError) as exc:
        interrupted = service.get(execution_id)
        if interrupted.get("stop_reason") == "manual_pause":
            return interrupted
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/v1/test/fixture")
def fixture_info() -> dict[str, str]:
    return {"plan_hash": PLAN_HASH}


@app.get("/api/v1/test/executions/{execution_id}/snapshot")
def test_execution_snapshot(execution_id: str, request: Request) -> dict[str, Any]:
    service = request.app.state.executions
    state, sequence = service.store.read_snapshot(execution_id)
    return {
        "state": state["state"],
        "sequence": sequence,
        "role_turn_count": len(state["role_turns"]),
        "completed_milestones": state["completed_milestones"],
    }


@app.post("/api/v1/test/executions/{execution_id}/append-events/{count}")
def append_replay_fixture_events(execution_id: str, count: int, request: Request) -> dict[str, int]:
    """Append bounded durable events to exercise browser replay after disconnection."""
    _authorize_test_mutation(request)
    server = request.app.state.codex_server
    if not server.protocol_simulation or not 1 <= count <= 16:
        raise HTTPException(
            status_code=423, detail="Only the isolated simulator can append replay fixtures"
        )
    store = request.app.state.executions.store
    for ordinal in range(1, count + 1):
        store.record(
            execution_id,
            "test.replay_event",
            {"fixture": "simulated", "ordinal": ordinal},
        )
    _state, sequence = store.read_snapshot(execution_id)
    return {"sequence": sequence, "event_count": count}
