"""Conservative Codex quota accounting and managed-execution stop control.

This module stores only sanitized account-wide percentages. It deliberately does
not estimate or attribute quota to an individual turn, role, or model response.
"""

from __future__ import annotations

import asyncio
import csv
import fcntl
import hashlib
import hmac
import io
import json
import math
import os
import re
import stat
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_studio.codex.events import EventStreamInvalidatedError
from agent_studio.local_security import agent_data_dir
from agent_studio.storage import AtomicJsonStore, StorageError

WINDOWS = {300: "five_hours", 10080: "weekly"}
POLL_INTERVAL_SECONDS = 60.0
FRESHNESS_LIMIT_SECONDS = 120.0
REQUEST_TIMEOUT_SECONDS = 5.0
MAX_RETRIES = 2
MAX_USAGE_CSV_BYTES = 5 * 1024 * 1024
USAGE_HEADER = (
    "timestamp",
    "execution_id",
    "bucket",
    "window",
    "used_percent",
    "reset_at",
    "event",
    "account_increment_observed",
    "state",
)
EXECUTION_STATES = {
    "READY",
    "RUNNING",
    "STOPPING",
    "PAUSED",
    "INTERRUPTION_UNCONFIRMED",
    "BLOCKED",
}
ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class QuotaDataError(ValueError):
    """The local Codex quota contract is incomplete or ambiguous."""


class BudgetPolicyError(RuntimeError):
    """A budget or execution state cannot authorize more managed work."""


def normalize_rate_limits(
    response: Mapping[str, Any],
    *,
    source: str,
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    """Normalize a full 0.175.0 rate-limit read without filling unknown values."""
    if source not in {"read", "event"}:
        raise ValueError("unsupported quota snapshot source")
    when = observed_at or datetime.now(UTC)
    if when.tzinfo is None:
        raise ValueError("quota sample timestamp must include a timezone")
    by_id = response.get("rateLimitsByLimitId")
    if by_id is not None:
        if not isinstance(by_id, Mapping):
            raise QuotaDataError("quota bucket map is invalid")
        snapshot = by_id.get("codex")
        if not isinstance(snapshot, Mapping):
            raise QuotaDataError("codex quota bucket is unavailable")
    else:
        # 0.175.0 retains a historical single-bucket response when no bucket map
        # is supplied. Never fall back to another entry in a multi-bucket map.
        snapshot = response.get("rateLimits")
        if not isinstance(snapshot, Mapping):
            raise QuotaDataError("codex quota bucket is unavailable")
    return _normalize_snapshot(
        snapshot,
        ordinary_usage_allowed=response.get("ordinaryUsageAllowed"),
        source=source,
        observed_at=when,
    )


def merge_rate_limit_event(
    current: Mapping[str, Any],
    params: Mapping[str, Any],
    *,
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    """Merge a sparse rolling event only when its bucket and window are explicit."""
    snapshot = params.get("rateLimits")
    if not isinstance(snapshot, Mapping) or snapshot.get("limitId") != "codex":
        raise QuotaDataError("quota event does not identify the codex bucket")
    windows = current.get("windows")
    if not isinstance(windows, Mapping):
        raise QuotaDataError("there is no full quota snapshot to reconcile")
    merged = dict(windows)
    seen: set[int] = set()
    for key in ("primary", "secondary"):
        raw = snapshot.get(key)
        if raw is None:
            continue
        if not isinstance(raw, Mapping):
            raise QuotaDataError("quota event contains an invalid window")
        normalized = _normalize_window(raw)
        duration = normalized["window_duration_minutes"]
        if duration in seen:
            raise QuotaDataError("quota event contains duplicate windows")
        seen.add(duration)
        merged[WINDOWS[duration]] = normalized
    when = observed_at or datetime.now(UTC)
    return {
        "bucket": "codex",
        "ordinary_usage_allowed": current.get("ordinary_usage_allowed"),
        "windows": merged,
        "observed_at": when.astimezone(UTC).isoformat(),
        "source": "event",
    }


def _normalize_snapshot(
    snapshot: Mapping[str, Any],
    *,
    ordinary_usage_allowed: Any,
    source: str,
    observed_at: datetime,
) -> dict[str, Any]:
    limit_id = snapshot.get("limitId")
    if limit_id is not None and limit_id != "codex":
        raise QuotaDataError("quota snapshot belongs to an incompatible bucket")
    if ordinary_usage_allowed is not None and not isinstance(ordinary_usage_allowed, bool):
        raise QuotaDataError("ordinary usage permission has an invalid type")
    windows: dict[str, dict[str, Any] | None] = {"five_hours": None, "weekly": None}
    seen: set[int] = set()
    for key in ("primary", "secondary"):
        raw = snapshot.get(key)
        if raw is None:
            continue
        if not isinstance(raw, Mapping):
            raise QuotaDataError("quota snapshot contains an invalid window")
        window = _normalize_window(raw)
        duration = window["window_duration_minutes"]
        if duration in seen:
            raise QuotaDataError("quota snapshot contains duplicate window durations")
        seen.add(duration)
        windows[WINDOWS[duration]] = window
    if any(value is None for value in windows.values()):
        raise QuotaDataError("five-hour and weekly quota windows are required")
    return {
        "bucket": "codex",
        "ordinary_usage_allowed": ordinary_usage_allowed,
        "windows": windows,
        "observed_at": observed_at.astimezone(UTC).isoformat(),
        "source": source,
    }


def _normalize_window(raw: Mapping[str, Any]) -> dict[str, Any]:
    duration = raw.get("windowDurationMins")
    used = raw.get("usedPercent")
    reset = raw.get("resetsAt")
    if isinstance(duration, bool) or not isinstance(duration, int) or duration not in WINDOWS:
        raise QuotaDataError("quota window duration is missing or unsupported")
    if isinstance(used, bool) or not isinstance(used, int) or not 0 <= used <= 100:
        raise QuotaDataError("quota percentage is missing or outside 0..100")
    if isinstance(reset, bool) or not isinstance(reset, int) or reset <= int(time.time()):
        raise QuotaDataError("quota reset time is missing or invalid")
    try:
        reset_iso = datetime.fromtimestamp(reset, UTC).isoformat()
    except (OverflowError, OSError, ValueError) as exc:
        raise QuotaDataError("quota reset time is invalid") from exc
    return {
        "used_percent": used,
        "remaining_percent": 100 - used,
        "window_duration_minutes": duration,
        "resets_at": reset_iso,
        "reset_epoch": reset,
    }


def calculate_window_budget(
    baseline_used: int,
    *,
    mode: str,
    limit_points: float | None,
    margin_points: float,
    minimum_remaining_points: float | None,
) -> dict[str, Any]:
    """Resolve one explicit user authorization into a conservative stop rule."""
    _validate_points(margin_points, "margin")
    if minimum_remaining_points is not None:
        _validate_points(minimum_remaining_points, "minimum remaining reserve")
    if isinstance(baseline_used, bool) or not isinstance(baseline_used, int):
        raise BudgetPolicyError("quota baseline is invalid")
    if not 0 <= baseline_used <= 100:
        raise BudgetPolicyError("quota baseline is outside 0..100")
    if mode == "all":
        if limit_points is not None:
            raise BudgetPolicyError("all-quota authorization cannot include a point limit")
        authorized_points = 100.0 - baseline_used
    elif mode == "additional":
        if limit_points is None:
            raise BudgetPolicyError("additional-quota authorization requires a point limit")
        _validate_points(limit_points, "additional point limit")
        if limit_points <= 0:
            raise BudgetPolicyError("additional point limit must be positive")
        authorized_points = float(limit_points)
    else:
        raise BudgetPolicyError("unsupported quota authorization mode")
    threshold_points = max(0.0, authorized_points - margin_points)
    remaining = 100 - baseline_used
    reserve = minimum_remaining_points or 0.0
    if threshold_points <= 0 or remaining <= margin_points + reserve:
        raise BudgetPolicyError("authorized budget has no useful margin after the reserve")
    return {
        "mode": mode,
        "authorized_points": authorized_points,
        "margin_points": margin_points,
        "minimum_remaining_points": minimum_remaining_points,
        "stop_increment_points": threshold_points,
        "baseline_used_percent": baseline_used,
    }


def _validate_points(value: Any, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BudgetPolicyError(f"{label} must be a number")
    if not math.isfinite(value) or value < 0 or value > 100:
        raise BudgetPolicyError(f"{label} must be between 0 and 100")


def _validate_state(value: Any) -> dict[str, Any]:
    try:
        return _validate_state_document(value)
    except BudgetPolicyError as exc:
        raise ValueError("persisted quota state failed schema validation") from exc


def _validate_state_document(value: Any) -> dict[str, Any]:
    expected = {
        "schema_version",
        "snapshot",
        "snapshot_continuity_valid",
        "proposals",
        "executions",
    }
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise ValueError("unsupported quota state schema")
    if set(value) - expected:
        raise ValueError("quota state has unknown fields")
    if not isinstance(value.get("proposals"), dict) or not isinstance(
        value.get("executions"), dict
    ):
        raise ValueError("quota state collections are invalid")
    if value.get("snapshot") is not None:
        _validate_snapshot(value["snapshot"])
    continuity = value.get("snapshot_continuity_valid", False)
    if not isinstance(continuity, bool):
        raise ValueError("quota snapshot continuity flag is invalid")
    for proposal_id, proposal in value["proposals"].items():
        _validate_identity(proposal_id, "proposal")
        if not isinstance(proposal, dict) or proposal.get("proposal_id") != proposal_id:
            raise ValueError("quota proposal identity is invalid")
        if set(proposal) != {
            "proposal_id",
            "execution_id",
            "project_id",
            "plan_hash",
            "created_at",
            "quota_snapshot_at",
            "windows",
            "digest",
        }:
            raise ValueError("quota proposal contains unsupported fields")
        _validate_identity(proposal.get("execution_id"), "execution")
        _validate_identity(proposal.get("project_id"), "project")
        _validate_optional_hash(proposal.get("plan_hash"))
        _validate_timestamp(proposal.get("created_at"))
        _validate_timestamp(proposal.get("quota_snapshot_at"))
        if not isinstance(proposal.get("digest"), str) or not re.fullmatch(
            r"[0-9a-f]{64}", proposal["digest"]
        ):
            raise ValueError("quota proposal digest is invalid")
        _validate_budget_windows(proposal.get("windows"))
    for execution_id, record in value["executions"].items():
        _validate_identity(execution_id, "execution")
        if not isinstance(record, dict) or record.get("execution_id") != execution_id:
            raise ValueError("quota execution identity is invalid")
        if set(record) != {
            "execution_id",
            "project_id",
            "plan_hash",
            "status",
            "current_authorization_id",
            "authorizations",
            "window_progress",
            "sessions",
            "stop_reason",
            "interruption",
            "violations",
            "history",
        }:
            raise ValueError("quota execution contains unsupported fields")
        _validate_identity(record.get("project_id"), "project")
        _validate_optional_hash(record.get("plan_hash"))
        if record.get("status") not in EXECUTION_STATES:
            raise ValueError("quota execution state is invalid")
        if (
            not isinstance(record.get("authorizations"), list)
            or not isinstance(record.get("sessions"), dict)
            or not isinstance(record.get("window_progress"), dict)
            or not isinstance(record.get("history"), list)
            or not isinstance(record.get("violations"), list)
            or not isinstance(record.get("interruption"), dict)
        ):
            raise ValueError("quota execution data is incomplete")
        for authorization in record["authorizations"]:
            if not isinstance(authorization, dict) or set(authorization) != {
                "authorization_id",
                "proposal_id",
                "digest",
                "authorized_at",
                "execution_id",
                "project_id",
                "plan_hash",
                "windows",
            }:
                raise ValueError("quota authorization is invalid")
            for key in ("authorization_id", "proposal_id"):
                if not isinstance(authorization.get(key), str) or not re.fullmatch(
                    r"[0-9a-f-]{36}", authorization[key]
                ):
                    raise ValueError("quota authorization identity is invalid")
            if authorization.get("execution_id") != execution_id:
                raise ValueError("quota authorization execution identity is invalid")
            _validate_identity(authorization.get("project_id"), "project")
            _validate_optional_hash(authorization.get("plan_hash"))
            _validate_timestamp(authorization.get("authorized_at"))
            if not isinstance(authorization.get("digest"), str) or not re.fullmatch(
                r"[0-9a-f]{64}", authorization["digest"]
            ):
                raise ValueError("quota authorization digest is invalid")
            _validate_budget_windows(authorization.get("windows"))
        _validate_window_progress(record.get("window_progress"))
        _validate_execution_sessions(record["sessions"])
        _validate_interruption(record["interruption"])
        _validate_execution_history(record["history"])
        _validate_violations(record["violations"])
        current_id = record.get("current_authorization_id")
        if current_id is not None and not any(
            item.get("authorization_id") == current_id for item in record["authorizations"]
        ):
            raise ValueError("current quota authorization is missing")
    return value


def _validate_budget_windows(windows: Any) -> None:
    if not isinstance(windows, dict) or set(windows) != set(WINDOWS.values()):
        raise ValueError("both quota window rules are required")
    for name in WINDOWS.values():
        item = windows[name]
        if not isinstance(item, dict) or set(item) != {
            "mode",
            "authorized_points",
            "margin_points",
            "minimum_remaining_points",
            "stop_increment_points",
            "baseline_used_percent",
            "window_duration_minutes",
            "baseline_resets_at",
        }:
            raise ValueError("quota window rule is invalid")
        for key in (
            "baseline_used_percent",
            "baseline_resets_at",
            "stop_increment_points",
            "margin_points",
            "minimum_remaining_points",
            "window_duration_minutes",
        ):
            if key not in item:
                raise ValueError("quota window rule is incomplete")
        duration = 300 if name == "five_hours" else 10080
        baseline = item["baseline_used_percent"]
        reset = item["baseline_resets_at"]
        increment = item["stop_increment_points"]
        margin = item["margin_points"]
        reserve = item["minimum_remaining_points"]
        if isinstance(baseline, bool) or not isinstance(baseline, int) or not 0 <= baseline <= 100:
            raise ValueError("quota baseline is invalid")
        if item["window_duration_minutes"] != duration or not isinstance(reset, str):
            raise ValueError("quota window identity is invalid")
        _validate_timestamp(reset)
        if item["mode"] not in {"all", "additional"}:
            raise ValueError("quota window mode is invalid")
        for value in (item["authorized_points"], increment, margin):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("quota window points are invalid")
            if not math.isfinite(value) or not 0 <= value <= 100:
                raise ValueError("quota window points are outside 0..100")
        if item["mode"] == "all" and item["authorized_points"] != 100 - baseline:
            raise ValueError("all-quota authorization does not match its baseline")
        if item["mode"] == "additional" and item["authorized_points"] <= 0:
            raise ValueError("additional quota authorization is not positive")
        if increment != max(0.0, item["authorized_points"] - margin):
            raise ValueError("quota stop threshold does not match its authorization")
        if reserve is not None:
            _validate_points(reserve, "minimum remaining reserve")


def _validate_snapshot(snapshot: Any) -> None:
    if not isinstance(snapshot, dict) or set(snapshot) != {
        "bucket",
        "ordinary_usage_allowed",
        "windows",
        "observed_at",
        "source",
    }:
        raise ValueError("persisted quota snapshot is invalid")
    if snapshot["bucket"] != "codex" or snapshot["source"] not in {"read", "event"}:
        raise ValueError("persisted quota snapshot identity is invalid")
    if snapshot["ordinary_usage_allowed"] is not None and not isinstance(
        snapshot["ordinary_usage_allowed"], bool
    ):
        raise ValueError("persisted ordinary usage authorization is invalid")
    _validate_timestamp(snapshot["observed_at"])
    windows = snapshot["windows"]
    if not isinstance(windows, dict) or set(windows) != set(WINDOWS.values()):
        raise ValueError("persisted quota windows are invalid")
    for name, duration in (("five_hours", 300), ("weekly", 10080)):
        window = windows[name]
        if not isinstance(window, dict) or set(window) != {
            "used_percent",
            "remaining_percent",
            "window_duration_minutes",
            "resets_at",
            "reset_epoch",
        }:
            raise ValueError("persisted quota window is invalid")
        used = window["used_percent"]
        remaining = window["remaining_percent"]
        reset_epoch = window["reset_epoch"]
        if (
            isinstance(used, bool)
            or not isinstance(used, int)
            or not 0 <= used <= 100
            or isinstance(remaining, bool)
            or not isinstance(remaining, int)
            or remaining != 100 - used
            or window["window_duration_minutes"] != duration
            or isinstance(reset_epoch, bool)
            or not isinstance(reset_epoch, int)
            or reset_epoch <= 0
        ):
            raise ValueError("persisted quota window values are invalid")
        _validate_timestamp(window["resets_at"])
        if int(datetime.fromisoformat(window["resets_at"]).timestamp()) != reset_epoch:
            raise ValueError("persisted quota reset timestamp is inconsistent")


def _validate_window_progress(progress: Any) -> None:
    if not isinstance(progress, dict) or set(progress) != set(WINDOWS.values()):
        raise ValueError("quota window progress is invalid")
    for item in progress.values():
        if not isinstance(item, dict) or set(item) != {
            "cumulative_account_increment_points",
            "last_account_used_percent",
            "resets_at",
        }:
            raise ValueError("quota progress entry is invalid")
        increment = item["cumulative_account_increment_points"]
        used = item["last_account_used_percent"]
        if (
            isinstance(increment, bool)
            or not isinstance(increment, (int, float))
            or not math.isfinite(increment)
            or increment < 0
            or isinstance(used, bool)
            or not isinstance(used, int)
            or not 0 <= used <= 100
        ):
            raise ValueError("quota progress values are invalid")
        _validate_timestamp(item["resets_at"])


def _validate_execution_sessions(sessions: Any) -> None:
    if not isinstance(sessions, dict):
        raise ValueError("execution sessions are invalid")
    for thread_id, session in sessions.items():
        if not isinstance(thread_id, str) or not thread_id or len(thread_id) > 256:
            raise ValueError("managed thread identity is invalid")
        if not isinstance(session, dict) or set(session) - {
            "session_id",
            "thread_id",
            "role",
            "task_id",
            "workspace",
            "turns",
            "registered_at",
            "start_uncertain",
            "reconciled_at",
        }:
            raise ValueError("managed session contains unsupported fields")
        for key in ("session_id", "thread_id", "role", "workspace"):
            if not isinstance(session.get(key), str):
                raise ValueError("managed session identity is incomplete")
        if session["thread_id"] != thread_id or not isinstance(session.get("turns"), dict):
            raise ValueError("managed session turn map is invalid")
        _validate_timestamp(session.get("registered_at"))
        if "reconciled_at" in session:
            _validate_timestamp(session["reconciled_at"])
        if "start_uncertain" in session and not isinstance(session["start_uncertain"], bool):
            raise ValueError("managed session ambiguity flag is invalid")
        for client_id, turn in session["turns"].items():
            if not isinstance(client_id, str) or not isinstance(turn, dict) or set(turn) - {
                "client_message_id",
                "turn_id",
                "effort_requested",
                "status",
                "updated_at",
                "terminal_event_seen",
                "previous_status",
            }:
                raise ValueError("managed turn contains unsupported fields")
            if turn.get("client_message_id") != client_id or not isinstance(
                turn.get("status"), str
            ):
                raise ValueError("managed turn identity is invalid")
            _validate_timestamp(turn.get("updated_at"))


def _validate_interruption(value: Any) -> None:
    if not isinstance(value, dict) or set(value) != {"confirmed", "outcomes", "updated_at"}:
        raise ValueError("execution interruption state is invalid")
    if not isinstance(value["confirmed"], bool) or not isinstance(value["outcomes"], list):
        raise ValueError("execution interruption result is invalid")
    _validate_timestamp(value["updated_at"])
    allowed = {
        "thread_id",
        "turn_id",
        "interrupt_request_accepted",
        "status",
        "confirmed",
        "terminal_event_seen",
        "terminal_status",
        "target_turn_not_active",
    }
    for outcome in value["outcomes"]:
        if not isinstance(outcome, dict) or set(outcome) - allowed:
            raise ValueError("interruption outcome contains unsupported fields")
        for key in ("thread_id", "turn_id", "status", "terminal_status"):
            if key in outcome and outcome[key] is not None and not isinstance(outcome[key], str):
                raise ValueError("interruption outcome field is invalid")
        for key in (
            "interrupt_request_accepted",
            "confirmed",
            "terminal_event_seen",
            "target_turn_not_active",
        ):
            if key in outcome and not isinstance(outcome[key], bool):
                raise ValueError("interruption outcome flag is invalid")


def _validate_execution_history(history: Any) -> None:
    if not isinstance(history, list):
        raise ValueError("execution history is invalid")
    allowed = {
        "timestamp",
        "event",
        "authorization_id",
        "client_message_id",
        "effort_requested",
        "status",
        "turn_id",
        "reason",
        "window",
        "thread_id",
    }
    for entry in history:
        if not isinstance(entry, dict) or set(entry) - allowed:
            raise ValueError("execution history contains unsupported fields")
        _validate_timestamp(entry.get("timestamp"))
        if not isinstance(entry.get("event"), str):
            raise ValueError("execution history event is invalid")


def _validate_violations(violations: Any) -> None:
    if not isinstance(violations, list):
        raise ValueError("execution violations are invalid")
    for item in violations:
        if not isinstance(item, dict) or set(item) - {"timestamp", "reason", "thread_id"}:
            raise ValueError("execution violation contains unsupported fields")
        _validate_timestamp(item.get("timestamp"))
        if not isinstance(item.get("reason"), str):
            raise ValueError("execution violation reason is invalid")
        if "thread_id" in item and not isinstance(item["thread_id"], str):
            raise ValueError("execution violation thread identity is invalid")


def _validate_optional_hash(value: Any) -> None:
    if value is not None and (
        not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
    ):
        raise ValueError("plan hash is invalid")


def _validate_timestamp(value: Any) -> None:
    if not isinstance(value, str):
        raise ValueError("timestamp is invalid")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("timestamp is invalid") from exc
    if parsed.tzinfo is None:
        raise ValueError("timestamp must be timezone aware")


def _default_state() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "snapshot": None,
        "snapshot_continuity_valid": False,
        "proposals": {},
        "executions": {},
    }


class QuotaSupervisor:
    """Persist account snapshots and budgets; gate and interrupt owned sessions."""

    def __init__(
        self,
        app_server: Any,
        *,
        data_dir: Path | None = None,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        freshness_limit: float = FRESHNESS_LIMIT_SECONDS,
        request_timeout: float = REQUEST_TIMEOUT_SECONDS,
        retries: int = MAX_RETRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if poll_interval <= 0 or freshness_limit <= 0 or request_timeout <= 0 or retries < 1:
            raise ValueError("quota polling and timeout settings must be positive")
        self.app_server = app_server
        self.data_dir = data_dir or agent_data_dir()
        self.store = AtomicJsonStore(
            self.data_dir / "quota-state.json",
            default_factory=_default_state,
            validator=_validate_state,
        )
        self.usage_path = self.data_dir / "usage.csv"
        self.poll_interval = poll_interval
        self.freshness_limit = freshness_limit
        self.request_timeout = request_timeout
        self.retries = retries
        self.clock = clock
        self._runtime_snapshot: dict[str, Any] | None = None
        self._last_full_read_monotonic: float | None = None
        self._last_refresh_attempt_monotonic: float | None = None
        self._last_event_monotonic: float | None = None
        self._event_continuity_valid = False
        self._last_error: str | None = None
        self._generation = 0
        self._closed = False
        self._poll_task: asyncio.Task[None] | None = None
        self._event_task: asyncio.Task[None] | None = None
        self._stop_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._stop_locks: dict[str, asyncio.Lock] = {}
        self._runtime_blocked_executions: set[str] = set()
        self._emergency_stop_results: dict[str, dict[str, Any]] = {}
        self._async_lock = asyncio.Lock()
        self._status_refresh_lock = asyncio.Lock()
        self._csv_thread_lock = threading.Lock()
        self.store.read()

    async def start(self) -> None:
        self._closed = False
        self._recover_uncertain_executions()
        if self._can_consume_events():
            self._event_task = asyncio.create_task(
                self._consume_events(), name="agent-studio-quota-events"
            )
        self._poll_task = asyncio.create_task(self._poll_loop(), name="agent-studio-quota-poll")
        if getattr(self.app_server, "connected", False):
            await self.refresh()

    async def close(self) -> None:
        self._closed = True
        tasks = [task for task in (self._poll_task, self._event_task) if task is not None]
        self._poll_task = None
        self._event_task = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._stop_tasks:
            await asyncio.gather(*self._stop_tasks.values(), return_exceptions=True)
        self._stop_tasks.clear()

    async def refresh(self) -> dict[str, Any]:
        """Perform a bounded full account/quota read and reconcile event continuity."""
        self._last_refresh_attempt_monotonic = self.clock()
        last_error: str | None = None
        for attempt in range(self.retries):
            try:
                if not getattr(self.app_server, "connected", False):
                    raise TimeoutError("disconnected")
                read_started = self.clock()
                account, raw = await asyncio.wait_for(
                    asyncio.gather(
                        self.app_server.read_account(timeout=self.request_timeout),
                        self.app_server.read_rate_limits(timeout=self.request_timeout),
                    ),
                    timeout=self.request_timeout,
                )
                account_obj = account.get("account") if isinstance(account, Mapping) else None
                if not isinstance(account_obj, Mapping) or account_obj.get("type") != "chatgpt":
                    raise QuotaDataError("ChatGPT account authorization is unavailable")
                normalized = normalize_rate_limits(raw, source="read")
                await self._accept_full_snapshot(normalized, read_started=read_started)
                return self.view()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = _safe_quota_error(exc)
                if attempt + 1 < self.retries:
                    await asyncio.sleep(min(0.25 * (2**attempt), 1.0))
        self._mark_unavailable(last_error or "quota_read_failed")
        await self._request_stop_for_all("quota_read_unavailable")
        return self.view()

    def view(self) -> dict[str, Any]:
        try:
            state = self.store.read()
        except StorageError:
            self._mark_unavailable("quota_state_persistence_failed")
            self._close_all_admission("quota_state_persistence_failed")
            state = {}
        snapshot = self._runtime_snapshot
        age = (
            self.clock() - self._last_full_read_monotonic
            if self._last_full_read_monotonic is not None
            else None
        )
        fresh = (
            snapshot is not None
            and age is not None
            and 0 <= age <= self.freshness_limit
            and self._event_continuity_valid
        )
        if snapshot is None:
            persisted = state.get("snapshot")
            snapshot = persisted if isinstance(persisted, dict) else None
        windows = snapshot.get("windows") if isinstance(snapshot, dict) else None
        connected = bool(getattr(self.app_server, "connected", False))
        usable = (
            fresh
            and connected
            and isinstance(snapshot, dict)
            and snapshot.get("ordinary_usage_allowed") is True
            and isinstance(windows, dict)
            and all(isinstance(windows.get(name), dict) for name in WINDOWS.values())
        )
        return {
            "available": bool(usable),
            "bucket": "codex",
            "consumption_scope": "account_wide_observed",
            "consumption_description": "Consumo observado de la cuenta durante la ejecución",
            "ordinary_usage_allowed": (
                snapshot.get("ordinary_usage_allowed") if isinstance(snapshot, dict) else None
            ),
            "windows": windows or {"five_hours": None, "weekly": None},
            "sampled_at": snapshot.get("observed_at") if isinstance(snapshot, dict) else None,
            "source": snapshot.get("source") if isinstance(snapshot, dict) else None,
            "freshness": {
                "state": "fresh" if fresh else "stale",
                "age_seconds": age if age is not None and age >= 0 else None,
                "maximum_age_seconds": self.freshness_limit,
                "event_continuity_valid": self._event_continuity_valid,
            },
            "connected": connected,
            "reason": None if usable else self._last_error or _unavailable_reason(snapshot, fresh),
        }

    async def status(self, *, refresh_if_stale: bool = True) -> dict[str, Any]:
        current = self.view()
        if (
            refresh_if_stale
            and not current["available"]
            and getattr(self.app_server, "connected", False)
        ):
            async with self._status_refresh_lock:
                current = self.view()
                last_attempt = self._last_refresh_attempt_monotonic
                attempt_due = last_attempt is None or (
                    self.clock() - last_attempt >= self.poll_interval
                )
                if (
                    not current["available"]
                    and getattr(self.app_server, "connected", False)
                    and attempt_due
                ):
                    current = await self.refresh()
        return current

    async def propose_budget(
        self,
        *,
        execution_id: str,
        project_id: str,
        plan_hash: str | None,
        windows: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, Any]:
        _validate_identity(execution_id, "execution")
        _validate_identity(project_id, "project")
        if plan_hash is not None and (
            not isinstance(plan_hash, str)
            or len(plan_hash) != 64
            or any(char not in "0123456789abcdef" for char in plan_hash)
        ):
            raise BudgetPolicyError("plan hash is invalid")
        current = await self.status(refresh_if_stale=True)
        if not current["available"]:
            raise BudgetPolicyError("a fresh, authorized quota snapshot is required")
        if set(windows) != set(WINDOWS.values()):
            raise BudgetPolicyError("both five-hour and weekly budgets are required")
        resolved: dict[str, Any] = {}
        for name in WINDOWS.values():
            config = windows[name]
            if not isinstance(config, Mapping):
                raise BudgetPolicyError("window budget configuration is invalid")
            baseline = current["windows"].get(name)
            if not isinstance(baseline, Mapping):
                raise BudgetPolicyError("a quota window baseline is unavailable")
            resolved[name] = calculate_window_budget(
                baseline["used_percent"],
                mode=config.get("mode"),
                limit_points=config.get("limit_points"),
                margin_points=config.get("margin_points", 3),
                minimum_remaining_points=config.get("minimum_remaining_points"),
            ) | {
                "window_duration_minutes": baseline["window_duration_minutes"],
                "baseline_resets_at": baseline["resets_at"],
            }
        proposal_id = str(uuid.uuid4())
        created_at = _now_iso()
        proposal = {
            "proposal_id": proposal_id,
            "execution_id": execution_id,
            "project_id": project_id,
            "plan_hash": plan_hash,
            "created_at": created_at,
            "quota_snapshot_at": current["sampled_at"],
            "windows": resolved,
        }
        proposal["digest"] = _digest(proposal)
        self.store.update(lambda state: _add_proposal(state, proposal))
        return proposal

    async def authorize_budget(
        self, execution_id: str, proposal_id: str, digest: str
    ) -> dict[str, Any]:
        _validate_identity(execution_id, "execution")
        current = await self.status(refresh_if_stale=True)
        if not current["available"]:
            raise BudgetPolicyError("a fresh quota snapshot is required to authorize a budget")
        now = _now_iso()
        authorization_id = str(uuid.uuid4())
        authorized: dict[str, Any] = {}

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            proposal = state["proposals"].get(proposal_id)
            if not isinstance(proposal, dict) or proposal.get("execution_id") != execution_id:
                raise BudgetPolicyError("budget proposal does not match this execution")
            if not hmac.compare_digest(proposal.get("digest", ""), digest):
                raise BudgetPolicyError("budget proposal authorization digest is invalid")
            if (
                _digest({key: value for key, value in proposal.items() if key != "digest"})
                != digest
            ):
                raise BudgetPolicyError("budget proposal changed after it was prepared")
            if proposal.get("project_id") is None or proposal.get("windows") is None:
                raise BudgetPolicyError("budget proposal is incomplete")
            existing = state["executions"].get(execution_id)
            if existing is not None and (
                existing["project_id"] != proposal["project_id"]
                or existing.get("plan_hash") != proposal.get("plan_hash")
            ):
                raise BudgetPolicyError("execution identity is already bound to another plan")
            for name in WINDOWS.values():
                old_window = proposal["windows"][name]
                live_window = current["windows"][name]
                if old_window["baseline_resets_at"] != live_window["resets_at"]:
                    raise BudgetPolicyError("quota window reset changed; prepare a new proposal")
                if old_window["baseline_used_percent"] != live_window["used_percent"]:
                    raise BudgetPolicyError("quota baseline changed; prepare a new proposal")
            authorization = {
                "authorization_id": authorization_id,
                "proposal_id": proposal_id,
                "digest": digest,
                "authorized_at": now,
                "execution_id": execution_id,
                "project_id": proposal["project_id"],
                "plan_hash": proposal.get("plan_hash"),
                "windows": proposal["windows"],
            }
            if existing is None:
                existing = {
                    "execution_id": execution_id,
                    "project_id": proposal["project_id"],
                    "plan_hash": proposal.get("plan_hash"),
                    "status": "READY",
                    "current_authorization_id": authorization_id,
                    "authorizations": [],
                    "window_progress": {},
                    "sessions": {},
                    "stop_reason": None,
                    "interruption": {"confirmed": True, "outcomes": [], "updated_at": now},
                    "violations": [],
                    "history": [],
                }
            else:
                existing["current_authorization_id"] = authorization_id
            existing["authorizations"].append(authorization)
            existing["window_progress"] = {
                name: {
                    "cumulative_account_increment_points": 0.0,
                    "last_account_used_percent": current["windows"][name]["used_percent"],
                    "resets_at": current["windows"][name]["resets_at"],
                }
                for name in WINDOWS.values()
            }
            existing["history"].append(
                {
                    "timestamp": now,
                    "event": "budget_authorized",
                    "authorization_id": authorization_id,
                }
            )
            if existing["status"] == "READY":
                existing["stop_reason"] = None
            state["executions"][execution_id] = existing
            state["proposals"].pop(proposal_id, None)
            authorized.update(existing)
            return state

        try:
            self.store.update(mutate)
        except StorageError as exc:
            self._close_admission(execution_id, "quota_state_persistence_failed")
            raise BudgetPolicyError("budget authorization could not be durably recorded") from exc
        try:
            self._append_usage_rows(
                [
                    _usage_row(
                        execution_id,
                        name,
                        current["windows"][name],
                        "budget_authorized",
                        0,
                        "READY",
                    )
                    for name in WINDOWS.values()
                ]
            )
        except StorageError as exc:
            self._close_admission(execution_id, "quota_state_persistence_failed")
            raise BudgetPolicyError("budget authorization history could not be recorded") from exc
        return _public_execution(authorized)

    def execution(self, execution_id: str) -> dict[str, Any]:
        _validate_identity(execution_id, "execution")
        emergency = self._emergency_stop_results.get(execution_id)
        if emergency is not None:
            return _public_execution(emergency)
        try:
            record = self.store.read()["executions"].get(execution_id)
        except StorageError:
            emergency = self._emergency_stop_results.get(execution_id)
            if emergency is not None:
                return _public_execution(emergency)
            raise
        if not isinstance(record, dict):
            raise KeyError("execution budget was not found")
        return _public_execution(record)

    def register_session(self, session: Any) -> None:
        profile = getattr(session, "agent_profile", None)
        execution_id = getattr(profile, "execution_id", None)
        if not isinstance(execution_id, str):
            raise BudgetPolicyError("managed role session must identify its authorized execution")
        _validate_identity(execution_id, "execution")
        now = _now_iso()

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            record = state["executions"].get(execution_id)
            if not isinstance(record, dict) or not record.get("current_authorization_id"):
                raise BudgetPolicyError("execution has no explicitly authorized budget")
            if record["status"] not in {"READY", "RUNNING"}:
                raise BudgetPolicyError("execution is not admitting managed sessions")
            record["sessions"][session.thread_id] = {
                "session_id": session.session_id,
                "thread_id": session.thread_id,
                "role": session.role,
                "task_id": session.task_id,
                "workspace": str(session.workspace),
                "turns": {},
                "registered_at": now,
            }
            state["executions"][execution_id] = record
            return state

        try:
            self.store.update(mutate)
        except StorageError as exc:
            self._close_admission(execution_id, "quota_state_persistence_failed")
            raise BudgetPolicyError("session ownership could not be durably associated") from exc

    def before_turn_start(
        self,
        session: Any,
        effort: str,
        raw_limits: Mapping[str, Any],
        client_message_id: str,
        *,
        read_started: float,
    ) -> None:
        """Synchronous final gate; no await occurs between it and JSON-RPC dispatch."""
        profile = getattr(session, "agent_profile", None)
        execution_id = getattr(profile, "execution_id", None)
        if not isinstance(execution_id, str):
            raise BudgetPolicyError("managed turn does not identify an authorized execution")
        if execution_id in self._runtime_blocked_executions:
            raise BudgetPolicyError("execution is blocked after a quota state failure")
        if (
            self._last_full_read_monotonic is None
            or self.clock() - self._last_full_read_monotonic > self.freshness_limit
        ):
            self._close_all_admission("quota_snapshot_stale")
            raise BudgetPolicyError("quota sample became stale before turn start")
        try:
            normalized = normalize_rate_limits(raw_limits, source="read")
            self._accept_full_snapshot_sync(normalized, read_started=read_started)
        except StorageError as exc:
            self._close_admission(execution_id, "quota_state_persistence_failed")
            self._close_all_admission("quota_state_persistence_failed")
            raise BudgetPolicyError("quota state could not be persisted") from exc
        except QuotaDataError as exc:
            self._close_all_admission("quota_event_continuity_lost")
            raise BudgetPolicyError("quota snapshot requires reconciliation") from exc
        view = self.view()
        if not view["available"]:
            self._close_all_admission("quota_snapshot_unavailable")
            raise BudgetPolicyError(
                "fresh Codex quota and ordinary usage authorization are required"
            )
        now = _now_iso()
        stop_reason: str | None = None

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            nonlocal stop_reason
            record = state["executions"].get(execution_id)
            if not isinstance(record, dict):
                raise BudgetPolicyError("execution budget is not authorized")
            if record.get("status") not in {"READY", "RUNNING"}:
                raise BudgetPolicyError("execution is stopping, paused, or blocked")
            if record.get("current_authorization_id") is None:
                raise BudgetPolicyError("execution has no current budget authorization")
            if record.get("violations"):
                record["status"] = "BLOCKED"
                record["stop_reason"] = "policy_violation_pending"
                record["interruption"] = _pending_interruption(now)
                stop_reason = record["stop_reason"]
                state["executions"][execution_id] = record
                return state
            authorization = _current_authorization(record)
            progress = record["window_progress"]
            for name in WINDOWS.values():
                quota = view["windows"].get(name)
                rule = authorization["windows"].get(name)
                previous = progress.get(name)
                if (
                    not isinstance(quota, dict)
                    or not isinstance(rule, dict)
                    or not isinstance(previous, dict)
                ):
                    raise BudgetPolicyError("authorized quota window state is incomplete")
                if quota["resets_at"] != rule["baseline_resets_at"]:
                    stop_reason = f"{name}_window_reset_unreconciled"
                    continue
                baseline = rule["baseline_used_percent"]
                increment = max(
                    float(previous.get("cumulative_account_increment_points", 0.0)),
                    float(quota["used_percent"] - baseline),
                    0.0,
                )
                previous["cumulative_account_increment_points"] = increment
                previous["last_account_used_percent"] = quota["used_percent"]
                previous["resets_at"] = quota["resets_at"]
                remaining = quota["remaining_percent"]
                reserve = rule["minimum_remaining_points"] or 0.0
                if increment >= rule["stop_increment_points"]:
                    stop_reason = stop_reason or f"{name}_budget_threshold"
                if remaining <= reserve + rule["margin_points"]:
                    stop_reason = stop_reason or f"{name}_minimum_reserve"
            if stop_reason:
                record["status"] = "STOPPING"
                record["stop_reason"] = stop_reason
                record["interruption"] = _pending_interruption(now)
                record["history"].append(
                    {"timestamp": now, "event": "stop_requested", "reason": stop_reason}
                )
            else:
                record["status"] = "RUNNING"
                record["history"].append(
                    {
                        "timestamp": now,
                        "event": "turn_start_reserved",
                        "client_message_id": client_message_id,
                        "effort_requested": effort,
                    }
                )
                session_record = record["sessions"].get(session.thread_id)
                if not isinstance(session_record, dict):
                    raise BudgetPolicyError("session is not registered to this execution")
                session_record["turns"][client_message_id] = {
                    "client_message_id": client_message_id,
                    "turn_id": None,
                    "effort_requested": effort,
                    "status": "start_pending",
                    "updated_at": now,
                }
                record["sessions"][session.thread_id] = session_record
            state["executions"][execution_id] = record
            return state

        self.store.update(mutate)
        if stop_reason:
            self._schedule_stop(execution_id, stop_reason)
            raise BudgetPolicyError("execution budget requires a coordinated stop")

    def turn_start_result(
        self,
        session: Any,
        client_message_id: str,
        *,
        turn_id: str | None,
        status: str,
    ) -> None:
        profile = getattr(session, "agent_profile", None)
        execution_id = getattr(profile, "execution_id", None)
        if not isinstance(execution_id, str):
            return
        now = _now_iso()

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            record = state["executions"].get(execution_id)
            session_record = record.get("sessions", {}).get(session.thread_id) if record else None
            turn = (
                session_record.get("turns", {}).get(client_message_id) if session_record else None
            )
            if isinstance(turn, dict):
                turn.update({"turn_id": turn_id, "status": status, "updated_at": now})
                if turn_id is not None:
                    turn["turn_id"] = turn_id
                record["history"].append(
                    {
                        "timestamp": now,
                        "event": "turn_start_result",
                        "status": status,
                        "turn_id": turn_id,
                    }
                )
                state["executions"][execution_id] = record
            return state

        try:
            self.store.update(mutate)
        except StorageError as exc:
            self._close_admission(execution_id, "quota_state_persistence_failed")
            raise BudgetPolicyError("turn outcome could not be durably recorded") from exc

    def before_turn_send(
        self, session: Any, effort: str, client_message_id: str
    ) -> None:
        """Final synchronous check executed after the App Server write lock is held."""
        profile = getattr(session, "agent_profile", None)
        execution_id = getattr(profile, "execution_id", None)
        if not isinstance(execution_id, str):
            raise BudgetPolicyError("managed turn does not identify its authorized execution")
        if execution_id in self._runtime_blocked_executions:
            raise BudgetPolicyError("execution is blocked after a quota state failure")
        if getattr(session, "stop_required", False):
            self._close_admission(execution_id, "policy_violation")
            raise BudgetPolicyError("managed session has a pending stop requirement")
        if self._last_full_read_monotonic is None or (
            self.clock() - self._last_full_read_monotonic > self.freshness_limit
        ):
            self._close_all_admission("quota_snapshot_stale")
            raise BudgetPolicyError("quota sample is stale at JSON-RPC dispatch")
        latest_event = getattr(self.app_server, "quota_event_received_monotonic", None)
        if isinstance(latest_event, (int, float)) and latest_event > self._last_full_read_monotonic:
            self._close_all_admission("quota_event_continuity_lost")
            raise BudgetPolicyError("a newer quota event must be reconciled before dispatch")
        if not self._event_continuity_valid or not getattr(
            self.app_server, "connected", False
        ):
            self._close_all_admission("quota_event_continuity_lost")
            raise BudgetPolicyError("Codex quota transport is not reconciled")
        try:
            state = self.store.read()
        except StorageError as exc:
            self._close_admission(execution_id, "quota_state_persistence_failed")
            self._close_all_admission("quota_state_persistence_failed")
            raise BudgetPolicyError("quota admission state could not be read") from exc
        record = state["executions"].get(execution_id)
        if not isinstance(record, dict) or record.get("status") != "RUNNING":
            raise BudgetPolicyError("execution admission closed before JSON-RPC dispatch")
        saved = record.get("sessions", {}).get(session.thread_id)
        pending = saved.get("turns", {}).get(client_message_id) if isinstance(saved, dict) else None
        if not isinstance(pending, dict) or pending.get("status") != "start_pending":
            raise BudgetPolicyError("turn start intent is not durably registered")
        if pending.get("effort_requested") != effort:
            raise BudgetPolicyError("turn effort differs from the durable start intent")

    async def request_stop(self, execution_id: str, reason: str) -> dict[str, Any]:
        return await self._stop_execution(execution_id, reason)

    async def resume(self, execution_id: str) -> dict[str, Any]:
        current = await self.status(refresh_if_stale=True)
        if not current["available"]:
            raise BudgetPolicyError("fresh authorized quota is required before resuming")
        now = _now_iso()

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            record = state["executions"].get(execution_id)
            if not isinstance(record, dict):
                raise BudgetPolicyError("execution budget was not found")
            if record.get("status") != "PAUSED":
                raise BudgetPolicyError("only a reconciled paused execution can resume")
            if not record.get("interruption", {}).get("confirmed"):
                raise BudgetPolicyError("previous interruption is not reconciled")
            if record.get("violations"):
                raise BudgetPolicyError("critical policy violations block resumption")
            authorization = _current_authorization(record)
            for name in WINDOWS.values():
                quota = current["windows"][name]
                rule = authorization["windows"][name]
                if quota["resets_at"] != rule["baseline_resets_at"]:
                    raise BudgetPolicyError("quota window reset requires a new authorization")
                progress = record["window_progress"][name]
                increment = max(
                    float(progress.get("cumulative_account_increment_points", 0.0)),
                    float(quota["used_percent"] - rule["baseline_used_percent"]),
                    0.0,
                )
                remaining = quota["remaining_percent"]
                reserve = rule["minimum_remaining_points"] or 0.0
                if (
                    increment >= rule["stop_increment_points"]
                    or remaining <= reserve + rule["margin_points"]
                ):
                    raise BudgetPolicyError("authorized budget has no remaining useful capacity")
                progress["cumulative_account_increment_points"] = increment
                progress["last_account_used_percent"] = quota["used_percent"]
            record["status"] = "READY"
            record["stop_reason"] = None
            record["history"].append({"timestamp": now, "event": "resume_authorized"})
            state["executions"][execution_id] = record
            return state

        record = self.store.update(mutate)["executions"][execution_id]
        resume_runtime = getattr(self.app_server, "resume_execution_starts", None)
        try:
            if callable(resume_runtime):
                resume_runtime(execution_id)
        except Exception as exc:
            self.store.update(
                lambda state: _set_execution_status(
                    state, execution_id, "PAUSED", "runtime_policy_revalidation_failed"
                )
            )
            raise BudgetPolicyError(
                "managed session policy no longer permits resumption"
            ) from exc
        self._runtime_blocked_executions.discard(execution_id)
        return _public_execution(record)

    def record_violation(
        self,
        execution_id: str,
        reason: str,
        thread_id: str | None = None,
        *,
        schedule_stop: bool = True,
    ) -> None:
        _validate_identity(execution_id, "execution")
        now = _now_iso()

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            record = state["executions"].get(execution_id)
            if isinstance(record, dict):
                violation = {"timestamp": now, "reason": _safe_reason(reason)}
                if thread_id:
                    violation["thread_id"] = thread_id
                record["violations"].append(violation)
                record["status"] = "BLOCKED"
                record["stop_reason"] = "policy_violation"
                record["interruption"] = _pending_interruption(now)
                record["history"].append(
                    {"timestamp": now, "event": "policy_violation", **violation}
                )
                state["executions"][execution_id] = record
            return state

        try:
            self.store.update(mutate)
        except StorageError:
            self._close_admission(execution_id, "quota_state_persistence_failed")
            return
        if schedule_stop:
            self._schedule_stop(execution_id, "policy_violation")

    def record_session_violation(self, session: Any, reason: str) -> None:
        profile = getattr(session, "agent_profile", None)
        execution_id = getattr(profile, "execution_id", None)
        if isinstance(execution_id, str):
            self.record_violation(execution_id, reason, getattr(session, "thread_id", None))

    def preflight_failure(self, session: Any, reason: str) -> None:
        """Close this execution's admission after an inference preflight failure."""
        profile = getattr(session, "agent_profile", None)
        execution_id = getattr(profile, "execution_id", None)
        if isinstance(execution_id, str):
            if _safe_reason(reason) == "policy_violation":
                self._close_admission(execution_id, reason)
            else:
                self._close_all_admission(reason)

    def _close_all_admission(self, reason: str) -> None:
        for execution_id in self._execution_ids():
            self._close_admission(execution_id, reason)

    def _execution_ids(self) -> list[str]:
        try:
            state = self.store.read()
            return [
                execution_id
                for execution_id, record in state["executions"].items()
                if record.get("status") in {"READY", "RUNNING", "STOPPING"}
            ]
        except StorageError:
            getter = getattr(self.app_server, "managed_execution_ids", None)
            return list(getter()) if callable(getter) else []

    def _close_admission(self, execution_id: str, reason: str) -> None:
        reason = _safe_reason(reason)
        self._runtime_blocked_executions.add(execution_id)
        blocker = getattr(self.app_server, "block_execution_starts", None)
        if callable(blocker):
            blocker(execution_id, reason)
        now = _now_iso()

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            record = state["executions"].get(execution_id)
            if isinstance(record, dict) and record.get("status") in {"READY", "RUNNING"}:
                record["status"] = "STOPPING"
                record["stop_reason"] = reason
                record["interruption"] = _pending_interruption(now)
                record["history"].append(
                    {"timestamp": now, "event": "stop_admission_closed", "reason": reason}
                )
                state["executions"][execution_id] = record
            return state

        try:
            self.store.update(mutate)
        except StorageError:
            self._last_error = "quota_state_persistence_failed"
            self._schedule_emergency_stop(execution_id, reason)
        else:
            self._schedule_stop(execution_id, reason)

    async def _accept_full_snapshot(self, snapshot: dict[str, Any], *, read_started: float) -> None:
        async with self._async_lock:
            self._accept_full_snapshot_sync(snapshot, read_started=read_started)

    def _accept_full_snapshot_sync(self, snapshot: dict[str, Any], *, read_started: float) -> None:
        observed = self.clock()
        latest_event = getattr(self.app_server, "quota_event_received_monotonic", None)
        if (
            self._last_event_monotonic is not None
            and self._last_event_monotonic > read_started
        ) or (isinstance(latest_event, (int, float)) and latest_event > read_started):
            # A queued rate event was observed after this read started; it must
            # be consumed or reconciled before the older response can replace it.
            raise QuotaDataError("quota read is older than a received quota event")
        previous = self._runtime_snapshot
        self._runtime_snapshot = snapshot
        self._last_full_read_monotonic = observed
        self._event_continuity_valid = True
        self._last_error = None
        self._generation += 1
        old_windows = previous.get("windows", {}) if isinstance(previous, dict) else {}
        for name in WINDOWS.values():
            window = snapshot["windows"][name]
            prior = old_windows.get(name) if isinstance(old_windows, dict) else None
            if prior != window:
                self._append_usage_rows(
                    [_usage_row("", name, window, "account_read", None, "OBSERVED")]
                )
        self.store.update(lambda state: _persist_snapshot(state, snapshot, continuity_valid=True))
        self._apply_snapshot_to_budgets(snapshot)

    async def _consume_events(self) -> None:
        while not self._closed:
            try:
                event = await self.app_server.next_event(timeout=1.0)
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except EventStreamInvalidatedError:
                await self._reconcile_event_stream()
                continue
            except Exception:
                self._mark_unavailable("quota_event_stream_unavailable")
                await self._request_stop_for_all("quota_event_stream_unavailable")
                await asyncio.sleep(0.25)
                continue
            if getattr(event, "method", None) != "account/rateLimits/updated":
                continue
            params = event.params if isinstance(event.params, Mapping) else {}
            received = getattr(event, "received_monotonic", None)
            now_mono = self.clock()
            if isinstance(received, (int, float)) and received < (
                self._last_full_read_monotonic or 0
            ):
                continue
            try:
                async with self._async_lock:
                    current = self._runtime_snapshot
                    if current is None or not self._event_continuity_valid:
                        raise QuotaDataError("quota event requires a full snapshot")
                    merged = merge_rate_limit_event(current, params)
                    self._runtime_snapshot = merged
                    self._last_event_monotonic = (
                        float(received) if isinstance(received, (int, float)) else now_mono
                    )
                    self._generation += 1
                    self.store.update(
                        lambda state: _persist_snapshot(state, merged, continuity_valid=True)
                    )
                    self._apply_snapshot_to_budgets(merged)
            except Exception:
                await self._reconcile_event_stream()

    async def _reconcile_event_stream(self) -> None:
        self._event_continuity_valid = False
        self._mark_unavailable("quota_event_continuity_lost")
        await self._request_stop_for_all("quota_event_continuity_lost")
        reset = getattr(self.app_server, "reset_global_event_stream", None)
        if callable(reset):
            reset()
        result = await self.refresh()
        if result["available"]:
            # A second full read closes the boundary between queue reset and the
            # reconciliation snapshot; subsequent events remain ordered in FIFO.
            await self.refresh()

    async def _poll_loop(self) -> None:
        while not self._closed:
            await asyncio.sleep(self.poll_interval)
            if not getattr(self.app_server, "connected", False):
                self._mark_unavailable("codex_disconnected")
                await self._request_stop_for_all("codex_disconnected")
                continue
            await self.refresh()

    def _apply_snapshot_to_budgets(self, snapshot: Mapping[str, Any]) -> None:
        now = _now_iso()
        affected: list[tuple[str, str]] = []
        usage_rows: list[dict[str, Any]] = []

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            for execution_id, record in state["executions"].items():
                if record.get("status") not in {"READY", "RUNNING"}:
                    continue
                if snapshot.get("ordinary_usage_allowed") is not True:
                    record["status"] = "STOPPING"
                    record["stop_reason"] = "ordinary_usage_not_authorized"
                    record["interruption"] = _pending_interruption(now)
                    record["history"].append(
                        {
                            "timestamp": now,
                            "event": "stop_requested",
                            "reason": record["stop_reason"],
                        }
                    )
                    affected.append((execution_id, record["stop_reason"]))
                    state["executions"][execution_id] = record
                    continue
                authorization = _current_authorization(record)
                for name in WINDOWS.values():
                    quota = snapshot["windows"].get(name)
                    rule = authorization["windows"].get(name)
                    progress = record["window_progress"].get(name)
                    if (
                        not isinstance(quota, dict)
                        or not isinstance(rule, dict)
                        or not isinstance(progress, dict)
                    ):
                        record["status"] = "STOPPING"
                        record["stop_reason"] = "quota_window_unavailable"
                        record["interruption"] = _pending_interruption(now)
                        affected.append((execution_id, record["stop_reason"]))
                        break
                    if quota["resets_at"] != rule["baseline_resets_at"]:
                        record["status"] = "STOPPING"
                        record["stop_reason"] = f"{name}_window_reset_unreconciled"
                        record["interruption"] = _pending_interruption(now)
                        record["history"].append(
                            {"timestamp": now, "event": "window_reset_detected", "window": name}
                        )
                        affected.append((execution_id, record["stop_reason"]))
                        break
                    increment = max(
                        float(progress.get("cumulative_account_increment_points", 0.0)),
                        float(quota["used_percent"] - rule["baseline_used_percent"]),
                        0.0,
                    )
                    prior_increment = float(
                        progress.get("cumulative_account_increment_points", 0.0)
                    )
                    progress["cumulative_account_increment_points"] = increment
                    progress["last_account_used_percent"] = quota["used_percent"]
                    if increment > prior_increment:
                        usage_rows.append(
                            _usage_row(
                                execution_id,
                                name,
                                quota,
                                "account_consumption_observed",
                                increment,
                                record["status"],
                            )
                        )
                    remaining = quota["remaining_percent"]
                    reserve = rule["minimum_remaining_points"] or 0.0
                    reason = None
                    if increment >= rule["stop_increment_points"]:
                        reason = f"{name}_budget_threshold"
                    if remaining <= reserve + rule["margin_points"]:
                        reason = reason or f"{name}_minimum_reserve"
                    if reason is not None:
                        record["status"] = "STOPPING"
                        record["stop_reason"] = reason
                        record["interruption"] = _pending_interruption(now)
                        record["history"].append(
                            {"timestamp": now, "event": "budget_threshold_reached", "window": name}
                        )
                        affected.append((execution_id, reason))
                        break
                state["executions"][execution_id] = record
            return state

        self.store.update(mutate)
        for execution_id, reason in affected:
            self._schedule_stop(execution_id, reason)
        self._append_usage_rows(usage_rows)
        for execution_id, reason in affected:
            self._append_usage_rows(
                [
                    _usage_row(
                        execution_id,
                        name,
                        snapshot["windows"][name],
                        "budget_threshold_reached",
                        self.execution(execution_id)["window_progress"][name][
                            "cumulative_account_increment_points"
                        ],
                        "STOPPING",
                    )
                    for name in WINDOWS.values()
                ]
            )

    async def _request_stop_for_all(self, reason: str) -> None:
        for execution_id in self._execution_ids():
            self._close_admission(execution_id, reason)

    def _schedule_stop(self, execution_id: str, reason: str) -> None:
        existing = self._stop_tasks.get(execution_id)
        if existing is not None and not existing.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._stop_execution(execution_id, reason))
        self._stop_tasks[execution_id] = task

    def _schedule_emergency_stop(self, execution_id: str, reason: str) -> None:
        existing = self._stop_tasks.get(execution_id)
        if existing is not None and not existing.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._emergency_stop_execution(execution_id, reason))
        self._stop_tasks[execution_id] = task

    async def _stop_execution(self, execution_id: str, reason: str) -> dict[str, Any]:
        lock = self._stop_locks.setdefault(execution_id, asyncio.Lock())
        async with lock:
            try:
                record = self.store.read()["executions"].get(execution_id)
            except StorageError:
                return await self._emergency_stop_execution(execution_id, reason)
            if (
                isinstance(record, dict)
                and record.get("status") == "PAUSED"
                and record.get("interruption", {}).get("confirmed") is True
            ):
                return _public_execution(record)
            return await self._stop_execution_once(execution_id, reason)

    async def _stop_execution_once(
        self, execution_id: str, reason: str
    ) -> dict[str, Any]:
        _validate_identity(execution_id, "execution")
        self._runtime_blocked_executions.add(execution_id)
        blocker = getattr(self.app_server, "block_execution_starts", None)
        if callable(blocker):
            blocker(execution_id, reason)
        now = _now_iso()

        def stop_admission(state: dict[str, Any]) -> dict[str, Any]:
            record = state["executions"].get(execution_id)
            if not isinstance(record, dict):
                raise BudgetPolicyError("execution budget was not found")
            if record["status"] not in {"BLOCKED", "PAUSED", "INTERRUPTION_UNCONFIRMED"}:
                record["status"] = "STOPPING"
                record["stop_reason"] = _safe_reason(reason)
                record["interruption"] = {"confirmed": False, "outcomes": [], "updated_at": now}
                record["history"].append(
                    {
                        "timestamp": now,
                        "event": "stop_admission_closed",
                        "reason": record["stop_reason"],
                    }
                )
                state["executions"][execution_id] = record
            return state

        try:
            record = self.store.update(stop_admission)["executions"][execution_id]
        except StorageError:
            return await self._emergency_stop_execution(execution_id, reason)
        runtime_sessions_fn = getattr(self.app_server, "managed_sessions_for_execution", None)
        runtime_sessions = (
            tuple(runtime_sessions_fn(execution_id)) if callable(runtime_sessions_fn) else ()
        )
        known_sessions = record.get("sessions", {})
        runtime_by_thread = {session.thread_id: session for session in runtime_sessions}
        outcomes: list[dict[str, Any]] = []
        unresolved = False
        if any(
            thread_id not in runtime_by_thread
            for thread_id, item in known_sessions.items()
            if _session_may_be_active(item)
        ):
            unresolved = True
            outcomes.append({"status": "ownership_unavailable", "confirmed": False})
        for session in runtime_sessions:
            if session.native_delegation_violation:
                self.record_violation(
                    execution_id,
                    "unmanaged_child_session_observed",
                    session.thread_id,
                    schedule_stop=False,
                )
                unresolved = True
                outcomes.append(
                    {
                        "thread_id": session.thread_id,
                        "status": "unmanaged_child_observed",
                        "confirmed": False,
                    }
                )
            try:
                start_deadline = asyncio.get_running_loop().time() + 10.0
                while session.starting_turn and asyncio.get_running_loop().time() < start_deadline:
                    await asyncio.sleep(0.05)
                if session.starting_turn:
                    unresolved = True
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "turn_start_still_pending",
                            "confirmed": False,
                        }
                    )
                    continue
                if session.start_uncertain or not session.event_continuity_valid:
                    await self.app_server.reconcile_session(session.thread_id)
                if session.start_uncertain:
                    unresolved = True
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "start_ambiguous",
                            "confirmed": False,
                        }
                    )
                    continue
                active = [item for item in session.turns.values() if item.status == "inProgress"]
                for turn in active:
                    result = await self.app_server.interrupt_turn(
                        session.thread_id, turn.turn_id, timeout=10.0
                    )
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "turn_id": turn.turn_id,
                            "interrupt_request_accepted": bool(
                                result.get("interrupt_request_accepted")
                            ),
                            "status": "interrupted"
                            if result.get("confirmed")
                            else "interruption_unconfirmed",
                            "confirmed": bool(result.get("confirmed")),
                        }
                    )
                    terminal_observed = (
                        result.get("terminal_event_seen") is True
                        and result.get("terminal_status") in {"completed", "interrupted", "failed"}
                        and result.get("target_turn_not_active") is True
                    )
                    if not result.get("confirmed") and not terminal_observed:
                        unresolved = True
                if (
                    session.starting_turn
                    or session.start_uncertain
                    or session.active_turn_id is not None
                ):
                    unresolved = True
            except Exception:
                unresolved = True
                outcomes.append(
                    {
                        "thread_id": session.thread_id,
                        "status": "reconciliation_failed",
                        "confirmed": False,
                    }
                )
        self._reconcile_persisted_session_state(execution_id, runtime_sessions)
        state_name = "INTERRUPTION_UNCONFIRMED" if unresolved else "PAUSED"
        if record.get("status") == "BLOCKED":
            state_name = "BLOCKED"
        finished_at = _now_iso()

        def finish(state: dict[str, Any]) -> dict[str, Any]:
            current = state["executions"].get(execution_id)
            if isinstance(current, dict):
                final_state = "BLOCKED" if current.get("violations") else state_name
                current["status"] = final_state
                current["interruption"] = {
                    "confirmed": not unresolved and final_state == "PAUSED",
                    "outcomes": outcomes,
                    "updated_at": finished_at,
                }
                current["history"].append(
                    {"timestamp": finished_at, "event": "stop_result", "status": final_state}
                )
                state["executions"][execution_id] = current
            return state

        result = self.store.update(finish)["executions"][execution_id]
        return _public_execution(result)

    async def _emergency_stop_execution(
        self, execution_id: str, reason: str
    ) -> dict[str, Any]:
        """Best-effort interrupt when durable stop state cannot be written."""
        self._runtime_blocked_executions.add(execution_id)
        blocker = getattr(self.app_server, "block_execution_starts", None)
        if callable(blocker):
            blocker(execution_id, reason)
        getter = getattr(self.app_server, "managed_sessions_for_execution", None)
        sessions = tuple(getter(execution_id)) if callable(getter) else ()
        outcomes: list[dict[str, Any]] = []
        for session in sessions:
            try:
                deadline = asyncio.get_running_loop().time() + 10.0
                while session.starting_turn and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.05)
                if session.starting_turn:
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "turn_start_still_pending",
                            "confirmed": False,
                        }
                    )
                    continue
                if session.start_uncertain or not session.event_continuity_valid:
                    await self.app_server.reconcile_session(session.thread_id)
                for turn in tuple(session.turns.values()):
                    if turn.status != "inProgress":
                        continue
                    result = await self.app_server.interrupt_turn(
                        session.thread_id, turn.turn_id, timeout=10.0
                    )
                    confirmed = bool(result.get("confirmed"))
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "turn_id": turn.turn_id,
                            "status": "interrupted" if confirmed else "interruption_unconfirmed",
                            "confirmed": confirmed,
                        }
                    )
            except Exception:
                outcomes.append(
                    {
                        "thread_id": session.thread_id,
                        "status": "reconciliation_failed",
                        "confirmed": False,
                    }
                )
        result = {
            "execution_id": execution_id,
            "status": "INTERRUPTION_UNCONFIRMED",
            "stop_reason": "quota_state_persistence_failed",
            "interruption": {
                "confirmed": False,
                "outcomes": outcomes,
                "updated_at": _now_iso(),
            },
        }
        self._last_error = "quota_state_persistence_failed"
        self._emergency_stop_results[execution_id] = result
        return _public_execution(result)

    def _reconcile_persisted_session_state(
        self, execution_id: str, runtime_sessions: tuple[Any, ...]
    ) -> None:
        now = _now_iso()

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            record = state["executions"].get(execution_id)
            if not isinstance(record, dict):
                return state
            for session in runtime_sessions:
                saved = record["sessions"].get(session.thread_id)
                if not isinstance(saved, dict):
                    continue
                for turn in session.turns.values():
                    client_id = turn.client_user_message_id
                    previous = saved["turns"].get(client_id, {})
                    saved["turns"][client_id] = {
                        "client_message_id": client_id,
                        "turn_id": turn.turn_id,
                        "effort_requested": turn.requested_effort,
                        "status": turn.status,
                        "terminal_event_seen": turn.terminal_event_seen,
                        "updated_at": now,
                        "previous_status": previous.get("status")
                        if previous.get("status") != turn.status
                        else None,
                    }
                if session.start_uncertain:
                    saved["start_uncertain"] = True
                saved["reconciled_at"] = now
                record["sessions"][session.thread_id] = saved
            state["executions"][execution_id] = record
            return state

        self.store.update(mutate)

    def _mark_unavailable(self, reason: str) -> None:
        self._event_continuity_valid = False
        self._last_error = _safe_reason(reason)
        try:
            self.store.update(lambda state: _set_continuity(state, False))
        except StorageError:
            # A failed durable write must not prevent runtime admission from
            # closing or a best-effort interruption from being scheduled.
            self._last_error = "quota_state_persistence_failed"
            self._close_all_admission("quota_state_persistence_failed")

    def _recover_uncertain_executions(self) -> None:
        now = _now_iso()

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            for record in state["executions"].values():
                if record.get("status") in {"RUNNING", "STOPPING", "INTERRUPTION_UNCONFIRMED"}:
                    record["status"] = "INTERRUPTION_UNCONFIRMED"
                    record["stop_reason"] = "process_restart_ownership_unconfirmed"
                    record["interruption"] = {
                        "confirmed": False,
                        "outcomes": [
                            {"status": "prior_process_ownership_unconfirmed", "confirmed": False}
                        ],
                        "updated_at": now,
                    }
                    record["history"].append(
                        {"timestamp": now, "event": "restart_requires_reconciliation"}
                    )
            return state

        self.store.update(mutate)

    def _append_usage_rows(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        self.usage_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = self.usage_path.with_name(".usage.csv.lock")
        try:
            lock_fd = os.open(
                lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600
            )
            with self._csv_thread_lock:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                try:
                    flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
                    fd = os.open(self.usage_path, flags, 0o600)
                    try:
                        info = os.fstat(fd)
                        if (
                            not stat.S_ISREG(info.st_mode)
                            or info.st_uid != os.getuid()
                            or info.st_size > MAX_USAGE_CSV_BYTES
                        ):
                            raise StorageError("Usage history file is invalid or exceeds its limit")
                        if info.st_mode & 0o077:
                            os.fchmod(fd, 0o600)
                        content = io.StringIO(newline="")
                        writer = csv.writer(content, lineterminator="\n")
                        if info.st_size == 0:
                            writer.writerow(USAGE_HEADER)
                        for row in rows:
                            writer.writerow([row.get(key, "") for key in USAGE_HEADER])
                        encoded = content.getvalue().encode("utf-8")
                        if info.st_size + len(encoded) > MAX_USAGE_CSV_BYTES:
                            raise StorageError("Usage history reached its 5 MiB retention limit")
                        offset = 0
                        while offset < len(encoded):
                            written = os.write(fd, encoded[offset:])
                            if written <= 0:
                                raise StorageError("Usage history append was incomplete")
                            offset += written
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                finally:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                    os.close(lock_fd)
        except OSError as exc:
            raise StorageError("Unable to append local quota usage history") from exc

    def _can_consume_events(self) -> bool:
        return callable(getattr(self.app_server, "next_event", None)) and hasattr(
            self.app_server, "_global_events"
        )


def _persist_snapshot(
    state: dict[str, Any], snapshot: dict[str, Any], *, continuity_valid: bool
) -> dict[str, Any]:
    state["snapshot"] = snapshot
    state["snapshot_continuity_valid"] = continuity_valid
    return state


def _set_continuity(state: dict[str, Any], value: bool) -> dict[str, Any]:
    state["snapshot_continuity_valid"] = value
    return state


def _set_execution_status(
    state: dict[str, Any], execution_id: str, status: str, reason: str
) -> dict[str, Any]:
    record = state["executions"].get(execution_id)
    if isinstance(record, dict):
        record["status"] = status
        record["stop_reason"] = reason
        state["executions"][execution_id] = record
    return state


def _pending_interruption(timestamp: str) -> dict[str, Any]:
    return {"confirmed": False, "outcomes": [], "updated_at": timestamp}


def _add_proposal(state: dict[str, Any], proposal: dict[str, Any]) -> dict[str, Any]:
    state["proposals"][proposal["proposal_id"]] = proposal
    return state


def _current_authorization(record: Mapping[str, Any]) -> dict[str, Any]:
    authorization_id = record.get("current_authorization_id")
    for item in reversed(record.get("authorizations", [])):
        if item.get("authorization_id") == authorization_id:
            return item
    raise BudgetPolicyError("current budget authorization is unavailable")


def _usage_row(
    execution_id: str,
    window_name: str,
    window: Mapping[str, Any],
    event: str,
    increment: float | int | None,
    state: str,
) -> dict[str, Any]:
    return {
        "timestamp": _now_iso(),
        "execution_id": execution_id,
        "bucket": "codex",
        "window": window_name,
        "used_percent": window.get("used_percent", ""),
        "reset_at": window.get("resets_at", ""),
        "event": event,
        "account_increment_observed": "" if increment is None else increment,
        "state": state,
    }


def _validate_identity(value: Any, label: str) -> None:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise BudgetPolicyError(f"{label} identifier is invalid")


def _digest(value: Mapping[str, Any]) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def _safe_quota_error(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "quota_read_timeout"
    if isinstance(exc, QuotaDataError):
        return "quota_snapshot_invalid"
    return "quota_read_unavailable"


def _safe_reason(reason: str) -> str:
    allowed = {
        "five_hours_budget_threshold",
        "weekly_budget_threshold",
        "five_hours_minimum_reserve",
        "weekly_minimum_reserve",
        "five_hours_window_reset_unreconciled",
        "weekly_window_reset_unreconciled",
        "quota_read_unavailable",
        "quota_event_stream_unavailable",
        "quota_event_continuity_lost",
        "codex_disconnected",
        "quota_window_unavailable",
        "quota_exhausted",
        "model_unavailable",
        "effort_unavailable",
        "policy_violation",
        "manual_pause",
        "process_restart_ownership_unconfirmed",
        "ordinary_usage_not_authorized",
        "budget_threshold",
        "quota_read_timeout",
        "quota_snapshot_invalid",
        "quota_snapshot_stale",
        "quota_snapshot_unavailable",
        "unmanaged_child_session_observed",
        "turn_start_persistence_failed",
        "execution_session_registration_failed",
        "runtime_policy_revalidation_failed",
        "quota_state_persistence_failed",
    }
    return reason if reason in allowed else "managed_stop_requested"


def _unavailable_reason(snapshot: Any, fresh: bool) -> str:
    if not fresh:
        return "quota_snapshot_stale"
    if not isinstance(snapshot, dict):
        return "quota_snapshot_unavailable"
    if snapshot.get("ordinary_usage_allowed") is not True:
        return "ordinary_usage_not_authorized"
    return "codex_disconnected"


def _session_may_be_active(session_record: Any) -> bool:
    if not isinstance(session_record, dict):
        return True
    return any(
        isinstance(turn, dict)
        and turn.get("status") in {"start_pending", "ambiguous", "inProgress"}
        for turn in session_record.get("turns", {}).values()
    )


def _public_execution(record: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(record))


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()
