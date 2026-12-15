from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from agent_studio.codex.app_server import (
    CODEX_MODEL,
    STANDARD_SERVICE_TIER,
    CodexAppServer,
    SessionOwnershipError,
    SessionPolicyError,
    TurnStartAmbiguousError,
)
from agent_studio.codex.events import EventStreamInvalidatedError
from agent_studio.codex.rpc import JsonRpcNotification, JsonRpcTimeoutError


class RecordingAppServer(CodexAppServer):
    def __init__(
        self,
        *,
        session_queue_size: int = 256,
        max_concurrent_turns: int = 2,
        turn_slot_timeout: float = 10.0,
    ) -> None:
        super().__init__(
            command=("codex", "app-server"),
            session_queue_size=session_queue_size,
            max_concurrent_turns=max_concurrent_turns,
            turn_slot_timeout=turn_slot_timeout,
        )
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.counter = 0
        self.threads: dict[str, dict[str, Any]] = {}
        self.invalid_policy = False
        self.ambiguous_start = False
        self.block_start_response = False
        self.start_request_received = asyncio.Event()
        self.release_start_response = asyncio.Event()
        self.interrupt_emits_terminal = True
        self.preflight: dict[str, Any] = {
            "account": {"account": {"type": "chatgpt"}},
            "limits": {
                "ordinaryUsageAllowed": True,
                "rateLimits": {
                    "primary": {"windowDurationMins": 300, "usedPercent": 10},
                    "secondary": {"windowDurationMins": 10080, "usedPercent": 20},
                },
            },
            "model": {
                "model": CODEX_MODEL,
                "hidden": False,
                "supportedReasoningEfforts": [
                    {"reasoningEffort": "low"},
                    {"reasoningEffort": "medium"},
                    {"reasoningEffort": "high"},
                    {"reasoningEffort": "xhigh"},
                ],
            },
        }

    @property
    def connected(self) -> bool:
        return True

    async def _request(
        self, method: str, params: Any = None, *, timeout: float | None = None
    ) -> Any:
        params = params or {}
        self.calls.append((method, params))
        if method == "account/read":
            return self.preflight["account"]
        if method == "account/rateLimits/read":
            return self.preflight["limits"]
        if method == "model/list":
            return {"data": [self.preflight["model"]], "nextCursor": None}
        if method == "thread/start":
            self.counter += 1
            thread_id = f"thread-{self.counter}"
            cwd = params["cwd"]
            record = {
                "id": thread_id,
                "model": CODEX_MODEL,
                "cwd": cwd,
                "status": {"type": "idle", "activeFlags": []},
                "turns": [],
            }
            self.threads[thread_id] = record
            if self.invalid_policy:
                approval = "on-request"
            else:
                approval = params["approvalPolicy"]
            return {
                "thread": record,
                "model": CODEX_MODEL,
                "modelProvider": "openai",
                "cwd": cwd,
                "runtimeWorkspaceRoots": params["runtimeWorkspaceRoots"],
                "serviceTier": STANDARD_SERVICE_TIER,
                "approvalPolicy": approval,
                "sandbox": {
                    "type": "workspaceWrite",
                    "writableRoots": [cwd],
                    "networkAccess": False,
                },
            }
        if method == "thread/read":
            record = self.threads[params["threadId"]]
            if "includeTurns" not in params:
                record["status"] = {
                    "type": "active"
                    if any(item.get("status") == "inProgress" for item in record["turns"])
                    else "idle",
                    "activeFlags": [],
                }
                return {"thread": {**record, "turns": []}}
            return {"thread": record}
        if method == "thread/resume":
            thread = self.threads[params["threadId"]]
            return {
                "thread": thread,
                "model": CODEX_MODEL,
                "cwd": thread["cwd"],
                "runtimeWorkspaceRoots": [thread["cwd"]],
                "serviceTier": STANDARD_SERVICE_TIER,
                "approvalPolicy": params["approvalPolicy"],
                "sandbox": {
                    "type": "workspaceWrite",
                    "writableRoots": [thread["cwd"]],
                    "networkAccess": False,
                },
            }
        if method == "turn/start":
            thread = self.threads[params["threadId"]]
            turn_id = f"turn-{len(thread['turns']) + 1}"
            turn = {"id": turn_id, "status": "inProgress"}
            thread["turns"].append(turn)
            thread["status"] = {"type": "active", "activeFlags": []}
            if self.block_start_response:
                self.start_request_received.set()
                await self.release_start_response.wait()
            if self.ambiguous_start:
                self.ambiguous_start = False
                await self._route_session_event(
                    self._sessions[params["threadId"]],
                    JsonRpcNotification(
                        "turn/started", {"threadId": params["threadId"], "turn": dict(turn)}
                    ),
                )
                raise JsonRpcTimeoutError("timed out")
            return {"turn": turn}
        if method == "turn/interrupt":
            if self.interrupt_emits_terminal:
                thread = self.threads[params["threadId"]]
                turn = next(item for item in thread["turns"] if item["id"] == params["turnId"])
                turn["status"] = "interrupted"
                thread["status"] = {"type": "idle", "activeFlags": []}
                await self._route_session_event(
                    self._sessions[params["threadId"]],
                    JsonRpcNotification(
                        "turn/completed",
                        {"threadId": params["threadId"], "turn": dict(turn)},
                    ),
                )
            return {}
        return {}


def _session_config(server: RecordingAppServer, index: int = 0) -> dict[str, Any]:
    return server.calls[index][1]


async def _complete_turn(server: RecordingAppServer, session: Any, turn_id: str) -> None:
    thread = server.threads[session.thread_id]
    turn = next(item for item in thread["turns"] if item["id"] == turn_id)
    turn["status"] = "completed"
    thread["status"] = {"type": "idle", "activeFlags": []}
    await server._route_session_event(
        session,
        JsonRpcNotification(
            "turn/completed",
            {"threadId": session.thread_id, "turn": dict(turn)},
        ),
    )


@pytest.mark.asyncio
async def test_two_sessions_have_distinct_identity_and_explicit_policy(tmp_path: Path) -> None:
    workspace_a = tmp_path / "a"
    workspace_b = tmp_path / "b"
    workspace_a.mkdir()
    workspace_b.mkdir()
    server = RecordingAppServer()

    a, b = (
        await server.create_session(workspace_a, role="implementer"),
        await server.create_session(workspace_b, role="validator"),
    )

    assert a.session_id != b.session_id
    assert a.thread_id != b.thread_id
    assert a.workspace == workspace_a.resolve()
    assert b.workspace == workspace_b.resolve()
    assert a.policy_confirmed and b.policy_confirmed
    assert a.delegation_disable_requested
    assert a.model_fallback_disable_requested
    assert _session_config(server)["model"] == "gpt-6-luna"
    assert _session_config(server)["allowProviderModelFallback"] is False
    assert _session_config(server)["serviceTier"] == "default"
    assert _session_config(server)["config"]["features"]["multi_agent_v2"]["enabled"] is False
    assert _session_config(server, 1)["cwd"] == str(workspace_b.resolve())


@pytest.mark.asyncio
async def test_turn_policy_and_ownership_are_enforced(tmp_path: Path) -> None:
    server = RecordingAppServer()
    session = await server.create_session(tmp_path)
    result = await server.start_turn(session.thread_id, "write a marker", effort="low")

    assert result["requested_model"] == CODEX_MODEL
    assert result["requested_effort"] == "low"
    assert result["effective_effort_confirmed"] is False
    turn_call = next(params for method, params in server.calls if method == "turn/start")
    assert turn_call["serviceTierForTurn"] == STANDARD_SERVICE_TIER
    assert turn_call["approvalPolicy"] == "never"
    assert turn_call["clientUserMessageId"]

    with pytest.raises(SessionOwnershipError):
        await server.start_turn("foreign-thread", "do work", effort="low")
    with pytest.raises(SessionOwnershipError):
        await server.interrupt_turn(session.thread_id, "foreign-turn")
    with pytest.raises(SessionPolicyError):
        await server.start_turn(
            session.thread_id, "do work", effort="low", approval_policy="on-request"
        )
    assert [method for method, _ in server.calls].count("turn/start") == 1


@pytest.mark.asyncio
async def test_policy_mismatch_fails_closed_before_registering_session(tmp_path: Path) -> None:
    server = RecordingAppServer()
    server.invalid_policy = True
    with pytest.raises(SessionPolicyError, match="approval policy"):
        await server.create_session(tmp_path)
    assert server._sessions == {}


@pytest.mark.asyncio
async def test_preflight_rejects_non_chatgpt_auth_and_unavailable_effort(tmp_path: Path) -> None:
    server = RecordingAppServer()
    session = await server.create_session(tmp_path)
    server.preflight["account"] = {"account": {"type": "apiKey"}}
    with pytest.raises(SessionPolicyError, match="ChatGPT account"):
        await server.start_turn(session.thread_id, "task", effort="low")
    server.preflight["account"] = {"account": {"type": "chatgpt"}}
    server.preflight["model"]["supportedReasoningEfforts"] = [{"reasoningEffort": "low"}]
    with pytest.raises(SessionPolicyError, match="effort is not available"):
        await server.start_turn(session.thread_id, "task", effort="medium")
    assert not any(method == "turn/start" for method, _ in server.calls)


@pytest.mark.asyncio
async def test_preflight_rejects_when_ordinary_usage_is_not_authorized(tmp_path: Path) -> None:
    server = RecordingAppServer()
    session = await server.create_session(tmp_path)
    server.preflight["limits"]["ordinaryUsageAllowed"] = False
    with pytest.raises(SessionPolicyError, match="ordinary usage"):
        await server.start_turn(session.thread_id, "task", effort="low")
    assert not any(method == "turn/start" for method, _ in server.calls)


@pytest.mark.asyncio
async def test_preflight_rejects_a_full_quota_window(tmp_path: Path) -> None:
    server = RecordingAppServer()
    session = await server.create_session(tmp_path)
    server.preflight["limits"]["rateLimits"]["primary"]["usedPercent"] = 100
    with pytest.raises(SessionPolicyError, match="remaining ordinary capacity"):
        await server.start_turn(session.thread_id, "task", effort="low")
    assert not any(method == "turn/start" for method, _ in server.calls)


@pytest.mark.asyncio
async def test_foreign_resume_is_rejected_without_rpc(tmp_path: Path) -> None:
    server = RecordingAppServer()
    with pytest.raises(SessionOwnershipError):
        await server.resume_thread("foreign-thread", tmp_path)
    assert server.calls == []


@pytest.mark.asyncio
async def test_interrupt_requires_terminal_event_and_thread_read(tmp_path: Path) -> None:
    server = RecordingAppServer()
    session = await server.create_session(tmp_path)
    turn = await server.start_turn(session.thread_id, "task", effort="low")

    result = await server.interrupt_turn(session.thread_id, turn["turn_id"], timeout=0.1)

    assert result["interrupt_request_accepted"] is True
    assert result["terminal_event_seen"] is True
    assert result["terminal_status"] == "interrupted"
    assert result["thread_status"] == "idle"
    assert result["target_turn_not_active"] is True
    assert result["confirmed"] is True
    assert session.active_turn_id is None


@pytest.mark.asyncio
async def test_interrupt_without_terminal_event_is_not_confirmed(tmp_path: Path) -> None:
    server = RecordingAppServer()
    session = await server.create_session(tmp_path)
    turn = await server.start_turn(session.thread_id, "task", effort="low")
    server.interrupt_emits_terminal = False
    server.threads[session.thread_id]["turns"][0]["status"] = "interrupted"

    result = await server.interrupt_turn(session.thread_id, turn["turn_id"], timeout=0.01)

    assert result["thread_status"] == "idle"
    assert result["target_turn_not_active"] is True
    assert result["terminal_event_seen"] is False
    assert result["confirmed"] is False


@pytest.mark.asyncio
async def test_ambiguous_start_is_not_retried_and_preserves_turn_reference(tmp_path: Path) -> None:
    server = RecordingAppServer()
    session = await server.create_session(tmp_path)
    server.ambiguous_start = True

    with pytest.raises(TurnStartAmbiguousError):
        await server.start_turn(session.thread_id, "one turn", effort="low")

    assert len(server.threads[session.thread_id]["turns"]) == 1
    assert session.active_turn_id == "turn-1"
    assert session.start_uncertain is False
    assert [method for method, _ in server.calls].count("turn/start") == 1
    with pytest.raises(SessionPolicyError, match="active turn"):
        await server.start_turn(session.thread_id, "do not duplicate", effort="low")


@pytest.mark.asyncio
async def test_history_and_late_terminal_events_cannot_release_another_active_turn(
    tmp_path: Path,
) -> None:
    workspace_a = tmp_path / "a"
    workspace_b = tmp_path / "b"
    workspace_a.mkdir()
    workspace_b.mkdir()
    server = RecordingAppServer(max_concurrent_turns=1, turn_slot_timeout=0.01)
    a = await server.create_session(workspace_a, ephemeral=False)
    b = await server.create_session(workspace_b)

    first = await server.start_turn(a.thread_id, "first", effort="low")
    await _complete_turn(server, a, first["turn_id"])
    second = await server.start_turn(a.thread_id, "second", effort="low")
    second_token = a.turns[second["turn_id"]].slot_token
    assert second_token is not None and a.turn_slot_token == second_token

    status = await server.session_status(a.thread_id)
    assert status["active_turn_id"] == second["turn_id"]
    assert a.turn_slot_token == second_token
    old_interrupt = await server.interrupt_turn(a.thread_id, first["turn_id"])
    assert old_interrupt["confirmed"] is False
    assert a.turn_slot_token == second_token
    with pytest.raises(SessionPolicyError, match="concurrency limit"):
        await server.start_turn(b.thread_id, "blocked by active second", effort="low")

    await server.reconcile_session(a.thread_id)
    assert a.turn_slot_token == second_token
    with pytest.raises(SessionPolicyError, match="concurrency limit"):
        await server.start_turn(b.thread_id, "still blocked", effort="low")

    # A stale duplicate terminal event for turn one must not release turn two's slot.
    first_event = JsonRpcNotification(
        "turn/completed",
        {
            "threadId": a.thread_id,
            "turn": {"id": first["turn_id"], "status": "completed"},
        },
    )
    await server._route_session_event(a, first_event)
    await server._route_session_event(a, first_event)
    assert a.turn_slot_token == second_token
    with pytest.raises(SessionPolicyError, match="concurrency limit"):
        await server.start_turn(b.thread_id, "still blocked after stale events", effort="low")

    assert [
        params["threadId"]
        for method, params in server.calls
        if method == "turn/start"
    ] == [a.thread_id, a.thread_id]

    await _complete_turn(server, a, second["turn_id"])
    assert a.turn_slot_token is None

    turn_b = await server.start_turn(b.thread_id, "second", effort="low")
    assert turn_b["status"] == "inProgress"
    assert [
        params["threadId"]
        for method, params in server.calls
        if method == "turn/start"
    ] == [a.thread_id, a.thread_id, b.thread_id]


@pytest.mark.asyncio
async def test_cancelling_local_turn_start_reconciles_and_keeps_its_slot(
    tmp_path: Path,
) -> None:
    workspace_a = tmp_path / "a"
    workspace_b = tmp_path / "b"
    workspace_a.mkdir()
    workspace_b.mkdir()
    server = RecordingAppServer(max_concurrent_turns=1, turn_slot_timeout=0.01)
    a = await server.create_session(workspace_a, ephemeral=False)
    b = await server.create_session(workspace_b)
    server.block_start_response = True

    start = asyncio.create_task(server.start_turn(a.thread_id, "cancel locally", effort="low"))
    await server.start_request_received.wait()
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start

    assert a.start_uncertain is False
    assert a.active_turn_id == "turn-1"
    assert a.turn_slot_token == a.turns["turn-1"].slot_token
    with pytest.raises(SessionPolicyError, match="concurrency limit"):
        await server.start_turn(b.thread_id, "blocked while reconciled turn runs", effort="low")

    await _complete_turn(server, a, "turn-1")
    server.block_start_response = False
    await server.start_turn(b.thread_id, "allowed after terminal event", effort="low")


@pytest.mark.asyncio
async def test_early_events_are_replayed_only_to_matching_session(tmp_path: Path) -> None:
    server = RecordingAppServer()
    server._unmatched_events.append(
        JsonRpcNotification(
            "thread/started", {"threadId": "thread-1", "thread": {"id": "thread-1"}}
        )
    )
    a = await server.create_session(tmp_path)
    b = await server.create_session(tmp_path)
    stream_a = server.subscribe_events(a.thread_id)
    stream_b = server.subscribe_events(b.thread_id)

    assert (await stream_a.next_event(timeout=0.1)).params["threadId"] == a.thread_id
    with pytest.raises(TimeoutError):
        await stream_b.next_event(timeout=0.01)


@pytest.mark.asyncio
async def test_session_event_overflow_invalidates_and_reconciles(tmp_path: Path) -> None:
    server = RecordingAppServer(session_queue_size=1)
    session = await server.create_session(tmp_path)
    subscription = server.subscribe_events(session.thread_id)
    await server._route_session_event(
        session,
        JsonRpcNotification("turn/started", {"threadId": session.thread_id, "turn": {"id": "t1"}}),
    )
    await server._route_session_event(
        session,
        JsonRpcNotification("turn/started", {"threadId": session.thread_id, "turn": {"id": "t2"}}),
    )
    with pytest.raises(EventStreamInvalidatedError):
        await subscription.next_event(timeout=0.1)
    assert session.event_continuity_valid is False
    late_subscription = server.subscribe_events(session.thread_id)
    with pytest.raises(EventStreamInvalidatedError, match="needs reconciliation"):
        await late_subscription.next_event(timeout=0.1)

    await server.reconcile_session(session.thread_id)
    assert session.event_continuity_valid is True
    assert subscription._stream.continuity_valid
    assert late_subscription._stream.continuity_valid
