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
from copy import deepcopy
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
    "CLOSED",
}
STATE_SCHEMA_VERSION = 2
AUTH_TRACKING_STATES = {
    "AUTHORIZED",
    "ACTIVE",
    "STOPPING",
    "FINAL",
    "INCOMPLETE",
    "SUPERSEDED",
    "LEGACY_UNAVAILABLE",
}
BALANCE_PHASES = {"NOT_STARTED", "MONITORING", "STOPPING", "FINAL", "INCOMPLETE"}
BALANCE_FRESHNESS = {
    "not_requested",
    "fresh",
    "incomplete",
    "stale",
    "legacy_unavailable",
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
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Normalize a full 0.175.0 rate-limit read without filling unknown values."""
    if source not in {"read", "event"}:
        raise ValueError("unsupported quota snapshot source")
    when = observed_at or datetime.now(UTC)
    if when.tzinfo is None:
        raise ValueError("quota sample timestamp must include a timezone")
    accepted_now = int(time.time()) if now_epoch is None else now_epoch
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
        now_epoch=accepted_now,
    )


def merge_rate_limit_event(
    current: Mapping[str, Any],
    params: Mapping[str, Any],
    *,
    observed_at: datetime | None = None,
    now_epoch: int | None = None,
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
    when = observed_at or datetime.now(UTC)
    if when.tzinfo is None:
        raise ValueError("quota event timestamp must include a timezone")
    accepted_now = int(time.time()) if now_epoch is None else now_epoch
    for key in ("primary", "secondary"):
        raw = snapshot.get(key)
        if raw is None:
            continue
        if not isinstance(raw, Mapping):
            raise QuotaDataError("quota event contains an invalid window")
        normalized = _normalize_window(
            raw,
            now_epoch=accepted_now,
            observed_at=when.astimezone(UTC).isoformat(),
        )
        duration = normalized["window_duration_minutes"]
        if duration in seen:
            raise QuotaDataError("quota event contains duplicate windows")
        seen.add(duration)
        name = WINDOWS[duration]
        previous = merged.get(name)
        if (
            isinstance(previous, Mapping)
            and previous.get("reset_epoch") == normalized["reset_epoch"]
            and normalized["used_percent"] < previous.get("used_percent", 0)
        ):
            # A delayed or rolling-window decrease cannot safely replace the
            # latest observation. Keep the higher sample until a full read
            # reconciles the account; cumulative budget progress is never refunded.
            continue
        if isinstance(previous, Mapping) and all(
            previous.get(key) == normalized.get(key)
            for key in (
                "used_percent",
                "remaining_percent",
                "window_duration_minutes",
                "resets_at",
                "reset_epoch",
            )
        ):
            # A duplicate event is not a new observation and cannot renew freshness.
            normalized["observed_at"] = previous.get("observed_at")
        merged[name] = normalized
    if not seen:
        raise QuotaDataError("quota event does not contain a complete window observation")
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
    now_epoch: int,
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
        window = _normalize_window(
            raw, now_epoch=now_epoch, observed_at=observed_at.astimezone(UTC).isoformat()
        )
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


def _normalize_window(
    raw: Mapping[str, Any], *, now_epoch: int, observed_at: str
) -> dict[str, Any]:
    duration = raw.get("windowDurationMins")
    used = raw.get("usedPercent")
    reset = raw.get("resetsAt")
    if isinstance(duration, bool) or not isinstance(duration, int) or duration not in WINDOWS:
        raise QuotaDataError("quota window duration is missing or unsupported")
    if isinstance(used, bool) or not isinstance(used, int) or not 0 <= used <= 100:
        raise QuotaDataError("quota percentage is missing or outside 0..100")
    if isinstance(reset, bool) or not isinstance(reset, int) or reset <= now_epoch:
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
        "observed_at": observed_at,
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
    if not isinstance(value, dict):
        raise ValueError("unsupported quota state schema")
    if value.get("schema_version") == 1:
        value = _migrate_state_v1_to_v2(value)
    if value.get("schema_version") != STATE_SCHEMA_VERSION:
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
            "balance",
            "stop_causes",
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
            or not isinstance(record.get("stop_causes"), list)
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
                "tracking",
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
            _validate_authorization_tracking(authorization.get("tracking"))
        _validate_window_progress(record.get("window_progress"))
        _validate_execution_sessions(record["sessions"])
        _validate_interruption(record["interruption"])
        _validate_execution_history(record["history"])
        _validate_violations(record["violations"])
        _validate_balance(record["balance"])
        _validate_stop_causes(record["stop_causes"])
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
            "observed_at",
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
        _validate_timestamp(window["observed_at"])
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
            if (
                not isinstance(client_id, str)
                or not isinstance(turn, dict)
                or set(turn)
                - {
                    "client_message_id",
                    "turn_id",
                    "effort_requested",
                    "status",
                    "updated_at",
                    "terminal_event_seen",
                    "previous_status",
                }
            ):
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


def _validate_authorization_tracking(tracking: Any) -> None:
    expected = {
        "state",
        "latest_progress",
        "stop_requested_at",
        "stop_progress",
        "finalized_at",
        "final_balance_freshness",
        "final_snapshot",
        "replacement",
        "reset_changes",
        "observed_excess_points",
        "stop_reason",
        "stop_cycles",
    }
    if not isinstance(tracking, dict) or set(tracking) != expected:
        raise ValueError("authorization tracking is invalid")
    if tracking["state"] not in AUTH_TRACKING_STATES:
        raise ValueError("authorization tracking state is invalid")
    for key in ("latest_progress", "stop_progress"):
        if tracking[key] is not None:
            _validate_window_progress(tracking[key])
    for key in ("stop_requested_at", "finalized_at"):
        if tracking[key] is not None:
            _validate_timestamp(tracking[key])
    if tracking["final_balance_freshness"] not in BALANCE_FRESHNESS:
        raise ValueError("authorization final balance freshness is invalid")
    if tracking["final_snapshot"] is not None:
        _validate_snapshot(tracking["final_snapshot"])
    replacement = tracking["replacement"]
    if replacement is not None:
        if not isinstance(replacement, dict) or set(replacement) != {
            "authorization_id",
            "timestamp",
            "reason",
        }:
            raise ValueError("authorization replacement record is invalid")
        if not isinstance(replacement["authorization_id"], str) or not re.fullmatch(
            r"[0-9a-f-]{36}", replacement["authorization_id"]
        ):
            raise ValueError("replacement authorization identity is invalid")
        _validate_timestamp(replacement["timestamp"])
        if not isinstance(replacement["reason"], str):
            raise ValueError("authorization replacement reason is invalid")
    changes = tracking["reset_changes"]
    if not isinstance(changes, list):
        raise ValueError("authorization reset history is invalid")
    for item in changes:
        if not isinstance(item, dict) or set(item) != {
            "timestamp",
            "window",
            "old_resets_at",
            "new_resets_at",
        }:
            raise ValueError("authorization reset entry is invalid")
        _validate_timestamp(item["timestamp"])
        if item["window"] not in WINDOWS.values():
            raise ValueError("authorization reset window is invalid")
        _validate_timestamp(item["old_resets_at"])
        _validate_timestamp(item["new_resets_at"])
    _validate_excess_points(tracking["observed_excess_points"])
    if tracking["stop_reason"] is not None and not isinstance(tracking["stop_reason"], str):
        raise ValueError("authorization stop reason is invalid")
    cycles = tracking["stop_cycles"]
    if not isinstance(cycles, list):
        raise ValueError("authorization stop cycle history is invalid")
    for cycle in cycles:
        if not isinstance(cycle, dict) or set(cycle) != {
            "stop_requested_at",
            "snapshot_at_stop",
            "snapshot_at_stop_freshness",
            "stop_progress",
            "finalized_at",
            "final_snapshot",
            "final_balance_freshness",
            "interruption_confirmed",
            "execution_status",
            "stop_reason",
            "observed_excess_points",
        }:
            raise ValueError("authorization stop cycle is invalid")
        for key in ("stop_requested_at", "finalized_at"):
            if cycle[key] is not None:
                _validate_timestamp(cycle[key])
        for key in ("snapshot_at_stop", "final_snapshot"):
            if cycle[key] is not None:
                _validate_snapshot(cycle[key])
        if cycle["stop_progress"] is not None:
            _validate_window_progress(cycle["stop_progress"])
        if cycle["snapshot_at_stop_freshness"] not in {
            "unknown",
            "fresh",
            "stale",
            "incomplete",
            "legacy_unavailable",
        }:
            raise ValueError("authorization stop snapshot freshness is invalid")
        if cycle["final_balance_freshness"] not in BALANCE_FRESHNESS:
            raise ValueError("authorization stop balance freshness is invalid")
        if not isinstance(cycle["interruption_confirmed"], bool):
            raise ValueError("authorization stop confirmation is invalid")
        if cycle["execution_status"] not in EXECUTION_STATES:
            raise ValueError("authorization stop execution state is invalid")
        if cycle["stop_reason"] is not None and not isinstance(cycle["stop_reason"], str):
            raise ValueError("authorization stop cycle reason is invalid")
        _validate_excess_points(cycle["observed_excess_points"])


def _validate_excess_points(excess: Any) -> None:
    if not isinstance(excess, dict) or set(excess) != set(WINDOWS.values()):
        raise ValueError("authorization excess balance is invalid")
    for value in excess.values():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
            or value > 100
        ):
            raise ValueError("authorization excess balance is outside range")


def _validate_balance(balance: Any) -> None:
    if not isinstance(balance, dict) or set(balance) != {
        "phase",
        "stop_requested_at",
        "snapshot_at_stop",
        "snapshot_at_stop_freshness",
        "final_snapshot",
        "final_observed_at",
        "final_freshness",
        "attribution_closed_at",
    }:
        raise ValueError("execution balance is invalid")
    if balance["phase"] not in BALANCE_PHASES:
        raise ValueError("execution balance phase is invalid")
    for key in ("stop_requested_at", "final_observed_at", "attribution_closed_at"):
        if balance[key] is not None:
            _validate_timestamp(balance[key])
    for key in ("snapshot_at_stop", "final_snapshot"):
        if balance[key] is not None:
            _validate_snapshot(balance[key])
    if balance["snapshot_at_stop_freshness"] not in {
        "unknown",
        "fresh",
        "stale",
        "incomplete",
        "legacy_unavailable",
    }:
        raise ValueError("execution stop snapshot freshness is invalid")
    if balance["final_freshness"] not in BALANCE_FRESHNESS:
        raise ValueError("execution final balance freshness is invalid")


def _validate_stop_causes(causes: Any) -> None:
    if not isinstance(causes, list):
        raise ValueError("execution stop causes are invalid")
    for item in causes:
        if not isinstance(item, dict) or set(item) != {"timestamp", "reason", "window"}:
            raise ValueError("execution stop cause is invalid")
        _validate_timestamp(item["timestamp"])
        if not isinstance(item["reason"], str):
            raise ValueError("execution stop cause reason is invalid")
        if item["window"] is not None and item["window"] not in WINDOWS.values():
            raise ValueError("execution stop cause window is invalid")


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
        "schema_version": STATE_SCHEMA_VERSION,
        "snapshot": None,
        "snapshot_continuity_valid": False,
        "proposals": {},
        "executions": {},
    }


def _new_balance(phase: str = "MONITORING") -> dict[str, Any]:
    return {
        "phase": phase,
        "stop_requested_at": None,
        "snapshot_at_stop": None,
        "snapshot_at_stop_freshness": "unknown",
        "final_snapshot": None,
        "final_observed_at": None,
        "final_freshness": "not_requested",
        "attribution_closed_at": None,
    }


def _new_authorization_tracking(
    *, state: str, progress: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "state": state,
        "latest_progress": deepcopy(progress),
        "stop_requested_at": None,
        "stop_progress": None,
        "finalized_at": None,
        "final_balance_freshness": "not_requested",
        "final_snapshot": None,
        "replacement": None,
        "reset_changes": [],
        "observed_excess_points": {name: 0.0 for name in WINDOWS.values()},
        "stop_reason": None,
        "stop_cycles": [],
    }


def _migrate_state_v1_to_v2(state: dict[str, Any]) -> dict[str, Any]:
    """Preserve old records and mark balances lost before v2 as unavailable."""
    if set(state) != {
        "schema_version",
        "snapshot",
        "snapshot_continuity_valid",
        "proposals",
        "executions",
    }:
        raise ValueError("unsupported version 1 quota state")
    snapshot = state.get("snapshot")
    if isinstance(snapshot, dict):
        observed_at = snapshot.get("observed_at")
        for window in snapshot.get("windows", {}).values():
            if isinstance(window, dict):
                window.setdefault("observed_at", observed_at)
    for record in state.get("executions", {}).values():
        status = record.get("status")
        current_id = record.get("current_authorization_id")
        progress = record.get("window_progress")
        record.setdefault("stop_causes", [])
        if "balance" not in record:
            if status in {"READY", "RUNNING"}:
                phase = "MONITORING"
            elif status == "STOPPING":
                phase = "STOPPING"
            else:
                phase = "INCOMPLETE"
            balance = _new_balance(phase)
            if phase in {"STOPPING", "INCOMPLETE"}:
                balance["final_freshness"] = "legacy_unavailable"
                balance["snapshot_at_stop_freshness"] = "unknown"
            record["balance"] = balance
        for authorization in record.get("authorizations", []):
            if "tracking" in authorization:
                continue
            is_current = authorization.get("authorization_id") == current_id
            if is_current and isinstance(progress, dict):
                tracking_state = (
                    "ACTIVE"
                    if status in {"READY", "RUNNING"}
                    else "STOPPING"
                    if status == "STOPPING"
                    else "LEGACY_UNAVAILABLE"
                )
                auth_progress = progress
            else:
                tracking_state = "LEGACY_UNAVAILABLE"
                auth_progress = None
            tracking = _new_authorization_tracking(state=tracking_state, progress=auth_progress)
            if tracking_state == "STOPPING":
                tracking["final_balance_freshness"] = "legacy_unavailable"
                tracking["stop_progress"] = deepcopy(auth_progress)
            elif tracking_state == "LEGACY_UNAVAILABLE":
                tracking["final_balance_freshness"] = "legacy_unavailable"
            authorization["tracking"] = tracking
    state["schema_version"] = STATE_SCHEMA_VERSION
    return state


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
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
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
        self.wall_clock = wall_clock
        self._runtime_snapshot: dict[str, Any] | None = None
        self._last_full_read_monotonic: float | None = None
        self._last_refresh_attempt_monotonic: float | None = None
        self._last_event_monotonic: float | None = None
        self._window_observed_monotonic: dict[str, float | None] = {
            name: None for name in WINDOWS.values()
        }
        self._ordinary_observed_monotonic: float | None = None
        self._event_continuity_valid = False
        self._last_error: str | None = None
        self._generation = 0
        self._full_snapshot_count = 0
        self._closed = False
        self._poll_task: asyncio.Task[None] | None = None
        self._event_task: asyncio.Task[None] | None = None
        self._stop_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._stop_locks: dict[str, asyncio.Lock] = {}
        self._runtime_blocked_executions: set[str] = set()
        self._emergency_stop_results: dict[str, dict[str, Any]] = {}
        self._async_lock = asyncio.Lock()
        self._full_read_lock = asyncio.Lock()
        self._status_refresh_lock = asyncio.Lock()
        self._csv_thread_lock = threading.Lock()
        self._read_generation = 0
        self._accepted_read_generation = 0
        self._accepted_read_started: float | None = None
        self.store.update(lambda state: state)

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
        async with self._full_read_lock:
            self._last_refresh_attempt_monotonic = self.clock()
            self._read_generation += 1
            generation = self._read_generation
            last_error: str | None = None
            for attempt in range(self.retries):
                try:
                    if not getattr(self.app_server, "connected", False):
                        raise TimeoutError("disconnected")
                    read_metadata = getattr(self.app_server, "read_quota_metadata", None)
                    if callable(read_metadata):
                        metadata = await asyncio.wait_for(
                            read_metadata(timeout=self.request_timeout),
                            timeout=self.request_timeout,
                        )
                        if not isinstance(metadata, tuple) or len(metadata) not in {3, 4}:
                            raise QuotaDataError("quota metadata read has an invalid envelope")
                        account, raw, read_started = metadata[:3]
                        accepted_generation = metadata[3] if len(metadata) == 4 else generation
                        if (
                            isinstance(read_started, bool)
                            or not isinstance(read_started, (int, float))
                            or not math.isfinite(read_started)
                            or isinstance(accepted_generation, bool)
                            or not isinstance(accepted_generation, int)
                            or accepted_generation < 1
                        ):
                            raise QuotaDataError("quota metadata ordering information is invalid")
                    else:
                        read_started = self.clock()
                        accepted_generation = generation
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
                    normalized = normalize_rate_limits(
                        raw,
                        source="read",
                        now_epoch=int(self.wall_clock().timestamp()),
                    )
                    accepted = await self._accept_full_snapshot(
                        normalized,
                        read_started=read_started,
                        generation=accepted_generation,
                    )
                    if not accepted:
                        return self.view()
                    return self.view()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    last_error = _safe_quota_error(exc)
                    if isinstance(exc, StorageError):
                        # A durable-state failure cannot be retried into an
                        # apparently healthy in-memory authorization.
                        last_error = "quota_state_persistence_failed"
                        break
                    if attempt + 1 < self.retries:
                        await asyncio.sleep(min(0.25 * (2**attempt), 1.0))
            self._mark_unavailable(last_error or "quota_read_failed")
            await self._request_stop_for_all(last_error or "quota_read_unavailable")
            return self.view()

    def view(self) -> dict[str, Any]:
        try:
            state = self.store.read()
        except StorageError:
            self._mark_unavailable("quota_state_persistence_failed")
            self._close_all_admission("quota_state_persistence_failed")
            state = {}
        snapshot = self._runtime_snapshot
        now_mono = self.clock()
        window_ages = {
            name: (now_mono - observed if observed is not None and now_mono >= observed else None)
            for name, observed in self._window_observed_monotonic.items()
        }
        ordinary_age = (
            now_mono - self._ordinary_observed_monotonic
            if self._ordinary_observed_monotonic is not None
            and now_mono >= self._ordinary_observed_monotonic
            else None
        )
        age = (
            now_mono - self._last_full_read_monotonic
            if self._last_full_read_monotonic is not None
            and now_mono >= self._last_full_read_monotonic
            else None
        )
        if snapshot is None:
            persisted = state.get("snapshot")
            snapshot = persisted if isinstance(persisted, dict) else None
        windows = snapshot.get("windows") if isinstance(snapshot, dict) else None
        connected = bool(getattr(self.app_server, "connected", False))
        now_epoch = int(self.wall_clock().timestamp())
        reset_valid = isinstance(windows, dict) and all(
            isinstance(windows.get(name), dict) and windows[name].get("reset_epoch", 0) > now_epoch
            for name in WINDOWS.values()
        )
        window_fresh = all(
            window_ages[name] is not None and 0 <= window_ages[name] <= self.freshness_limit
            for name in WINDOWS.values()
        )
        ordinary_fresh = ordinary_age is not None and 0 <= ordinary_age <= self.freshness_limit
        fresh = (
            snapshot is not None
            and window_fresh
            and ordinary_fresh
            and reset_valid
            and self._event_continuity_valid
        )
        if snapshot is not None and not reset_valid:
            self._last_error = "quota_reset_unreconciled"
            self._close_all_admission("quota_reset_unreconciled")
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
                "window_age_seconds": window_ages,
                "ordinary_usage_age_seconds": ordinary_age,
                "resets_valid": reset_valid,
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
        pause_usage_rows: list[dict[str, Any]] = []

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
            if existing is not None:
                if existing["status"] not in {"READY", "RUNNING", "PAUSED"}:
                    raise BudgetPolicyError(
                        "budget changes cannot clear a stop, policy block, or "
                        "uncertain interruption"
                    )
                if existing.get("violations"):
                    raise BudgetPolicyError("policy violations block budget modification")
                if existing["status"] == "PAUSED" and not existing["interruption"].get("confirmed"):
                    raise BudgetPolicyError("paused execution has no confirmed interruption")
            for name in WINDOWS.values():
                old_window = proposal["windows"][name]
                live_window = current["windows"][name]
                if old_window["baseline_resets_at"] != live_window["resets_at"]:
                    raise BudgetPolicyError("quota window reset changed; prepare a new proposal")
                if old_window["baseline_used_percent"] != live_window["used_percent"]:
                    raise BudgetPolicyError("quota baseline changed; prepare a new proposal")
            initial_progress = {
                name: {
                    "cumulative_account_increment_points": 0.0,
                    "last_account_used_percent": current["windows"][name]["used_percent"],
                    "resets_at": current["windows"][name]["resets_at"],
                }
                for name in WINDOWS.values()
            }
            authorization = {
                "authorization_id": authorization_id,
                "proposal_id": proposal_id,
                "digest": digest,
                "authorized_at": now,
                "execution_id": execution_id,
                "project_id": proposal["project_id"],
                "plan_hash": proposal.get("plan_hash"),
                "windows": proposal["windows"],
                "tracking": _new_authorization_tracking(
                    state=(
                        "AUTHORIZED"
                        if existing is not None and existing["status"] == "PAUSED"
                        else "ACTIVE"
                    ),
                    progress=initial_progress,
                ),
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
                    "balance": _new_balance(),
                    "stop_causes": [],
                }
            else:
                previous = _current_authorization(existing)
                previous_tracking = previous["tracking"]
                for name in WINDOWS.values():
                    old_reset = previous["windows"][name]["baseline_resets_at"]
                    new_reset = current["windows"][name]["resets_at"]
                    if old_reset != new_reset:
                        _record_reset_change(previous_tracking, name, old_reset, new_reset, now)
                _archive_stop_cycle(existing, previous)
                was_paused = existing["status"] == "PAUSED"
                if was_paused:
                    observed_rows, _ = _observe_paused_account_usage(
                        existing, previous, current, now
                    )
                    pause_usage_rows.extend(observed_rows)
                previous_tracking["latest_progress"] = deepcopy(existing["window_progress"])
                previous_tracking["state"] = "SUPERSEDED"
                if not was_paused:
                    previous_tracking["finalized_at"] = now
                    previous_tracking["final_snapshot"] = deepcopy(self._runtime_snapshot)
                    previous_tracking["final_balance_freshness"] = (
                        "fresh" if current["available"] else "incomplete"
                    )
                previous_tracking["replacement"] = {
                    "authorization_id": authorization_id,
                    "timestamp": now,
                    "reason": "manual_budget_reauthorization",
                }
                existing["current_authorization_id"] = authorization_id
                existing["balance"] = _new_balance(
                    "NOT_STARTED" if existing["status"] == "PAUSED" else "MONITORING"
                )
            existing["authorizations"].append(authorization)
            existing["window_progress"] = initial_progress
            existing["history"].append(
                {
                    "timestamp": now,
                    "event": "budget_reauthorized"
                    if len(existing["authorizations"]) > 1
                    else "budget_authorized",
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
                pause_usage_rows
                + [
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

    def usage_history(self, execution_id: str) -> list[dict[str, str]]:
        """Return only persisted usage observations owned by one execution."""
        _validate_identity(execution_id, "execution")
        try:
            fd = os.open(
                self.usage_path,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            )
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise StorageError("quota usage history could not be read safely") from exc
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_size > MAX_USAGE_CSV_BYTES
            ):
                raise StorageError("quota usage history is invalid")
            with os.fdopen(fd, "r", encoding="utf-8", newline="") as stream:
                fd = -1
                reader = csv.DictReader(stream)
                if tuple(reader.fieldnames or ()) != USAGE_HEADER:
                    raise StorageError("quota usage history schema is invalid")
                rows = [
                    {key: value or "" for key, value in row.items() if key in USAGE_HEADER}
                    for row in reader
                    if row.get("execution_id") == execution_id
                ]
                return rows[-2048:]
        except (OSError, UnicodeError, csv.Error) as exc:
            raise StorageError("quota usage history could not be parsed") from exc
        finally:
            if fd >= 0:
                os.close(fd)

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
        read_generation: int | None = None,
    ) -> None:
        """Synchronous final gate; no await occurs between it and JSON-RPC dispatch."""
        profile = getattr(session, "agent_profile", None)
        execution_id = getattr(profile, "execution_id", None)
        if not isinstance(execution_id, str):
            raise BudgetPolicyError("managed turn does not identify an authorized execution")
        if execution_id in self._runtime_blocked_executions:
            raise BudgetPolicyError("execution is blocked after a quota state failure")
        if self._snapshot_freshness() != "fresh":
            self._close_all_admission("quota_snapshot_stale")
            raise BudgetPolicyError("quota sample became stale before turn start")
        try:
            normalized = normalize_rate_limits(
                raw_limits,
                source="read",
                now_epoch=int(self.wall_clock().timestamp()),
            )
            self._accept_full_snapshot_sync(
                normalized, read_started=read_started, generation=read_generation
            )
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

    def before_turn_send(self, session: Any, effort: str, client_message_id: str) -> None:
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
        if self._snapshot_freshness() != "fresh":
            self._close_all_admission("quota_snapshot_stale")
            raise BudgetPolicyError("quota sample is stale at JSON-RPC dispatch")
        latest_event = getattr(self.app_server, "quota_event_received_monotonic", None)
        if isinstance(latest_event, (int, float)) and latest_event > self._last_full_read_monotonic:
            self._close_all_admission("quota_event_continuity_lost")
            raise BudgetPolicyError("a newer quota event must be reconciled before dispatch")
        if not self._event_continuity_valid or not getattr(self.app_server, "connected", False):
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

    async def close_execution(self, execution_id: str, reason: str) -> dict[str, Any]:
        """Permanently close budget admission after owned work is confirmed idle."""
        stopped = await self._stop_execution(execution_id, reason)
        if (
            stopped.get("status") != "PAUSED"
            or stopped.get("interruption", {}).get("confirmed") is not True
        ):
            return stopped
        now = _now_iso()

        def close(state: dict[str, Any]) -> dict[str, Any]:
            record = state["executions"].get(execution_id)
            if not isinstance(record, dict):
                raise BudgetPolicyError("execution budget was not found")
            if record.get("status") == "CLOSED":
                return state
            if (
                record.get("status") != "PAUSED"
                or record.get("interruption", {}).get("confirmed") is not True
                or record.get("violations")
            ):
                raise BudgetPolicyError("budget cannot close before interruption is confirmed")
            record["status"] = "CLOSED"
            record["history"].append(
                {"timestamp": now, "event": "execution_cancelled", "status": "CLOSED"}
            )
            state["executions"][execution_id] = record
            return state

        return _public_execution(self.store.update(close)["executions"][execution_id])

    async def resume(self, execution_id: str) -> dict[str, Any]:
        current = await self.status(refresh_if_stale=True)
        if not current["available"]:
            raise BudgetPolicyError("fresh authorized quota is required before resuming")
        now = _now_iso()
        resume_rows: list[dict[str, Any]] = []
        rejection_reason: str | None = None

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            nonlocal rejection_reason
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
            tracking = authorization["tracking"]
            _archive_stop_cycle(record, authorization)
            pause_rows, exhausted = _observe_paused_account_usage(
                record, authorization, current, now
            )
            resume_rows.extend(pause_rows)
            if exhausted:
                rejection_reason = "authorized budget has no remaining useful capacity"
            if rejection_reason is not None:
                tracking["latest_progress"] = deepcopy(record["window_progress"])
                state["executions"][execution_id] = record
                return state

            record["status"] = "READY"
            record["stop_reason"] = None
            record["balance"] = _new_balance("MONITORING")
            tracking.update(
                {
                    "state": "ACTIVE",
                    "stop_requested_at": None,
                    "stop_progress": None,
                    "finalized_at": None,
                    "final_balance_freshness": "not_requested",
                    "final_snapshot": None,
                    "stop_reason": None,
                }
            )
            record["history"].append({"timestamp": now, "event": "resume_authorized"})
            state["executions"][execution_id] = record
            return state

        record = self.store.update(mutate)["executions"][execution_id]
        try:
            self._append_usage_rows(resume_rows)
        except StorageError as exc:
            self._close_admission(execution_id, "quota_state_persistence_failed")
            raise BudgetPolicyError("pause consumption could not be durably recorded") from exc
        if rejection_reason is not None:
            raise BudgetPolicyError(rejection_reason)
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
            raise BudgetPolicyError("managed session policy no longer permits resumption") from exc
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

        should_schedule = False

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            nonlocal should_schedule
            record = state["executions"].get(execution_id)
            if isinstance(record, dict) and record.get("status") in {"READY", "RUNNING"}:
                should_schedule = True
                _record_stop_cause(
                    record,
                    reason,
                    now,
                    snapshot=self._runtime_snapshot,
                    freshness=self._snapshot_freshness(),
                )
                state["executions"][execution_id] = record
            elif isinstance(record, dict) and record.get("status") in {
                "STOPPING",
                "INTERRUPTION_UNCONFIRMED",
            }:
                should_schedule = not record.get("interruption", {}).get("confirmed", False)
            elif (
                isinstance(record, dict)
                and record.get("status") == "PAUSED"
                and reason == "quota_state_persistence_failed"
            ):
                record["status"] = "BLOCKED"
                record["stop_reason"] = reason
                record["violations"].append(
                    {"timestamp": now, "reason": "quota_state_persistence_failed"}
                )
                record["interruption"] = _pending_interruption(now)
                record["history"].append(
                    {"timestamp": now, "event": "policy_blocked", "reason": reason}
                )
                state["executions"][execution_id] = record
                should_schedule = True
            return state

        try:
            self.store.update(mutate)
        except StorageError:
            self._last_error = "quota_state_persistence_failed"
            self._schedule_emergency_stop(execution_id, reason)
        else:
            if should_schedule:
                self._schedule_stop(execution_id, reason)

    async def _accept_full_snapshot(
        self, snapshot: dict[str, Any], *, read_started: float, generation: int
    ) -> bool:
        async with self._async_lock:
            return self._accept_full_snapshot_sync(
                snapshot, read_started=read_started, generation=generation
            )

    def _accept_full_snapshot_sync(
        self,
        snapshot: dict[str, Any],
        *,
        read_started: float,
        generation: int | None = None,
    ) -> bool:
        latest_event = getattr(self.app_server, "quota_event_received_monotonic", None)
        if (
            self._last_event_monotonic is not None and self._last_event_monotonic > read_started
        ) or (isinstance(latest_event, (int, float)) and latest_event > read_started):
            # Do not let a full read hide an event that arrived while it was in flight.
            raise QuotaDataError("quota read is older than a received quota event")
        same_read_order = (
            generation is not None
            and generation > self._accepted_read_generation
            and (self._accepted_read_started is None or read_started >= self._accepted_read_started)
        )
        if generation is not None and not same_read_order:
            return False
        if generation is None and self._accepted_read_started is not None:
            if read_started < self._accepted_read_started:
                return False
            if read_started == self._accepted_read_started:
                if _same_quota_values(snapshot, self._runtime_snapshot):
                    return False
        observed = self.clock()
        previous = self._runtime_snapshot
        old_windows = previous.get("windows", {}) if isinstance(previous, dict) else {}
        for name in WINDOWS.values():
            window = snapshot["windows"][name]
            prior = old_windows.get(name) if isinstance(old_windows, dict) else None
            if prior != window:
                self._append_usage_rows(
                    [_usage_row("", name, window, "account_read", None, "OBSERVED")]
                )
        self.store.update(lambda state: _persist_snapshot(state, snapshot, continuity_valid=True))
        self._runtime_snapshot = snapshot
        self._last_full_read_monotonic = observed
        self._ordinary_observed_monotonic = observed
        for name in WINDOWS.values():
            self._window_observed_monotonic[name] = observed
        if generation is not None:
            self._accepted_read_generation = generation
        self._accepted_read_started = read_started
        self._event_continuity_valid = True
        self._last_error = None
        self._generation += 1
        self._full_snapshot_count += 1
        self._apply_snapshot_to_budgets(snapshot)
        return True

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
                    event_observed = (
                        float(received) if isinstance(received, (int, float)) else now_mono
                    )
                    if (
                        self._last_event_monotonic is not None
                        and event_observed < self._last_event_monotonic
                    ):
                        raise QuotaDataError("quota event stream is out of order")
                    event_wall = self.wall_clock()
                    merged = merge_rate_limit_event(
                        current,
                        params,
                        observed_at=event_wall,
                        now_epoch=int(event_wall.timestamp()),
                    )
                    self._runtime_snapshot = merged
                    self._last_event_monotonic = event_observed
                    snapshot = params.get("rateLimits")
                    if isinstance(snapshot, Mapping):
                        for key in ("primary", "secondary"):
                            raw_window = snapshot.get(key)
                            duration = (
                                raw_window.get("windowDurationMins")
                                if isinstance(raw_window, Mapping)
                                else None
                            )
                            if duration in WINDOWS:
                                name = WINDOWS[duration]
                                old_window = current.get("windows", {}).get(name)
                                new_window = merged["windows"].get(name)
                                if (
                                    isinstance(old_window, Mapping)
                                    and isinstance(new_window, Mapping)
                                    and old_window.get("observed_at")
                                    != new_window.get("observed_at")
                                ):
                                    self._window_observed_monotonic[name] = event_observed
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

    def _snapshot_freshness(self) -> str:
        if self._runtime_snapshot is None:
            return "incomplete"
        now_mono = self.clock()
        ages = [
            now_mono - value if value is not None and now_mono >= value else None
            for value in self._window_observed_monotonic.values()
        ]
        ordinary_age = (
            now_mono - self._ordinary_observed_monotonic
            if self._ordinary_observed_monotonic is not None
            and now_mono >= self._ordinary_observed_monotonic
            else None
        )
        snapshot = self._runtime_snapshot
        windows = snapshot.get("windows", {})
        now_epoch = int(self.wall_clock().timestamp())
        reset_valid = all(
            isinstance(windows.get(name), dict) and windows[name].get("reset_epoch", 0) > now_epoch
            for name in WINDOWS.values()
        )
        if (
            getattr(self.app_server, "connected", False)
            and self._event_continuity_valid
            and all(age is not None and 0 <= age <= self.freshness_limit for age in ages)
            and ordinary_age is not None
            and 0 <= ordinary_age <= self.freshness_limit
            and reset_valid
        ):
            return "fresh"
        return "stale"

    def _apply_snapshot_to_budgets(self, snapshot: Mapping[str, Any]) -> None:
        now = _now_iso()
        affected: list[tuple[str, str]] = []
        usage_rows: list[dict[str, Any]] = []
        stop_rows: list[dict[str, Any]] = []
        windows = snapshot.get("windows")
        windows = windows if isinstance(windows, Mapping) else {}

        def mutate(state: dict[str, Any]) -> dict[str, Any]:
            for execution_id, record in state["executions"].items():
                if record.get("status") not in {
                    "READY",
                    "RUNNING",
                    "STOPPING",
                    "INTERRUPTION_UNCONFIRMED",
                    "BLOCKED",
                }:
                    continue
                balance = record.get("balance", {})
                if balance.get("attribution_closed_at") is not None:
                    continue
                authorization = _current_authorization(record)
                tracking = authorization["tracking"]
                progress = record["window_progress"]
                had_admission = record["status"] in {"READY", "RUNNING"}
                stop_requested_before = balance.get("stop_requested_at")
                for duration, name in WINDOWS.items():
                    quota = windows.get(name)
                    rule = authorization["windows"].get(name)
                    previous = progress.get(name)
                    if (
                        not isinstance(quota, dict)
                        or not isinstance(rule, dict)
                        or not isinstance(previous, dict)
                        or quota.get("window_duration_minutes") != duration
                        or isinstance(quota.get("used_percent"), bool)
                        or not isinstance(quota.get("used_percent"), int)
                        or not 0 <= quota["used_percent"] <= 100
                        or isinstance(quota.get("reset_epoch"), bool)
                        or not isinstance(quota.get("reset_epoch"), int)
                    ):
                        if _record_stop_cause(
                            record,
                            "quota_window_unavailable",
                            now,
                            window=name,
                            snapshot=snapshot,
                            freshness=self._snapshot_freshness(),
                        ):
                            stop_rows.append(
                                _usage_row(
                                    execution_id,
                                    name,
                                    {},
                                    "quota_window_unavailable",
                                    None,
                                    record["status"],
                                )
                            )
                        continue
                    if quota["resets_at"] != rule["baseline_resets_at"]:
                        _record_reset_change(
                            tracking,
                            name,
                            rule["baseline_resets_at"],
                            quota["resets_at"],
                            now,
                        )
                        reason = f"{name}_window_reset_unreconciled"
                        if _record_stop_cause(
                            record,
                            reason,
                            now,
                            window=name,
                            snapshot=snapshot,
                            freshness=self._snapshot_freshness(),
                        ):
                            record["history"].append(
                                {"timestamp": now, "event": "window_reset_detected", "window": name}
                            )
                            stop_rows.append(
                                _usage_row(
                                    execution_id,
                                    name,
                                    quota,
                                    "window_reset_detected",
                                    None,
                                    record["status"],
                                )
                            )
                        continue
                    increment = max(
                        float(previous.get("cumulative_account_increment_points", 0.0)),
                        float(quota["used_percent"] - rule["baseline_used_percent"]),
                        0.0,
                    )
                    prior_increment = float(
                        previous.get("cumulative_account_increment_points", 0.0)
                    )
                    previous["cumulative_account_increment_points"] = increment
                    previous["last_account_used_percent"] = quota["used_percent"]
                    previous["resets_at"] = quota["resets_at"]
                    tracking["latest_progress"] = deepcopy(progress)
                    excess = max(0.0, increment - float(rule["authorized_points"]))
                    tracking["observed_excess_points"][name] = max(
                        float(tracking["observed_excess_points"][name]), excess
                    )
                    if increment > prior_increment:
                        event_name = (
                            "account_consumption_during_stop"
                            if record["status"]
                            in {
                                "STOPPING",
                                "INTERRUPTION_UNCONFIRMED",
                                "BLOCKED",
                            }
                            else "account_consumption_observed"
                        )
                        usage_rows.append(
                            _usage_row(
                                execution_id,
                                name,
                                quota,
                                event_name,
                                increment,
                                record["status"],
                            )
                        )
                    remaining = quota["remaining_percent"]
                    reserve = rule["minimum_remaining_points"] or 0.0
                    reason = None
                    if increment >= rule["stop_increment_points"]:
                        reason = f"{name}_budget_threshold"
                        if _record_stop_cause(
                            record,
                            reason,
                            now,
                            window=name,
                            snapshot=snapshot,
                            freshness=self._snapshot_freshness(),
                        ):
                            stop_rows.append(
                                _usage_row(
                                    execution_id,
                                    name,
                                    quota,
                                    "budget_stop_condition",
                                    increment,
                                    record["status"],
                                )
                            )
                    if remaining <= reserve + rule["margin_points"]:
                        reserve_reason = f"{name}_minimum_reserve"
                        if _record_stop_cause(
                            record,
                            reserve_reason,
                            now,
                            window=name,
                            snapshot=snapshot,
                            freshness=self._snapshot_freshness(),
                        ):
                            stop_rows.append(
                                _usage_row(
                                    execution_id,
                                    name,
                                    quota,
                                    "budget_stop_condition",
                                    increment,
                                    record["status"],
                                )
                            )
                        reason = reason or reserve_reason
                if snapshot.get("ordinary_usage_allowed") is not True:
                    if _record_stop_cause(
                        record,
                        "ordinary_usage_not_authorized",
                        now,
                        snapshot=snapshot,
                        freshness=self._snapshot_freshness(),
                    ):
                        stop_rows.append(
                            _usage_row(
                                execution_id,
                                "",
                                {},
                                "ordinary_usage_not_authorized",
                                None,
                                record["status"],
                            )
                        )
                if had_admission and record["status"] == "STOPPING":
                    if stop_requested_before is None:
                        # The first stop cause may have been found before the
                        # other window was processed. Store the observation's
                        # complete available progress only after both windows.
                        tracking["stop_progress"] = deepcopy(progress)
                    affected.append((execution_id, record["stop_reason"] or "budget_threshold"))
                state["executions"][execution_id] = record
            return state

        self.store.update(mutate)
        for execution_id, reason in affected:
            self._schedule_stop(execution_id, reason)
        self._append_usage_rows(usage_rows)
        self._append_usage_rows(stop_rows)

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
            if isinstance(record, dict) and (
                record.get("status") == "CLOSED"
                or (
                    record.get("status") == "PAUSED"
                    and record.get("interruption", {}).get("confirmed") is True
                )
            ):
                return _public_execution(record)
            return await self._stop_execution_once(execution_id, reason)

    async def _stop_execution_once(self, execution_id: str, reason: str) -> dict[str, Any]:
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
            if record["status"] not in {"PAUSED", "INTERRUPTION_UNCONFIRMED"}:
                _record_stop_cause(
                    record,
                    _safe_reason(reason),
                    now,
                    snapshot=self._runtime_snapshot,
                    freshness=self._snapshot_freshness(),
                )
                if record["status"] != "BLOCKED":
                    record["status"] = "STOPPING"
                    record["interruption"] = _pending_interruption(now)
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
        owned_sessions_idle = not any(
            thread_id not in runtime_by_thread for thread_id in known_sessions
        )
        if not owned_sessions_idle:
            unresolved = True
            outcomes.append({"status": "ownership_unavailable", "confirmed": False})
        for session in runtime_sessions:
            if session.native_delegation_violation:
                child_ids = tuple(getattr(session, "unmanaged_child_thread_ids", ()))
                for child_id in child_ids or (session.thread_id,):
                    self.record_violation(
                        execution_id,
                        "unmanaged_child_session_observed",
                        child_id,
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
                    owned_sessions_idle = False
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "turn_start_still_pending",
                            "confirmed": False,
                        }
                    )
                    continue
                # Reconcile every owned thread, even when local state says idle.
                # Absence of active_turn_id is not evidence that the server is idle.
                try:
                    status = await self.app_server.reconcile_session(session.thread_id)
                except Exception:
                    unresolved = True
                    owned_sessions_idle = False
                    # A locally owned, explicitly identified active turn is safe
                    # to request cancellation for, even when reconciliation is
                    # unavailable. The result remains unconfirmed.
                    for turn in tuple(session.turns.values()):
                        if turn.status != "inProgress":
                            continue
                        try:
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
                                    "status": "interruption_unconfirmed",
                                    "confirmed": False,
                                }
                            )
                        except Exception:
                            outcomes.append(
                                {
                                    "thread_id": session.thread_id,
                                    "turn_id": turn.turn_id,
                                    "status": "interrupt_transport_unavailable",
                                    "confirmed": False,
                                }
                            )
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "session_reconciliation_unavailable",
                            "confirmed": False,
                        }
                    )
                    continue
                if not isinstance(status, dict) or status.get("thread_id") != session.thread_id:
                    unresolved = True
                    owned_sessions_idle = False
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "session_status_unknown",
                            "confirmed": False,
                        }
                    )
                    continue
                if session.start_uncertain:
                    unresolved = True
                    owned_sessions_idle = False
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "start_ambiguous",
                            "confirmed": False,
                        }
                    )
                    continue
                reported_turns = status.get("turns")
                if not isinstance(reported_turns, list):
                    unresolved = True
                    owned_sessions_idle = False
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "turn_status_unknown",
                            "confirmed": False,
                        }
                    )
                    continue
                active_ids = {
                    item.get("turn_id")
                    for item in reported_turns
                    if isinstance(item, dict) and item.get("status") == "inProgress"
                }
                known_active = {
                    item.turn_id: item
                    for item in session.turns.values()
                    if item.status == "inProgress"
                }
                unknown_active = active_ids - set(known_active)
                thread_status = status.get("thread_status")
                thread_state = (
                    thread_status.get("type") if isinstance(thread_status, dict) else None
                )
                if unknown_active:
                    unresolved = True
                    owned_sessions_idle = False
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "active_turn_ownership_unknown",
                            "confirmed": False,
                        }
                    )
                active = [known_active[item] for item in active_ids if item in known_active]
                if thread_state == "active" and not active:
                    unresolved = True
                    owned_sessions_idle = False
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "active_session_without_owned_turn",
                            "confirmed": False,
                        }
                    )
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
                        owned_sessions_idle = False
                final_status = await self.app_server.reconcile_session(session.thread_id)
                final_thread = (
                    final_status.get("thread_status") if isinstance(final_status, dict) else None
                )
                final_state = final_thread.get("type") if isinstance(final_thread, dict) else None
                final_active = (
                    any(
                        isinstance(item, dict) and item.get("status") == "inProgress"
                        for item in final_status.get("turns", [])
                    )
                    if isinstance(final_status, dict)
                    else True
                )
                session_idle = (
                    isinstance(final_status, dict)
                    and final_status.get("thread_id") == session.thread_id
                    and final_state == "idle"
                    and not final_active
                    and not session.starting_turn
                    and not session.start_uncertain
                    and session.active_turn_id is None
                    and session.event_continuity_valid
                )
                if not session_idle:
                    unresolved = True
                    owned_sessions_idle = False
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "session_not_confirmed_idle",
                            "confirmed": False,
                        }
                    )
                else:
                    outcomes.append(
                        {
                            "thread_id": session.thread_id,
                            "status": "session_idle_confirmed",
                            "confirmed": True,
                        }
                    )
            except Exception:
                unresolved = True
                owned_sessions_idle = False
                outcomes.append(
                    {
                        "thread_id": session.thread_id,
                        "status": "reconciliation_failed",
                        "confirmed": False,
                    }
                )
        # A final account-wide read is bounded and metadata-only. Interruption
        # confirmation and quota-balance completeness remain separate facts.
        final_read_ok = False
        if getattr(self.app_server, "connected", False):
            try:
                full_snapshot_count = self._full_snapshot_count
                final_view = await self.refresh()
                final_read_ok = (
                    self._full_snapshot_count > full_snapshot_count
                    and final_view.get("freshness", {}).get("state") == "fresh"
                    and final_view.get("connected") is True
                )
            except Exception:
                final_read_ok = False
        try:
            self._reconcile_persisted_session_state(execution_id, runtime_sessions)
        except StorageError:
            self._last_error = "quota_state_persistence_failed"
            return await self._emergency_stop_execution(
                execution_id, "quota_state_persistence_failed"
            )
        state_name = "INTERRUPTION_UNCONFIRMED" if unresolved else "PAUSED"
        if record.get("status") == "BLOCKED":
            state_name = "BLOCKED"
        finished_at = _now_iso()
        final_snapshot = deepcopy(self._runtime_snapshot)
        freshness = "fresh" if final_read_ok else self._snapshot_freshness()
        if not final_read_ok:
            freshness = "incomplete"

        def finish(state: dict[str, Any]) -> dict[str, Any]:
            current = state["executions"].get(execution_id)
            if isinstance(current, dict):
                final_freshness = "incomplete" if current.get("violations") else freshness
                final_state = (
                    "BLOCKED"
                    if current.get("violations") or current.get("status") == "BLOCKED"
                    else state_name
                )
                current["status"] = final_state
                current["interruption"] = {
                    "confirmed": not unresolved and final_state == "PAUSED",
                    "outcomes": outcomes,
                    "updated_at": finished_at,
                }
                current["history"].append(
                    {"timestamp": finished_at, "event": "stop_result", "status": final_state}
                )
                balance = current["balance"]
                balance["final_snapshot"] = deepcopy(final_snapshot)
                balance["final_observed_at"] = (
                    final_snapshot.get("observed_at") if isinstance(final_snapshot, dict) else None
                )
                balance["final_freshness"] = final_freshness
                if owned_sessions_idle:
                    balance["phase"] = "FINAL" if final_freshness == "fresh" else "INCOMPLETE"
                    balance["attribution_closed_at"] = finished_at
                else:
                    balance["phase"] = "STOPPING"
                current["balance"] = balance
                authorization = _current_authorization(current)
                tracking = authorization["tracking"]
                tracking["latest_progress"] = deepcopy(current["window_progress"])
                if owned_sessions_idle:
                    tracking["state"] = "FINAL" if final_freshness == "fresh" else "INCOMPLETE"
                    tracking["finalized_at"] = finished_at
                    tracking["final_snapshot"] = deepcopy(final_snapshot)
                    tracking["final_balance_freshness"] = final_freshness
                state["executions"][execution_id] = current
            return state

        try:
            result = self.store.update(finish)["executions"][execution_id]
        except StorageError:
            self._last_error = "quota_state_persistence_failed"
            return await self._emergency_stop_execution(
                execution_id, "quota_state_persistence_failed"
            )
        return _public_execution(result)

    async def _emergency_stop_execution(self, execution_id: str, reason: str) -> dict[str, Any]:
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
                saved["start_uncertain"] = bool(session.start_uncertain)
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


def _record_stop_cause(
    record: dict[str, Any],
    reason: str,
    timestamp: str,
    *,
    window: str | None = None,
    snapshot: Mapping[str, Any] | None = None,
    freshness: str = "unknown",
) -> bool:
    cause = {"timestamp": timestamp, "reason": reason, "window": window}
    cycle_started = record["balance"].get("stop_requested_at")
    duplicate = cycle_started is not None and any(
        item.get("reason") == reason
        and item.get("window") == window
        and item.get("timestamp") >= cycle_started
        for item in record["stop_causes"]
    )
    if not duplicate:
        record["stop_causes"].append(cause)
        if record.get("stop_reason") is None:
            record["stop_reason"] = reason
        record["history"].append(
            {
                "timestamp": timestamp,
                "event": "stop_condition_observed",
                "reason": reason,
                "window": window,
            }
        )
    if record.get("status") in {"READY", "RUNNING"}:
        record["status"] = "STOPPING"
        record["stop_reason"] = record.get("stop_reason") or reason
        record["interruption"] = _pending_interruption(timestamp)
    balance = record["balance"]
    if balance.get("stop_requested_at") is None:
        balance["phase"] = "STOPPING"
        balance["stop_requested_at"] = timestamp
        balance["snapshot_at_stop_freshness"] = (
            freshness if freshness in {"fresh", "stale", "incomplete"} else "unknown"
        )
        try:
            if snapshot is not None:
                _validate_snapshot(snapshot)
                balance["snapshot_at_stop"] = deepcopy(dict(snapshot))
        except ValueError:
            balance["snapshot_at_stop"] = None
            balance["snapshot_at_stop_freshness"] = "incomplete"
        authorization = _current_authorization(record)
        tracking = authorization["tracking"]
        tracking["state"] = "STOPPING"
        tracking["stop_requested_at"] = timestamp
        tracking["stop_progress"] = deepcopy(record["window_progress"])
        tracking["stop_reason"] = record.get("stop_reason") or reason
    return not duplicate


def _record_reset_change(
    tracking: dict[str, Any],
    window: str,
    old_reset: str,
    new_reset: str,
    timestamp: str,
) -> None:
    if any(
        item["window"] == window
        and item["old_resets_at"] == old_reset
        and item["new_resets_at"] == new_reset
        for item in tracking["reset_changes"]
    ):
        return
    tracking["reset_changes"].append(
        {
            "timestamp": timestamp,
            "window": window,
            "old_resets_at": old_reset,
            "new_resets_at": new_reset,
        }
    )


def _append_pause_stop_cause(
    record: dict[str, Any],
    reason: str,
    timestamp: str,
    window: str,
    authorization: Mapping[str, Any],
) -> bool:
    """Record new account observations during a pause without reopening stop state."""
    balance = record["balance"]
    cycle_started = balance.get("stop_requested_at") or authorization.get("authorized_at")
    duplicate = cycle_started is not None and any(
        item.get("reason") == reason
        and item.get("window") == window
        and item.get("timestamp") >= cycle_started
        for item in record["stop_causes"]
    )
    if duplicate:
        return False
    record["stop_causes"].append({"timestamp": timestamp, "reason": reason, "window": window})
    record["history"].append(
        {
            "timestamp": timestamp,
            "event": "pause_condition_observed",
            "reason": reason,
            "window": window,
        }
    )
    return True


def _observe_paused_account_usage(
    record: dict[str, Any],
    authorization: dict[str, Any],
    snapshot: Mapping[str, Any],
    timestamp: str,
) -> tuple[list[dict[str, Any]], bool]:
    """Capture one reconciled account sample at the pause/resume boundary."""
    windows = snapshot.get("windows")
    if not isinstance(windows, Mapping):
        raise BudgetPolicyError("quota windows are unavailable while reconciling a pause")
    tracking = authorization["tracking"]
    rows: list[dict[str, Any]] = []
    blocked = False
    for name in WINDOWS.values():
        quota = windows.get(name)
        rule = authorization["windows"].get(name)
        progress = record["window_progress"].get(name)
        if (
            not isinstance(quota, Mapping)
            or not isinstance(rule, Mapping)
            or not isinstance(progress, dict)
        ):
            raise BudgetPolicyError("quota window is incomplete while reconciling a pause")
        if quota.get("resets_at") != rule.get("baseline_resets_at"):
            _record_reset_change(
                tracking,
                name,
                rule["baseline_resets_at"],
                quota["resets_at"],
                timestamp,
            )
            _append_pause_stop_cause(
                record,
                f"{name}_window_reset_unreconciled",
                timestamp,
                name,
                authorization,
            )
            blocked = True
            continue
        previous = float(progress["cumulative_account_increment_points"])
        increment = max(
            previous,
            float(quota["used_percent"] - rule["baseline_used_percent"]),
            0.0,
        )
        delta = max(0.0, increment - previous)
        progress["cumulative_account_increment_points"] = increment
        progress["last_account_used_percent"] = quota["used_percent"]
        progress["resets_at"] = quota["resets_at"]
        tracking["observed_excess_points"][name] = max(
            tracking["observed_excess_points"][name],
            max(0.0, increment - float(rule["authorized_points"])),
        )
        if delta:
            rows.append(
                _usage_row(
                    record["execution_id"],
                    name,
                    quota,
                    "account_consumption_during_pause",
                    delta,
                    "PAUSED",
                )
            )
        reserve = rule["minimum_remaining_points"] or 0.0
        if increment >= rule["stop_increment_points"]:
            reason = f"{name}_budget_threshold"
            _append_pause_stop_cause(record, reason, timestamp, name, authorization)
            blocked = True
        if quota["remaining_percent"] <= reserve + rule["margin_points"]:
            reason = f"{name}_minimum_reserve"
            _append_pause_stop_cause(record, reason, timestamp, name, authorization)
            blocked = True
    tracking["latest_progress"] = deepcopy(record["window_progress"])
    return rows, blocked


def _archive_stop_cycle(record: Mapping[str, Any], authorization: dict[str, Any]) -> None:
    balance = record.get("balance", {})
    tracking = authorization["tracking"]
    stopped_at = balance.get("stop_requested_at")
    if not isinstance(stopped_at, str):
        return
    if any(cycle.get("stop_requested_at") == stopped_at for cycle in tracking["stop_cycles"]):
        return
    tracking["stop_cycles"].append(
        {
            "stop_requested_at": stopped_at,
            "snapshot_at_stop": deepcopy(balance.get("snapshot_at_stop")),
            "snapshot_at_stop_freshness": balance.get("snapshot_at_stop_freshness", "unknown"),
            "stop_progress": deepcopy(tracking.get("stop_progress")),
            "finalized_at": tracking.get("finalized_at"),
            "final_snapshot": deepcopy(balance.get("final_snapshot")),
            "final_balance_freshness": balance.get("final_freshness", "incomplete"),
            "interruption_confirmed": record.get("interruption", {}).get("confirmed") is True,
            "execution_status": record.get("status"),
            "stop_reason": tracking.get("stop_reason") or record.get("stop_reason"),
            "observed_excess_points": deepcopy(tracking["observed_excess_points"]),
        }
    )


def _same_quota_values(candidate: Mapping[str, Any], current: Any) -> bool:
    if not isinstance(current, Mapping):
        return False
    if candidate.get("bucket") != current.get("bucket") or candidate.get(
        "ordinary_usage_allowed"
    ) != current.get("ordinary_usage_allowed"):
        return False
    candidate_windows = candidate.get("windows")
    current_windows = current.get("windows")
    if not isinstance(candidate_windows, Mapping) or not isinstance(current_windows, Mapping):
        return False
    return all(
        isinstance(candidate_windows.get(name), Mapping)
        and isinstance(current_windows.get(name), Mapping)
        and all(
            candidate_windows[name].get(field) == current_windows[name].get(field)
            for field in ("used_percent", "window_duration_minutes", "resets_at", "reset_epoch")
        )
        for name in WINDOWS.values()
    )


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
        "quota_reset_unreconciled",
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
    return session_record.get("start_uncertain") is True or any(
        isinstance(turn, dict)
        and turn.get("status") in {"start_pending", "ambiguous", "inProgress"}
        for turn in session_record.get("turns", {}).values()
    )


def _public_execution(record: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(record))


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()
