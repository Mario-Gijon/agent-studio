from __future__ import annotations

import asyncio
import json
from pathlib import Path

from agent_studio.notifications import (
    NotificationDispatcher,
    _budget_notifications,
    _notification_for,
)


def test_notification_is_persistently_deduplicated_and_settings_can_disable_it(
    tmp_path: Path,
) -> None:
    dispatcher = NotificationDispatcher(tmp_path / "notifications.json")
    asyncio.run(dispatcher._send_once("run.one:2", "Title", "Body", enabled=False))
    restarted = NotificationDispatcher(tmp_path / "notifications.json")
    asyncio.run(restarted._send_once("run.one:2", "Title", "Body", enabled=True))
    saved = json.loads((tmp_path / "notifications.json").read_text(encoding="utf-8"))
    assert saved["attempted"][0]["event_id"] == "run.one:2"
    assert saved["attempted"][0]["status"] == "disabled"


def test_notification_command_uses_explicit_arguments_and_is_not_repeated(tmp_path: Path) -> None:
    output = tmp_path / "args.json"
    executable = tmp_path / "notify-stub.py"
    executable.write_text(
        "#!/usr/bin/python3\nimport json, pathlib, sys\n"
        f"pathlib.Path({str(output)!r}).write_text(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    dispatcher = NotificationDispatcher(tmp_path / "notifications.json", executable=str(executable))

    async def send() -> None:
        await dispatcher._send_once("run.two:1", "Agent Studio — Fin", "Fixture body", enabled=True)
        await dispatcher._send_once("run.two:1", "Agent Studio — Fin", "Fixture body", enabled=True)

    asyncio.run(send())
    args = json.loads(output.read_text(encoding="utf-8"))
    assert args[:2] == ["--app-name=Agent Studio", "--expire-time=10000"]
    assert args[-2:] == ["Agent Studio — Fin", "Fixture body"]
    saved = json.loads((tmp_path / "notifications.json").read_text(encoding="utf-8"))
    assert len(saved["attempted"]) == 1
    assert saved["attempted"][0]["status"] == "sent"


def test_notification_triggers_only_on_confirmed_terminal_or_interruption_facts() -> None:
    assert _notification_for({"event": "execution.completed", "state": "COMPLETED"})
    assert _notification_for({"event": "execution.cancelled", "state": "CANCELLED"})
    assert _notification_for(
        {"event": "execution.interruption_unconfirmed", "state": "INTERRUPTION_UNCONFIRMED"}
    )
    assert _notification_for({"event": "execution.stopped", "state": "RUNNING"}) is None


def test_budget_notification_uses_persisted_stop_result_and_is_state_aware() -> None:
    record = {
        "history": [
            {
                "timestamp": "2026-01-01T10:00:00Z",
                "event": "stop_condition_observed",
                "reason": "quota_five_hours_threshold",
                "window": "five_hours",
            },
            {
                "timestamp": "2026-01-01T10:00:01Z",
                "event": "stop_result",
                "status": "PAUSED",
            },
        ]
    }
    rows = _budget_notifications("run.budget01", record)
    assert len(rows) == 1
    title, body = _notification_for(rows[0]["event"]) or ("", "")
    assert title == "Agent Studio — Presupuesto alcanzado"
    assert "interrupción confirmada" in body
    assert _budget_notifications("run.budget01", {"history": record["history"][:1]}) == []

    record["history"][1]["status"] = "INTERRUPTION_UNCONFIRMED"
    rows = _budget_notifications("run.budget01", record)
    title, body = _notification_for(rows[0]["event"]) or ("", "")
    assert title == "Agent Studio — Interrupción no confirmada"
    assert "estado {state}" in body
