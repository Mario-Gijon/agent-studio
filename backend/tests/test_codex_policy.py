from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_studio.codex.app_server import CODEX_MODEL, CodexAppServer, NativeAgentPolicy


class RecordingAppServer(CodexAppServer):
    def __init__(self) -> None:
        self.native_agent_policy = NativeAgentPolicy()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._thread_roots: dict[str, str] = {}
        self.returned_sandbox = {"type": "workspaceWrite", "writableRoots": []}

    @property
    def connected(self) -> bool:
        return True

    async def request(self, method: str, params: Any = None) -> Any:
        self.calls.append((method, params))
        if method in {"thread/start", "thread/resume"}:
            return {
                "model": CODEX_MODEL,
                "approvalPolicy": "never",
                "sandbox": self.returned_sandbox,
                "thread": {"id": "thread-1"},
            }
        if method == "turn/start":
            return {"turn": {"id": "turn-1", "status": "inProgress"}}
        if method == "thread/read":
            return {
                "thread": {
                    "id": "thread-1",
                    "status": {"type": "active", "activeFlags": []},
                    "turns": [{"status": "inProgress"}],
                }
            }
        return {}


@pytest.mark.asyncio
async def test_threads_turns_and_status_use_explicit_policy(tmp_path: Path) -> None:
    app_server = RecordingAppServer()

    await app_server.start_thread(tmp_path)
    await app_server.resume_thread("thread-1", tmp_path)
    await app_server.start_turn("thread-1", "Do a bounded task", effort="medium")
    await app_server.interrupt_turn("thread-1", "turn-1")
    status = await app_server.read_thread_status("thread-1")

    start_method, start_params = app_server.calls[0]
    assert start_method == "thread/start"
    assert start_params["model"] == "gpt-6-luna"
    assert start_params["allowProviderModelFallback"] is False
    assert start_params["serviceTier"] == "default"
    assert start_params["approvalPolicy"] == "never"
    assert start_params["sandbox"] == "workspace-write"
    assert start_params["runtimeWorkspaceRoots"] == [str(tmp_path.resolve())]
    native_config = start_params["config"]
    assert native_config["agents"]["default_subagent_model"] == "gpt-6-luna"
    assert native_config["agents"]["default_subagent_reasoning_effort"] == "low"
    assert native_config["features"]["multi_agent_v2"]["max_concurrent_threads_per_session"] == 2
    assert (
        native_config["features"]["multi_agent_v2"]["expose_spawn_agent_model_overrides"]
        is False
    )

    resume_method, resume_params = app_server.calls[1]
    assert resume_method == "thread/resume"
    assert resume_params["model"] == "gpt-6-luna"
    assert "allowProviderModelFallback" not in resume_params
    assert resume_params["serviceTier"] == "default"
    assert resume_params["approvalPolicy"] == "never"

    turn_method, turn_params = app_server.calls[2]
    assert turn_method == "turn/start"
    assert turn_params["model"] == "gpt-6-luna"
    assert turn_params["effort"] == "medium"
    assert turn_params["serviceTierForTurn"] == "default"
    assert turn_params["approvalPolicy"] == "never"
    assert "sandboxPolicy" not in turn_params
    assert turn_params["input"] == [{"type": "text", "text": "Do a bounded task"}]

    assert app_server.calls[3] == (
        "turn/interrupt",
        {"threadId": "thread-1", "turnId": "turn-1"},
    )
    assert app_server.calls[4] == (
        "thread/read",
        {"threadId": "thread-1", "includeTurns": True},
    )
    assert status["thread_status"]["type"] == "active"
    assert status["turn_statuses"] == ["inProgress"]


@pytest.mark.asyncio
async def test_thread_start_fails_closed_when_sandbox_is_not_confirmed(tmp_path: Path) -> None:
    app_server = RecordingAppServer()
    app_server.returned_sandbox = {"type": "dangerFullAccess"}

    with pytest.raises(RuntimeError, match="did not confirm the requested workspace sandbox"):
        await app_server.start_thread(tmp_path)


@pytest.mark.asyncio
async def test_disallowed_effort_or_approval_fails_before_rpc(tmp_path: Path) -> None:
    app_server = RecordingAppServer()

    with pytest.raises(ValueError, match="unsupported reasoning effort"):
        await app_server.start_turn("thread-1", "Task", effort="max")
    with pytest.raises(ValueError, match="approval polic"):
        await app_server.start_turn(
            "thread-1",
            "Task",
            effort="low",
            approval_policy="ask-every-time",
        )
    assert app_server.calls == []
