"""Best-effort local desktop notifications deduplicated against durable events."""

from __future__ import annotations

import asyncio
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_studio.storage import AtomicJsonStore


def _default_state() -> dict[str, Any]:
    return {"schema_version": 1, "attempted": []}


def _validate_state(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"schema_version", "attempted"}:
        raise ValueError("notification state keys are invalid")
    if value.get("schema_version") != 1 or not isinstance(value.get("attempted"), list):
        raise ValueError("notification state version or history is invalid")
    attempted: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in value["attempted"][-10000:]:
        if not isinstance(item, dict) or set(item) != {"event_id", "status", "timestamp"}:
            raise ValueError("notification record is invalid")
        event_id, status, timestamp = (
            item.get("event_id"),
            item.get("status"),
            item.get("timestamp"),
        )
        if not all(isinstance(part, str) and part for part in (event_id, status, timestamp)):
            raise ValueError("notification record fields are invalid")
        if event_id in seen:
            continue
        seen.add(event_id)
        attempted.append({"event_id": event_id, "status": status, "timestamp": timestamp})
    return {"schema_version": 1, "attempted": attempted}


class NotificationDispatcher:
    def __init__(self, path: Path, *, executable: str | None = None) -> None:
        self.store = AtomicJsonStore(
            path, default_factory=_default_state, validator=_validate_state
        )
        self.executable = executable or shutil.which("notify-send")

    async def run(
        self,
        executions: Any,
        settings: Any,
        quotas: Any = None,
        *,
        interval_seconds: float = 10.0,
    ) -> None:
        while True:
            try:
                for execution in executions.list():
                    enabled = bool(settings.get()["notifications_enabled"])
                    for event in executions.events_after(execution["execution_id"], 0):
                        notice = _notification_for(event)
                        if notice is not None:
                            await self._send_once(
                                f"{execution['execution_id']}:{event['sequence']}",
                                notice[0],
                                notice[1].format(
                                    project=_safe_text(execution.get("project_id", "Proyecto")),
                                    implementation=_safe_text(
                                        execution.get("plan", {}).get(
                                            "implementation_id", "Implementación"
                                        )
                                    ),
                                    branch=_safe_text(execution.get("branch", "—")),
                                    milestone=_safe_text(
                                        event.get("details", {}).get("milestone_id", "—")
                                    ),
                                    count=len(execution.get("completed_milestones", [])),
                                    state=_safe_text(event.get("state", "desconocido")),
                                ),
                                enabled=enabled,
                            )
                    if quotas is not None:
                        try:
                            budget = quotas.execution(execution["execution_id"])
                        except (KeyError, RuntimeError, ValueError):
                            continue
                        for item in _budget_notifications(
                            execution["execution_id"], budget
                        ):
                            notice = _notification_for(item["event"])
                            if notice is not None:
                                await self._send_once(
                                    item["event_id"],
                                    notice[0],
                                    notice[1].format(
                                        project=_safe_text(execution.get("project_id", "Proyecto")),
                                        implementation=_safe_text(
                                            execution.get("plan", {}).get(
                                                "implementation_id", "Implementación"
                                            )
                                        ),
                                        branch=_safe_text(execution.get("branch", "—")),
                                        milestone=_safe_text(
                                            execution.get("current_milestone", "—")
                                        ),
                                        count=len(execution.get("completed_milestones", [])),
                                        state=_safe_text(item["event"].get("state", "desconocido")),
                                    ),
                                    enabled=enabled,
                                )
            except OSError, RuntimeError, ValueError, KeyError:
                pass
            await asyncio.sleep(interval_seconds)

    async def _send_once(self, event_id: str, title: str, body: str, *, enabled: bool) -> None:
        current = self.store.read()
        if any(item["event_id"] == event_id for item in current["attempted"]):
            return
        status = "disabled" if not enabled else "unavailable"
        if enabled and self.executable:
            status = "failed"
        record = {
            "event_id": event_id,
            "status": status,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        self.store.update(
            lambda value: {**value, "attempted": [*value["attempted"], record][-10000:]}
        )
        if not enabled or not self.executable:
            return
        try:
            process = await asyncio.create_subprocess_exec(
                self.executable,
                "--app-name=Agent Studio",
                "--expire-time=10000",
                title[:160],
                body[:512],
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(process.wait(), timeout=2.0)
            except TimeoutError:
                process.kill()
                await process.wait()
                return
            if process.returncode == 0:
                self.store.update(lambda value: _set_notification_status(value, event_id, "sent"))
        except OSError, RuntimeError:
            return


def _set_notification_status(state: dict[str, Any], event_id: str, status: str) -> dict[str, Any]:
    for item in state["attempted"]:
        if item["event_id"] == event_id:
            item["status"] = status
    return state


def _notification_for(event: dict[str, Any]) -> tuple[str, str] | None:
    kind = event.get("event")
    state = event.get("state")
    details = event.get("details", {})
    if kind == "execution.completed":
        return (
            "Agent Studio — Implementación completada",
            "{project} · {implementation} · {count} hitos. Resultados disponibles en Historial.",
        )
    if kind == "execution.cancelled":
        return (
            "Agent Studio — Parada definitiva confirmada",
            "{project} · {implementation}. Trabajo conservado para revisión.",
        )
    if kind == "execution.interruption_unconfirmed":
        return (
            "Agent Studio — Interrupción no confirmada",
            "{project} · {implementation} · {milestone}. Requiere reconciliación.",
        )
    if kind in {"execution.blocked", "execution.failed"} or (
        kind == "execution.stopped" and state in {"BLOCKED", "FAILED"}
    ):
        return (
            "Agent Studio — Ejecución requiere intervención",
            "{project} · {implementation} · estado {state}.",
        )
    if kind in {"execution.pause_result", "quota.stop_result"} and isinstance(details, dict):
        reason = details.get("reason", "")
        if isinstance(reason, str) and ("budget" in reason or "quota" in reason):
            if details.get("confirmed") is True:
                return (
                    "Agent Studio — Presupuesto alcanzado",
                    "{project} · {implementation} · {milestone} · interrupción confirmada.",
                )
            return (
                "Agent Studio — Interrupción no confirmada",
                "{project} · {implementation} · {milestone} · estado {state}.",
            )
    return None


def _budget_notifications(
    execution_id: str, budget: dict[str, Any]
) -> list[dict[str, Any]]:
    history = budget.get("history") if isinstance(budget, dict) else None
    if not isinstance(history, list):
        return []
    triggers = [
        item
        for item in history
        if isinstance(item, dict)
        and item.get("event") == "stop_condition_observed"
        and isinstance(item.get("timestamp"), str)
    ]
    stops = [
        item
        for item in history
        if isinstance(item, dict)
        and item.get("event") == "stop_result"
        and isinstance(item.get("timestamp"), str)
    ]
    results: list[dict[str, Any]] = []
    used_stops: set[str] = set()
    for trigger in triggers:
        stop = next(
            (
                candidate
                for candidate in stops
                if candidate["timestamp"] >= trigger["timestamp"]
                and candidate["timestamp"] not in used_stops
            ),
            None,
        )
        if stop is None:
            continue
        used_stops.add(stop["timestamp"])
        reason = trigger.get("reason")
        if not isinstance(reason, str) or not any(
            token in reason.lower() for token in ("budget", "quota")
        ):
            reason = f"quota_{trigger.get('window', 'window')}_threshold"
        status = stop.get("status")
        results.append(
            {
                "event_id": f"{execution_id}:budget-stop:{stop['timestamp']}",
                "event": {
                    "event": "quota.stop_result",
                    "state": status,
                    "details": {
                        "reason": reason,
                        "confirmed": status == "PAUSED",
                        "quota_status": status,
                    },
                },
            }
        )
    return results


def _safe_text(value: Any) -> str:
    text = str(value).replace("\n", " ").replace("\r", " ").replace("\x00", "")
    return text[:160]
