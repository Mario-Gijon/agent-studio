"""Small role-execution boundary used by the persisted execution supervisor."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from agent_studio.agents.configuration import CODEX_MODEL, AgentProfile
from agent_studio.codex.app_server import CodexAppServer, ManagedSession
from agent_studio.codex.events import EventStreamInvalidatedError
from agent_studio.codex.rpc import JsonRpcNotification


class RoleExecutionError(RuntimeError):
    """A managed role turn did not yield a recoverable terminal result."""

    def __init__(
        self,
        message: str,
        *,
        context_exhausted: bool = False,
        recovery_failed: bool = False,
    ) -> None:
        super().__init__(message)
        self.context_exhausted = context_exhausted
        self.recovery_failed = recovery_failed


@dataclass(frozen=True)
class RoleSession:
    mode: str
    session_ref: str
    session_id: str | None
    thread_id: str | None
    task_id: str
    profile_id: str
    runtime_session: ManagedSession | None = None


@dataclass(frozen=True)
class RoleTurn:
    mode: str
    turn_id: str | None
    status: str
    output: dict[str, Any]
    requested_model: str
    requested_effort: str
    effective_effort_confirmed: bool
    started_at: str
    completed_at: str
    duration_ms: int
    events: tuple[dict[str, Any], ...]
    usage: tuple[dict[str, Any], ...]
    compacted: bool = False


class RoleExecutor(Protocol):
    """Execute one role turn while leaving policy and state transitions to Python."""

    mode: str

    async def create_session(
        self, profile: AgentProfile, workspace: str, task_id: str
    ) -> RoleSession: ...

    async def run_turn(
        self,
        session: RoleSession,
        prompt: str,
        *,
        effort: str,
        output_schema: dict[str, Any],
        escalation_reason: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> RoleTurn: ...


class CodexRoleExecutor:
    """Agent Studio-owned role sessions backed by the installed App Server adapter."""

    mode = "codex"

    def __init__(
        self,
        server: CodexAppServer,
        *,
        event_timeout: float = 300.0,
        evidence_mode: str = "codex",
    ) -> None:
        if event_timeout <= 0:
            raise ValueError("role event timeout must be positive")
        if evidence_mode not in {"codex", "codex_protocol_simulation"}:
            raise ValueError("Codex role executor evidence mode is invalid")
        if evidence_mode == "codex_protocol_simulation" and not server.protocol_simulation:
            raise ValueError("simulated protocol evidence requires a simulated App Server adapter")
        self.server = server
        self.event_timeout = event_timeout
        self.mode = evidence_mode

    async def create_session(
        self, profile: AgentProfile, workspace: str, task_id: str
    ) -> RoleSession:
        managed = await self.server.create_agent_session(workspace, profile, task_id=task_id)
        return RoleSession(
            mode=self.mode,
            session_ref=managed.thread_id,
            session_id=managed.session_id,
            thread_id=managed.thread_id,
            task_id=task_id,
            profile_id=profile.profile_id,
            runtime_session=managed,
        )

    async def run_turn(
        self,
        session: RoleSession,
        prompt: str,
        *,
        effort: str,
        output_schema: dict[str, Any],
        escalation_reason: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> RoleTurn:
        del context
        managed = session.runtime_session
        if managed is None or session.thread_id is None:
            raise RoleExecutionError("Codex role session is not owned by this adapter")
        started = datetime.now(UTC)
        monotonic_started = time.monotonic()
        subscription = self.server.subscribe_events(session.thread_id)
        event_rows: list[dict[str, Any]] = []
        usage_rows: list[dict[str, Any]] = []
        terminal: dict[str, Any] | None = None
        turn_id: str | None = None
        compacted = False
        try:
            while True:
                terminal = None
                turn = await self.server.start_turn(
                    session.thread_id,
                    prompt,
                    effort=effort,
                    output_schema=output_schema,
                    escalation_reason=escalation_reason,
                )
                turn_id = turn.get("turn_id")
                if not isinstance(turn_id, str) or not turn_id:
                    raise RoleExecutionError("Codex did not return a turn identity")
                while terminal is None:
                    try:
                        event = await subscription.next_event(timeout=self.event_timeout)
                    except EventStreamInvalidatedError:
                        await self.server.reconcile_session(session.thread_id)
                        terminal = await self.server.read_turn(session.thread_id, turn_id)
                        if terminal is None:
                            raise RoleExecutionError(
                                "role event continuity was lost before a terminal result"
                            )
                        event_rows.append({"method": "execution.reconciled_terminal_turn"})
                        break
                    except TimeoutError:
                        await self.server.reconcile_session(session.thread_id)
                        terminal = await self.server.read_turn(session.thread_id, turn_id)
                        if terminal is None:
                            raise RoleExecutionError(
                                "role turn status remains unresolved after reconciliation"
                            )
                        event_rows.append({"method": "execution.reconciled_terminal_turn"})
                        break
                    row = _event_summary(event)
                    event_rows.append(row)
                    if event.method == "thread/tokenUsage/updated":
                        usage = _token_usage(event)
                        if usage is not None:
                            usage_rows.append(usage)
                    params = event.params if isinstance(event.params, dict) else {}
                    item = params.get("turn") if isinstance(params.get("turn"), dict) else None
                    if (
                        event.method == "turn/completed"
                        and isinstance(item, dict)
                        and item.get("id") == turn_id
                    ):
                        terminal = item
                    elif event.method == "thread/compacted":
                        compacted = True
                if not isinstance(terminal, dict) or terminal.get("id") != turn_id:
                    raise RoleExecutionError("Codex terminal turn identity is invalid")
                terminal_status = terminal.get("status")
                if isinstance(terminal_status, str):
                    self.server.record_execution_turn_terminal(
                        session.thread_id, turn_id, terminal_status
                    )
                if terminal.get("status") != "completed":
                    if _context_window_exceeded(terminal):
                        if compacted:
                            raise RoleExecutionError(
                                "Codex role turn exhausted context after native compaction",
                                context_exhausted=True,
                                recovery_failed=True,
                            )
                        try:
                            await self.server.compact_session(
                                session.thread_id,
                                source_turn_id=turn_id,
                                effort=effort,
                                timeout=self.event_timeout,
                            )
                            self.server.record_execution_context_compacted(
                                session.thread_id, turn_id
                            )
                        except Exception as exc:
                            raise RoleExecutionError(
                                "native context recovery could not be confirmed",
                                context_exhausted=True,
                                recovery_failed=True,
                            ) from exc
                        event_rows.append({"method": "execution.native_context_compaction"})
                        compacted = True
                        continue
                    raise RoleExecutionError("Codex role turn ended without a completed result")
                output = _structured_terminal_output(terminal)
                break
            completed = datetime.now(UTC)
            return RoleTurn(
                mode=self.mode,
                turn_id=turn_id,
                status="completed",
                output=output,
                requested_model=CODEX_MODEL,
                requested_effort=effort,
                effective_effort_confirmed=False,
                started_at=started.isoformat(),
                completed_at=completed.isoformat(),
                duration_ms=max(0, int((time.monotonic() - monotonic_started) * 1000)),
                events=tuple(event_rows),
                usage=tuple(usage_rows),
                compacted=compacted
                or any(row.get("method") == "thread/compacted" for row in event_rows),
            )
        finally:
            self.server.unsubscribe_events(subscription)


def _structured_terminal_output(turn: dict[str, Any]) -> dict[str, Any]:
    if turn.get("itemsView", "full") != "full":
        raise RoleExecutionError("Codex terminal result did not include complete items")
    items = turn.get("items")
    if not isinstance(items, list):
        raise RoleExecutionError("Codex terminal result has no item list")
    messages = [
        item for item in items if isinstance(item, dict) and item.get("type") == "agentMessage"
    ]
    finals = [item for item in messages if item.get("phase") == "final_answer"]
    if not finals:
        raise RoleExecutionError("Codex terminal turn contains no final assistant message")
    text = finals[-1].get("text")
    if not isinstance(text, str) or not text:
        raise RoleExecutionError("Codex terminal assistant message is empty")
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise RoleExecutionError("Codex terminal assistant message is not structured JSON") from exc
    if not isinstance(value, dict):
        raise RoleExecutionError("Codex terminal structured result must be an object")
    return value


def _context_window_exceeded(turn: dict[str, Any]) -> bool:
    error = turn.get("error")
    info = error.get("codexErrorInfo") if isinstance(error, dict) else None
    return info == "contextWindowExceeded" or (
        isinstance(info, dict) and "contextWindowExceeded" in info
    )


def _event_summary(event: JsonRpcNotification) -> dict[str, Any]:
    params = event.params if isinstance(event.params, dict) else {}
    row: dict[str, Any] = {"method": event.method}
    for key in ("threadId", "turnId", "itemId"):
        value = params.get(key)
        if isinstance(value, str):
            row[key] = value
    turn = params.get("turn")
    if isinstance(turn, dict):
        for key in ("id", "status"):
            value = turn.get(key)
            if isinstance(value, str):
                row[f"turn_{key}"] = value
    item = params.get("item")
    if isinstance(item, dict):
        for key in ("id", "type", "status"):
            value = item.get(key)
            if isinstance(value, str):
                row[f"item_{key}"] = value
    return row


def _token_usage(event: JsonRpcNotification) -> dict[str, Any] | None:
    params = event.params if isinstance(event.params, dict) else {}
    usage = params.get("tokenUsage")
    if not isinstance(usage, dict):
        return None
    # Persist only numeric counters explicitly supplied by Codex. Do not derive
    # an occupancy percentage or infer a context window size.
    result: dict[str, Any] = {"thread_id": params.get("threadId"), "turn_id": params.get("turnId")}
    for key, value in usage.items():
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            result[key] = value
        elif isinstance(value, dict):
            counters = {
                item_key: item_value
                for item_key, item_value in value.items()
                if isinstance(item_value, int)
                and not isinstance(item_value, bool)
                and item_value >= 0
            }
            if counters:
                result[key] = counters
    return result
