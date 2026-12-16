from __future__ import annotations

import asyncio
import csv
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_studio.codex.rpc import JsonRpcNotification
from agent_studio.quotas import (
    BudgetPolicyError,
    QuotaDataError,
    QuotaSupervisor,
    calculate_window_budget,
    merge_rate_limit_event,
    normalize_rate_limits,
)


def _raw_limits(
    *,
    five_hours: int = 10,
    weekly: int = 20,
    five_reset: int | None = None,
    weekly_reset: int | None = None,
    ordinary: bool | None = True,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "ordinaryUsageAllowed": ordinary,
        "rateLimitsByLimitId": {
            "codex": {
                # Intentionally reverse primary/secondary durations.
                "primary": {
                    "usedPercent": weekly,
                    "windowDurationMins": 10080,
                    "resetsAt": weekly_reset or int((now + timedelta(days=2)).timestamp()),
                },
                "secondary": {
                    "usedPercent": five_hours,
                    "windowDurationMins": 300,
                    "resetsAt": five_reset or int((now + timedelta(hours=4)).timestamp()),
                },
            },
            "unrelated": {
                "primary": {
                    "usedPercent": 99,
                    "windowDurationMins": 300,
                    "resetsAt": int((now + timedelta(hours=1)).timestamp()),
                }
            },
        },
    }


class FakeQuotaServer:
    def __init__(self) -> None:
        self.connected = True
        self.rate_limits = _raw_limits()
        self.quota_event_received_monotonic: float | None = None
        self.sessions: list[Any] = []
        self.blocked: list[tuple[str, str]] = []
        self.resumed: list[str] = []
        self.interrupt_calls: list[tuple[str, str]] = []
        self.interrupt_confirmed = True
        self.events: asyncio.Queue[Any] = asyncio.Queue()
        self.account_reads = 0
        self.rate_limit_reads = 0
        self.fail_quota_reads = False
        self.interrupt_entered: asyncio.Event | None = None
        self.interrupt_release: asyncio.Event | None = None
        self.reconcile_hook: Any = None
        self.reconcile_count = 0

    async def read_account(self, *, timeout: float | None = None) -> dict[str, Any]:
        self.account_reads += 1
        if self.fail_quota_reads:
            raise RuntimeError("metadata read failed")
        return {"account": {"type": "chatgpt"}}

    async def read_rate_limits(self, *, timeout: float | None = None) -> dict[str, Any]:
        self.rate_limit_reads += 1
        if self.fail_quota_reads:
            raise RuntimeError("metadata read failed")
        return self.rate_limits

    async def read_quota_metadata(
        self, *, timeout: float | None = None
    ) -> tuple[dict[str, Any], dict[str, Any], float]:
        started = self.quota_clock() if hasattr(self, "quota_clock") else 100.0
        account = await self.read_account(timeout=timeout)
        limits = await self.read_rate_limits(timeout=timeout)
        return account, limits, started

    async def next_event(self, *, timeout: float | None = None) -> Any:
        try:
            return await asyncio.wait_for(self.events.get(), timeout or 0)
        except TimeoutError:
            raise TimeoutError from None

    def block_execution_starts(self, execution_id: str, reason: str) -> None:
        self.blocked.append((execution_id, reason))

    def managed_sessions_for_execution(self, _execution_id: str) -> tuple[Any, ...]:
        return tuple(
            item
            for item in self.sessions
            if getattr(item, "execution_id", "EX.01") == _execution_id
        )

    def managed_execution_ids(self) -> tuple[str, ...]:
        return tuple(sorted({getattr(item, "execution_id", "EX.01") for item in self.sessions}))

    async def reconcile_session(self, thread_id: str) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("transport unavailable")
        session = next(item for item in self.sessions if item.thread_id == thread_id)
        self.reconcile_count += 1
        if callable(self.reconcile_hook):
            result = self.reconcile_hook(session, self.reconcile_count)
            if asyncio.iscoroutine(result):
                await result
        server_state = getattr(session, "server_thread_state", None)
        if server_state is None:
            server_state = "active" if session.active_turn_id is not None else "idle"
        return {
            "thread_id": thread_id,
            "thread_status": {"type": server_state},
            "turns": [
                {"turn_id": item.turn_id, "status": item.status} for item in session.turns.values()
            ],
        }

    def resume_execution_starts(self, execution_id: str) -> None:
        self.resumed.append(execution_id)

    async def interrupt_turn(
        self, _thread_id: str, turn_id: str, *, timeout: float | None = None
    ) -> dict[str, Any]:
        self.interrupt_calls.append((_thread_id, turn_id))
        if not self.connected:
            raise RuntimeError("transport unavailable")
        if self.interrupt_entered is not None:
            self.interrupt_entered.set()
        if self.interrupt_release is not None:
            await self.interrupt_release.wait()
        session = next(item for item in self.sessions if item.thread_id == _thread_id)
        turn = session.turns[turn_id]
        if self.interrupt_confirmed:
            turn.status = "interrupted"
            turn.terminal_event_seen = True
            session.active_turn_id = None
            session.server_thread_state = "idle"
            return {
                "confirmed": True,
                "interrupt_request_accepted": True,
                "terminal_event_seen": True,
                "terminal_status": "interrupted",
                "target_turn_not_active": True,
            }
        return {
            "confirmed": False,
            "interrupt_request_accepted": True,
            "terminal_event_seen": False,
            "terminal_status": None,
            "target_turn_not_active": False,
        }


class FakeClock:
    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        return self.value


def _budget_config(
    five_limit: float = 15,
    weekly_limit: float = 10,
    margin: float = 2,
) -> dict[str, dict[str, Any]]:
    return {
        "five_hours": {
            "mode": "additional",
            "limit_points": five_limit,
            "margin_points": margin,
            "minimum_remaining_points": None,
        },
        "weekly": {
            "mode": "additional",
            "limit_points": weekly_limit,
            "margin_points": margin,
            "minimum_remaining_points": None,
        },
    }


def _session(execution_id: str = "EX.01") -> Any:
    return SimpleNamespace(
        agent_profile=SimpleNamespace(execution_id=execution_id),
        thread_id="thread-owned",
        session_id="session-owned",
        role="implementer",
        task_id="TASK.01",
        workspace=Path("/tmp/agent-studio-test-worktree"),
        stop_required=False,
    )


async def _authorized_supervisor(
    tmp_path: Path,
    *,
    server: FakeQuotaServer | None = None,
    clock: FakeClock | None = None,
) -> tuple[QuotaSupervisor, FakeQuotaServer, dict[str, Any]]:
    chosen_server = server or FakeQuotaServer()
    selected_clock = clock or FakeClock()
    chosen_server.quota_clock = selected_clock
    quota = QuotaSupervisor(
        chosen_server,
        data_dir=tmp_path,
        clock=selected_clock,
        poll_interval=3600,
    )
    await quota.refresh()
    proposal = await quota.propose_budget(
        execution_id="EX.01",
        project_id="PROJECT.01",
        plan_hash="a" * 64,
        windows=_budget_config(),
    )
    authorized = await quota.authorize_budget("EX.01", proposal["proposal_id"], proposal["digest"])
    return quota, chosen_server, authorized


def test_quota_normalizer_maps_by_duration_and_uses_codex_bucket_only() -> None:
    normalized = normalize_rate_limits(_raw_limits(), source="read")

    assert normalized["bucket"] == "codex"
    assert normalized["windows"]["five_hours"]["used_percent"] == 10
    assert normalized["windows"]["weekly"]["used_percent"] == 20
    assert "unrelated" not in str(normalized)
    assert normalized["ordinary_usage_allowed"] is True


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value["rateLimitsByLimitId"].pop("codex"),
        lambda value: value["rateLimitsByLimitId"]["codex"]["secondary"].update(
            windowDurationMins=10080
        ),
        lambda value: value["rateLimitsByLimitId"]["codex"]["primary"].update(usedPercent=True),
        lambda value: value["rateLimitsByLimitId"]["codex"]["primary"].update(usedPercent=101),
        lambda value: value["rateLimitsByLimitId"]["codex"]["primary"].update(resetsAt=None),
        lambda value: value.update(ordinaryUsageAllowed="yes"),
    ],
)
def test_quota_normalizer_rejects_ambiguous_or_invalid_data(mutate) -> None:
    value = _raw_limits()
    mutate(value)
    with pytest.raises(QuotaDataError):
        normalize_rate_limits(value, source="read")


def test_null_ordinary_usage_is_preserved_and_not_authorized() -> None:
    normalized = normalize_rate_limits(_raw_limits(ordinary=None), source="read")
    assert normalized["ordinary_usage_allowed"] is None


def test_sparse_event_merges_explicit_window_without_using_position() -> None:
    current = normalize_rate_limits(_raw_limits(), source="read")
    event = merge_rate_limit_event(
        current,
        {
            "rateLimits": {
                "limitId": "codex",
                "primary": {
                    "usedPercent": 25,
                    "windowDurationMins": 300,
                    "resetsAt": current["windows"]["five_hours"]["reset_epoch"],
                },
            }
        },
    )
    assert event["windows"]["five_hours"]["used_percent"] == 25
    assert event["windows"]["weekly"]["used_percent"] == 20
    duplicate = merge_rate_limit_event(
        event,
        {
            "rateLimits": {
                "limitId": "codex",
                "primary": {
                    "usedPercent": 25,
                    "windowDurationMins": 300,
                    "resetsAt": event["windows"]["five_hours"]["reset_epoch"],
                },
            }
        },
    )
    assert duplicate["windows"] == event["windows"]


def test_lower_same_window_event_waits_for_full_read_reconciliation() -> None:
    current = normalize_rate_limits(_raw_limits(five_hours=50), source="read")
    lower = merge_rate_limit_event(
        current,
        {
            "rateLimits": {
                "limitId": "codex",
                "primary": {
                    "usedPercent": 30,
                    "windowDurationMins": 300,
                    "resetsAt": current["windows"]["five_hours"]["reset_epoch"],
                },
            }
        },
    )
    assert lower["windows"]["five_hours"] == current["windows"]["five_hours"]


@pytest.mark.parametrize(
    ("kwargs", "threshold"),
    [
        ({"mode": "additional", "limit_points": 15, "margin_points": 2}, 13),
        ({"mode": "additional", "limit_points": 15, "margin_points": 3}, 12),
        ({"mode": "all", "limit_points": None, "margin_points": 3}, 57),
    ],
)
def test_budget_uses_preventive_threshold(kwargs, threshold: float) -> None:
    assert (
        calculate_window_budget(
            40,
            **kwargs,
            minimum_remaining_points=None,
        )["stop_increment_points"]
        == threshold
    )


def test_budget_rejects_no_useful_margin_or_incoherent_all_mode() -> None:
    with pytest.raises(BudgetPolicyError):
        calculate_window_budget(
            40,
            mode="additional",
            limit_points=2,
            margin_points=3,
            minimum_remaining_points=None,
        )
    with pytest.raises(BudgetPolicyError):
        calculate_window_budget(
            40,
            mode="all",
            limit_points=10,
            margin_points=3,
            minimum_remaining_points=None,
        )


@pytest.mark.asyncio
async def test_proposal_authorization_is_explicit_bound_and_persisted(tmp_path: Path) -> None:
    quota, _server, authorized = await _authorized_supervisor(tmp_path)
    assert quota.view()["consumption_scope"] == "account_wide_observed"
    assert quota.view()["consumption_description"] == (
        "Consumo observado de la cuenta durante la ejecución"
    )
    assert authorized["status"] == "READY"
    assert authorized["project_id"] == "PROJECT.01"
    assert authorized["plan_hash"] == "a" * 64
    assert len(authorized["authorizations"]) == 1

    restarted = QuotaSupervisor(FakeQuotaServer(), data_dir=tmp_path)
    status = await restarted.status(refresh_if_stale=False)
    assert status["available"] is False
    assert status["freshness"]["state"] == "stale"
    assert (
        restarted.execution("EX.01")["current_authorization_id"]
        == authorized["current_authorization_id"]
    )
    state = restarted.store.read()
    state["snapshot"]["accountId"] = "synthetic-private-account"
    with pytest.raises(ValueError, match="persisted quota snapshot is invalid"):
        restarted.store.validator(state)
    await quota.close()


@pytest.mark.asyncio
async def test_authorization_rejects_stale_baseline(tmp_path: Path) -> None:
    server = FakeQuotaServer()
    quota = QuotaSupervisor(server, data_dir=tmp_path)
    await quota.refresh()
    proposal = await quota.propose_budget(
        execution_id="EX.01",
        project_id="PROJECT.01",
        plan_hash=None,
        windows=_budget_config(),
    )
    server.rate_limits = _raw_limits(five_hours=11)
    await quota.refresh()
    with pytest.raises(BudgetPolicyError, match="baseline changed"):
        await quota.authorize_budget("EX.01", proposal["proposal_id"], proposal["digest"])
    await quota.close()


@pytest.mark.asyncio
async def test_delayed_quota_event_cannot_overwrite_a_newer_snapshot(tmp_path: Path) -> None:
    server = FakeQuotaServer()
    server._global_events = SimpleNamespace(continuity_valid=True)
    quota = QuotaSupervisor(server, data_dir=tmp_path, clock=FakeClock())
    await quota.refresh()
    consumer = asyncio.create_task(quota._consume_events())
    server.events.put_nowait(
        JsonRpcNotification(
            "account/rateLimits/updated",
            {
                "rateLimits": {
                    "limitId": "codex",
                    "primary": {
                        "usedPercent": 88,
                        "windowDurationMins": 300,
                        "resetsAt": quota.view()["windows"]["five_hours"]["reset_epoch"],
                    },
                }
            },
            received_monotonic=99.0,
        )
    )
    await asyncio.sleep(0.01)
    assert quota.view()["windows"]["five_hours"]["used_percent"] == 10
    assert quota.view()["source"] == "read"
    consumer.cancel()
    await asyncio.gather(consumer, return_exceptions=True)
    await quota.close()


@pytest.mark.asyncio
async def test_stale_status_requests_do_not_bypass_the_moderate_poll_interval(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    server = FakeQuotaServer()
    quota = QuotaSupervisor(server, data_dir=tmp_path, poll_interval=60, clock=clock)
    await quota.refresh()
    quota._mark_unavailable("quota_event_stream_unavailable")

    unavailable = await quota.status(refresh_if_stale=True)
    assert unavailable["available"] is False
    assert server.account_reads == 1
    assert server.rate_limit_reads == 1

    clock.value += 60
    recovered = await quota.status(refresh_if_stale=True)
    assert recovered["available"] is True
    assert server.account_reads == 2
    assert server.rate_limit_reads == 2
    await quota.close()


@pytest.mark.asyncio
async def test_turn_gate_records_owned_intent_and_dispatch_requires_open_admission(
    tmp_path: Path,
) -> None:
    quota, server, _ = await _authorized_supervisor(tmp_path)
    session = _session()
    quota.register_session(session)
    quota.before_turn_start(
        session,
        "low",
        server.rate_limits,
        "client-turn-1",
        read_started=quota.clock(),
    )
    quota.before_turn_send(session, "low", "client-turn-1")
    quota.turn_start_result(session, "client-turn-1", "turn-1", "inProgress")

    server.quota_event_received_monotonic = quota.clock() + 1
    with pytest.raises(BudgetPolicyError, match="newer quota event"):
        quota.before_turn_send(session, "low", "client-turn-1")
    assert server.blocked == [("EX.01", "quota_event_continuity_lost")]
    assert quota.execution("EX.01")["status"] == "STOPPING"
    await quota.close()


@pytest.mark.asyncio
async def test_budget_threshold_is_enforced_inside_the_effective_turn_start_gate(
    tmp_path: Path,
) -> None:
    quota, server, _ = await _authorized_supervisor(tmp_path)
    session = _session()
    quota.register_session(session)
    resets = quota.view()["windows"]
    limits = _raw_limits(
        five_hours=23,
        weekly=20,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    with pytest.raises(BudgetPolicyError, match="stopping"):
        quota.before_turn_start(
            session,
            "low",
            limits,
            "client-turn-over-budget",
            read_started=quota.clock(),
        )
    record = quota.execution("EX.01")
    assert record["status"] == "STOPPING"
    assert record["stop_reason"] == "five_hours_budget_threshold"
    assert record["sessions"][session.thread_id]["turns"] == {}
    await quota.close()


@pytest.mark.asyncio
async def test_quota_event_after_read_start_requires_reconciliation_before_inference(
    tmp_path: Path,
) -> None:
    quota, server, _ = await _authorized_supervisor(tmp_path)
    session = _session()
    quota.register_session(session)
    server.quota_event_received_monotonic = quota.clock() + 1
    with pytest.raises(BudgetPolicyError, match="requires reconciliation"):
        quota.before_turn_start(
            session,
            "low",
            server.rate_limits,
            "client-turn-stale-read",
            read_started=quota.clock(),
        )
    assert quota.execution("EX.01")["status"] == "STOPPING"
    assert server.blocked == [("EX.01", "quota_event_continuity_lost")]
    await quota.close()


@pytest.mark.asyncio
async def test_account_wide_consumption_is_monotonic_and_threshold_closes_admission(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=15,
        weekly=21,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()
    progress = quota.execution("EX.01")["window_progress"]
    assert progress["five_hours"]["cumulative_account_increment_points"] == 5
    server.rate_limits = _raw_limits(
        five_hours=11,
        weekly=20,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()
    progress = quota.execution("EX.01")["window_progress"]
    assert progress["five_hours"]["cumulative_account_increment_points"] == 5
    await quota.close()


@pytest.mark.parametrize(
    ("window_name", "five", "weekly", "reason"),
    [
        ("five_hours", 23, 20, "five_hours_budget_threshold"),
        ("weekly", 10, 28, "weekly_budget_threshold"),
    ],
)
@pytest.mark.asyncio
async def test_first_reached_window_threshold_closes_admission(
    tmp_path: Path, window_name: str, five: int, weekly: int, reason: str
) -> None:
    server = FakeQuotaServer()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=five,
        weekly=weekly,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()
    assert quota.execution("EX.01")["status"] == "STOPPING"
    assert quota.execution("EX.01")["stop_reason"] == reason
    assert quota.execution("EX.01")["interruption"]["confirmed"] is False
    await quota.close()


@pytest.mark.asyncio
async def test_policy_violation_clears_any_old_interruption_confirmation(
    tmp_path: Path,
) -> None:
    quota, _server, _ = await _authorized_supervisor(tmp_path)
    quota.record_violation("EX.01", "policy_violation", "thread-owned")

    record = quota.execution("EX.01")
    assert record["status"] == "BLOCKED"
    assert record["interruption"]["confirmed"] is False
    assert record["interruption"]["outcomes"] == []
    await quota.close()


@pytest.mark.asyncio
async def test_minimum_remaining_reserve_is_an_independent_stop_condition(tmp_path: Path) -> None:
    server = FakeQuotaServer()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    # 75% of the five-hour window leaves exactly 25pp; reserve plus margin is
    # 25pp, so the first reached condition is the reserve rule.
    config = _budget_config(five_limit=40, weekly_limit=30, margin=3)
    config["five_hours"]["mode"] = "all"
    config["five_hours"]["limit_points"] = None
    config["five_hours"]["minimum_remaining_points"] = 22
    proposal = await quota.propose_budget(
        execution_id="EX.02",
        project_id="PROJECT.01",
        plan_hash=None,
        windows=config,
    )
    await quota.authorize_budget("EX.02", proposal["proposal_id"], proposal["digest"])
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=75,
        weekly=20,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()
    assert quota.execution("EX.02")["status"] == "STOPPING"
    assert quota.execution("EX.02")["stop_reason"] == "five_hours_minimum_reserve"
    await quota.close()


@pytest.mark.asyncio
async def test_loss_of_transport_interrupts_owned_turn_but_never_claims_confirmation(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    runtime_session = SimpleNamespace(
        thread_id="thread-owned",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(runtime_session)
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")

    server.connected = False
    await quota.refresh()
    outcome = await quota._stop_tasks["EX.01"]
    assert outcome["status"] == "INTERRUPTION_UNCONFIRMED"
    assert server.interrupt_calls == [("thread-owned", "turn-1")]
    assert outcome["interruption"]["confirmed"] is False
    await quota.close()


@pytest.mark.asyncio
async def test_unmanaged_child_violation_blocks_pause_but_interrupts_owned_parent(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    runtime_session = SimpleNamespace(
        thread_id="thread-owned",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=True,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(runtime_session)
    quota, _server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")

    result = await quota.request_stop("EX.01", "manual_pause")
    assert result["status"] == "BLOCKED"
    assert server.interrupt_calls == [("thread-owned", "turn-1")]
    assert runtime_session.turns["turn-1"].status == "interrupted"
    assert result["violations"][0]["reason"] == "unmanaged_child_session_observed"
    assert result["balance"]["phase"] == "INCOMPLETE"
    assert result["balance"]["attribution_closed_at"] is not None
    await quota.close()


@pytest.mark.asyncio
async def test_quota_state_write_failure_still_closes_admission_and_interrupts(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    runtime_session = SimpleNamespace(
        thread_id="thread-owned",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(runtime_session)
    quota, _server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")

    def fail_update(_mutate):
        from agent_studio.storage import StorageError

        raise StorageError("simulated quota persistence failure")

    quota.store.update = fail_update  # type: ignore[method-assign]
    quota._mark_unavailable("quota_event_stream_unavailable")
    result = await quota._stop_tasks["EX.01"]

    assert server.blocked[-1] == ("EX.01", "quota_state_persistence_failed")
    assert server.interrupt_calls == [("thread-owned", "turn-1")]
    assert result["status"] == "INTERRUPTION_UNCONFIRMED"
    assert result["interruption"]["confirmed"] is False
    await quota.close()


@pytest.mark.asyncio
async def test_storage_failure_still_blocks_and_interrupts_without_claiming_pause(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    runtime_session = SimpleNamespace(
        thread_id="thread-owned",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(runtime_session)
    quota, _server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")

    def fail_update(_mutate):
        from agent_studio.storage import StorageError

        raise StorageError("simulated storage failure")

    quota.store.update = fail_update  # type: ignore[method-assign]
    result = await quota.request_stop("EX.01", "manual_pause")
    assert result["status"] == "INTERRUPTION_UNCONFIRMED"
    assert result["interruption"]["confirmed"] is False
    assert server.interrupt_calls == [("thread-owned", "turn-1")]
    assert quota.execution("EX.01")["status"] == "INTERRUPTION_UNCONFIRMED"
    await quota.close()


@pytest.mark.asyncio
async def test_budget_threshold_interrupts_owned_turn_and_confirms_pause(tmp_path: Path) -> None:
    server = FakeQuotaServer()
    session = SimpleNamespace(
        thread_id="thread-owned",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(session)
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")

    stopped = await quota.request_stop("EX.01", "manual_pause")
    assert stopped["status"] == "PAUSED"
    assert stopped["interruption"]["confirmed"] is True
    assert stopped["interruption"]["outcomes"][0]["turn_id"] == "turn-1"
    assert server.blocked == [("EX.01", "manual_pause")]
    await quota.close()


@pytest.mark.asyncio
async def test_pause_interrupts_all_owned_sessions_and_leaves_external_session_alone(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()

    def active_session(thread_id: str, turn_id: str) -> Any:
        return SimpleNamespace(
            thread_id=thread_id,
            execution_id="EX.01",
            starting_turn=False,
            start_uncertain=False,
            event_continuity_valid=True,
            native_delegation_violation=False,
            active_turn_id=turn_id,
            turns={
                turn_id: SimpleNamespace(
                    turn_id=turn_id,
                    client_user_message_id=f"client-{turn_id}",
                    requested_effort="low",
                    status="inProgress",
                    terminal_event_seen=False,
                )
            },
        )

    first = active_session("thread-one", "turn-one")
    second = active_session("thread-two", "turn-two")
    external = active_session("thread-external", "turn-external")
    external.execution_id = "EXTERNAL.01"
    server.sessions.extend((first, second, external))
    quota, _server, _ = await _authorized_supervisor(tmp_path, server=server)
    first_profile = _session()
    first_profile.thread_id = "thread-one"
    first_profile.session_id = "session-one"
    quota.register_session(first_profile)
    second_profile = _session()
    second_profile.thread_id = "thread-two"
    second_profile.session_id = "session-two"
    quota.register_session(second_profile)

    result = await quota.request_stop("EX.01", "manual_pause")
    assert result["status"] == "PAUSED"
    assert set(server.interrupt_calls) == {
        ("thread-one", "turn-one"),
        ("thread-two", "turn-two"),
    }
    assert external.active_turn_id == "turn-external"
    await quota.close()


@pytest.mark.asyncio
async def test_accepted_interrupt_without_terminal_confirmation_stays_unconfirmed(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    server.interrupt_confirmed = False
    session = SimpleNamespace(
        thread_id="thread-owned",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(session)
    quota, _server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")

    stopped = await quota.request_stop("EX.01", "manual_pause")
    assert stopped["status"] == "INTERRUPTION_UNCONFIRMED"
    assert stopped["interruption"]["confirmed"] is False
    await quota.close()


@pytest.mark.asyncio
async def test_reset_change_stops_without_renewing_or_refunding_budget(tmp_path: Path) -> None:
    server = FakeQuotaServer()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    old_reset = quota.execution("EX.01")["authorizations"][-1]["windows"]["weekly"]
    original_five_reset = quota.view()["windows"]["five_hours"]["reset_epoch"]
    server.rate_limits = _raw_limits(
        five_hours=8,
        weekly=4,
        five_reset=original_five_reset,
        weekly_reset=int((datetime.now(UTC) + timedelta(days=3)).timestamp()),
    )
    await quota.refresh()
    record = quota.execution("EX.01")
    assert record["status"] == "STOPPING"
    assert record["stop_reason"] == "weekly_window_reset_unreconciled"
    assert record["authorizations"][-1]["windows"]["weekly"] == old_reset
    await quota.close()


@pytest.mark.asyncio
async def test_confirmed_pause_requires_fresh_quota_and_explicit_resume(tmp_path: Path) -> None:
    quota, server, _ = await _authorized_supervisor(tmp_path)
    paused = await quota.request_stop("EX.01", "manual_pause")
    assert paused["status"] == "PAUSED"
    resumed = await quota.resume("EX.01")
    assert resumed["status"] == "READY"
    assert server.resumed == ["EX.01"]
    await quota.close()


@pytest.mark.asyncio
async def test_pause_consumption_is_recorded_once_and_archived_when_resuming(
    tmp_path: Path,
) -> None:
    quota, server, _ = await _authorized_supervisor(tmp_path)
    paused = await quota.request_stop("EX.01", "manual_pause")
    assert paused["status"] == "PAUSED"
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=12,
        weekly=22,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()
    assert (
        quota.execution("EX.01")["window_progress"]["five_hours"][
            "cumulative_account_increment_points"
        ]
        == 0
    )

    resumed = await quota.resume("EX.01")
    assert resumed["status"] == "READY"
    assert server.resumed == ["EX.01"]
    record = quota.execution("EX.01")
    assert record["window_progress"]["five_hours"]["cumulative_account_increment_points"] == 2
    assert len(record["authorizations"][0]["tracking"]["stop_cycles"]) == 1
    cycle = record["authorizations"][0]["tracking"]["stop_cycles"][0]
    assert cycle["interruption_confirmed"] is True
    assert cycle["final_snapshot"] is not None
    with quota.usage_path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    pause_rows = [row for row in rows if row["event"] == "account_consumption_during_pause"]
    assert {row["window"] for row in pause_rows} == {"five_hours", "weekly"}
    assert all(float(row["account_increment_observed"]) == 2 for row in pause_rows)
    await quota.close()


@pytest.mark.asyncio
async def test_pause_consumption_at_threshold_is_preserved_and_blocks_resume(
    tmp_path: Path,
) -> None:
    quota, server, _ = await _authorized_supervisor(tmp_path)
    await quota.request_stop("EX.01", "manual_pause")
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=23,
        weekly=28,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()

    with pytest.raises(BudgetPolicyError, match="no remaining useful capacity"):
        await quota.resume("EX.01")

    record = quota.execution("EX.01")
    assert record["status"] == "PAUSED"
    assert server.resumed == []
    assert record["window_progress"]["five_hours"]["cumulative_account_increment_points"] == 13
    assert record["window_progress"]["weekly"]["cumulative_account_increment_points"] == 8
    assert {item["window"] for item in record["stop_causes"]} >= {
        "five_hours",
        "weekly",
    }
    with quota.usage_path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    pause_rows = [row for row in rows if row["event"] == "account_consumption_during_pause"]
    assert {row["window"] for row in pause_rows} == {"five_hours", "weekly"}
    assert all(row["state"] == "PAUSED" for row in pause_rows)
    await quota.close()


@pytest.mark.asyncio
async def test_usage_history_is_sanitized_and_csv_formatted(tmp_path: Path) -> None:
    quota, _server, _ = await _authorized_supervisor(tmp_path)
    with quota.usage_path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert {row["event"] for row in rows} == {"account_read", "budget_authorized"}
    assert all(row["bucket"] == "codex" for row in rows)
    assert "accountId" not in quota.usage_path.read_text(encoding="utf-8")
    await quota.close()


@pytest.mark.asyncio
async def test_concurrent_usage_appends_preserve_every_csv_row(tmp_path: Path) -> None:
    quota = QuotaSupervisor(FakeQuotaServer(), data_dir=tmp_path)
    rows = [
        {
            "timestamp": datetime.now(UTC).isoformat(),
            "execution_id": f"EX.{index}",
            "bucket": "codex",
            "window": "weekly",
            "used_percent": index,
            "reset_at": datetime.now(UTC).isoformat(),
            "event": "synthetic_test",
            "account_increment_observed": index,
            "state": "OBSERVED",
        }
        for index in range(1, 13)
    ]
    await asyncio.gather(*(asyncio.to_thread(quota._append_usage_rows, [row]) for row in rows))
    with quota.usage_path.open(encoding="utf-8", newline="") as stream:
        saved = list(csv.DictReader(stream))
    assert len(saved) == len(rows)
    assert {row["execution_id"] for row in saved} == {row["execution_id"] for row in rows}
    await quota.close()


@pytest.mark.asyncio
async def test_restart_marks_running_execution_interruption_unconfirmed(tmp_path: Path) -> None:
    quota, _server, _ = await _authorized_supervisor(tmp_path)
    quota.store.update(lambda state: _set_running(state))
    await quota.close()
    restarted = QuotaSupervisor(FakeQuotaServer(), data_dir=tmp_path)
    await restarted.start()
    assert restarted.execution("EX.01")["status"] == "INTERRUPTION_UNCONFIRMED"
    assert restarted.execution("EX.01")["interruption"]["confirmed"] is False


@pytest.mark.asyncio
async def test_consumption_during_stopping_is_kept_in_the_final_balance(tmp_path: Path) -> None:
    server = FakeQuotaServer()
    session = SimpleNamespace(
        thread_id="thread-owned",
        execution_id="EX.01",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(session)
    server.interrupt_entered = asyncio.Event()
    server.interrupt_release = asyncio.Event()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")

    stop = asyncio.create_task(quota.request_stop("EX.01", "manual_pause"))
    await server.interrupt_entered.wait()
    assert quota.execution("EX.01")["status"] == "STOPPING"
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=31,
        weekly=22,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()
    during_stop = quota.execution("EX.01")
    assert during_stop["window_progress"]["five_hours"]["cumulative_account_increment_points"] == 21
    assert during_stop["authorizations"][0]["tracking"]["observed_excess_points"]["five_hours"] == 6
    server.interrupt_release.set()
    stopped = await stop

    assert stopped["status"] == "PAUSED"
    assert stopped["interruption"]["confirmed"] is True
    assert stopped["balance"]["snapshot_at_stop"]["windows"]["five_hours"]["used_percent"] == 10
    assert stopped["balance"]["final_snapshot"]["windows"]["five_hours"]["used_percent"] == 31
    assert stopped["balance"]["final_freshness"] == "fresh"
    assert stopped["balance"]["attribution_closed_at"] is not None
    with quota.usage_path.open(newline="", encoding="utf-8") as usage_file:
        rows = list(csv.DictReader(usage_file))
    assert any(row["event"] == "account_consumption_during_stop" for row in rows)
    await quota.close()


@pytest.mark.asyncio
async def test_confirmed_interrupt_with_failed_final_read_has_incomplete_balance(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    session = SimpleNamespace(
        thread_id="thread-owned",
        execution_id="EX.01",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(session)
    server.interrupt_entered = asyncio.Event()
    server.interrupt_release = asyncio.Event()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")

    stop = asyncio.create_task(quota.request_stop("EX.01", "manual_pause"))
    await server.interrupt_entered.wait()
    server.fail_quota_reads = True
    server.interrupt_release.set()
    stopped = await stop

    assert stopped["status"] == "PAUSED"
    assert stopped["interruption"]["confirmed"] is True
    assert stopped["balance"]["phase"] == "INCOMPLETE"
    assert stopped["balance"]["final_freshness"] == "incomplete"
    assert stopped["balance"]["final_snapshot"] is not None
    assert stopped["balance"]["final_observed_at"] is not None
    await quota.close()


@pytest.mark.asyncio
async def test_both_window_thresholds_are_recorded_in_one_snapshot(tmp_path: Path) -> None:
    server = FakeQuotaServer()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=23,
        weekly=28,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()
    await quota._stop_tasks["EX.01"]
    record = quota.execution("EX.01")

    assert record["window_progress"]["five_hours"]["cumulative_account_increment_points"] == 13
    assert record["window_progress"]["weekly"]["cumulative_account_increment_points"] == 8
    stop_progress = record["authorizations"][0]["tracking"]["stop_progress"]
    assert stop_progress["five_hours"]["cumulative_account_increment_points"] == 13
    assert stop_progress["weekly"]["cumulative_account_increment_points"] == 8
    reasons = {item["reason"] for item in record["stop_causes"]}
    assert {"five_hours_budget_threshold", "weekly_budget_threshold"} <= reasons
    assert record["stop_reason"] == "five_hours_budget_threshold"
    await quota.close()


@pytest.mark.asyncio
async def test_reset_in_one_window_keeps_other_window_progress(tmp_path: Path) -> None:
    server = FakeQuotaServer()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=15,
        weekly=25,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=int((datetime.now(UTC) + timedelta(days=4)).timestamp()),
    )
    await quota.refresh()
    await quota._stop_tasks["EX.01"]
    record = quota.execution("EX.01")
    assert record["window_progress"]["five_hours"]["cumulative_account_increment_points"] == 5
    assert record["window_progress"]["weekly"]["cumulative_account_increment_points"] == 0
    assert any(
        item["reason"] == "weekly_window_reset_unreconciled" for item in record["stop_causes"]
    )
    await quota.close()


@pytest.mark.asyncio
async def test_invalid_window_does_not_discard_useful_other_window_progress(
    tmp_path: Path,
) -> None:
    quota, _, _ = await _authorized_supervisor(tmp_path)
    snapshot = json.loads(json.dumps(quota._runtime_snapshot))
    snapshot["windows"]["five_hours"]["used_percent"] = 101
    snapshot["windows"]["five_hours"]["remaining_percent"] = -1
    snapshot["windows"]["weekly"]["used_percent"] = 25
    snapshot["windows"]["weekly"]["remaining_percent"] = 75
    quota._apply_snapshot_to_budgets(snapshot)
    record = quota.execution("EX.01")
    assert record["window_progress"]["five_hours"]["cumulative_account_increment_points"] == 0
    assert record["window_progress"]["weekly"]["cumulative_account_increment_points"] == 5
    assert record["stop_reason"] == "quota_window_unavailable"
    await quota.close()


@pytest.mark.asyncio
async def test_reauthorization_preserves_old_balance_and_does_not_resume(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=12,
        weekly=22,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()
    await quota.request_stop("EX.01", "manual_pause")
    before = quota.execution("EX.01")
    previous_auth = before["authorizations"][0]
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=12,
        weekly=22,
        five_reset=resets["five_hours"]["reset_epoch"] + 3600,
        weekly_reset=resets["weekly"]["reset_epoch"] + 3600,
    )
    await quota.refresh()
    proposal = await quota.propose_budget(
        execution_id="EX.01",
        project_id="PROJECT.01",
        plan_hash="a" * 64,
        windows=_budget_config(five_limit=20, weekly_limit=15),
    )
    after = await quota.authorize_budget("EX.01", proposal["proposal_id"], proposal["digest"])

    previous = after["authorizations"][0]
    current = after["authorizations"][1]
    assert after["status"] == "PAUSED"
    assert previous["authorization_id"] == previous_auth["authorization_id"]
    assert previous["tracking"]["state"] == "SUPERSEDED"
    assert (
        previous["tracking"]["latest_progress"]["five_hours"]["cumulative_account_increment_points"]
        == 2
    )
    assert previous["tracking"]["final_snapshot"] is not None
    assert previous["tracking"]["replacement"]["authorization_id"] == current["authorization_id"]
    assert previous["tracking"]["stop_cycles"][0]["interruption_confirmed"] is True
    assert {item["window"] for item in previous["tracking"]["reset_changes"]} == {
        "five_hours",
        "weekly",
    }
    assert after["window_progress"]["five_hours"]["cumulative_account_increment_points"] == 0

    restarted = QuotaSupervisor(server, data_dir=tmp_path, clock=quota.clock)
    persisted = restarted.execution("EX.01")
    assert persisted["authorizations"][0]["authorization_id"] == previous["authorization_id"]
    assert persisted["authorizations"][0]["tracking"]["replacement"] is not None
    assert persisted["status"] == "PAUSED"
    await restarted.close()
    await quota.close()


@pytest.mark.asyncio
async def test_reauthorization_archives_pause_balance_and_external_pause_usage(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    await quota.request_stop("EX.01", "manual_pause")
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=12,
        weekly=22,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    await quota.refresh()
    proposal = await quota.propose_budget(
        execution_id="EX.01",
        project_id="PROJECT.01",
        plan_hash="a" * 64,
        windows=_budget_config(five_limit=20, weekly_limit=15),
    )
    updated = await quota.authorize_budget("EX.01", proposal["proposal_id"], proposal["digest"])

    assert updated["status"] == "PAUSED"
    assert server.resumed == []
    old_tracking = updated["authorizations"][0]["tracking"]
    assert old_tracking["latest_progress"]["five_hours"]["cumulative_account_increment_points"] == 2
    assert (
        old_tracking["stop_cycles"][0]["final_snapshot"]["windows"]["five_hours"]["used_percent"]
        == 10
    )
    with quota.usage_path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    pause_rows = [row for row in rows if row["event"] == "account_consumption_during_pause"]
    assert {row["window"] for row in pause_rows} == {"five_hours", "weekly"}
    assert all(float(row["account_increment_observed"]) == 2 for row in pause_rows)
    await quota.close()


@pytest.mark.asyncio
async def test_budget_reauthorization_cannot_clear_a_policy_block(tmp_path: Path) -> None:
    quota, _, _ = await _authorized_supervisor(tmp_path)
    quota.record_violation("EX.01", "policy_violation", schedule_stop=False)
    proposal = await quota.propose_budget(
        execution_id="EX.01",
        project_id="PROJECT.01",
        plan_hash="a" * 64,
        windows=_budget_config(),
    )
    with pytest.raises(BudgetPolicyError, match="stop, policy block"):
        await quota.authorize_budget("EX.01", proposal["proposal_id"], proposal["digest"])
    assert quota.execution("EX.01")["status"] == "BLOCKED"
    await quota.close()


@pytest.mark.asyncio
async def test_v1_quota_state_migrates_without_fabricating_old_balance(tmp_path: Path) -> None:
    quota, server, _ = await _authorized_supervisor(tmp_path)
    state = quota.store.read()
    state["schema_version"] = 1
    record = state["executions"]["EX.01"]
    record["status"] = "PAUSED"
    record.pop("balance")
    record.pop("stop_causes")
    for authorization in record["authorizations"]:
        authorization.pop("tracking")
    quota.store.path.write_text(json.dumps(state), encoding="utf-8")

    migrated = QuotaSupervisor(server, data_dir=tmp_path, clock=quota.clock).store.read()
    auth = migrated["executions"]["EX.01"]["authorizations"][0]
    assert migrated["schema_version"] == 2
    assert migrated["executions"]["EX.01"]["balance"]["phase"] == "INCOMPLETE"
    assert auth["tracking"]["state"] == "LEGACY_UNAVAILABLE"
    await quota.close()


@pytest.mark.asyncio
async def test_expired_reset_invalidates_monotonically_fresh_snapshot(tmp_path: Path) -> None:
    class FakeWall:
        def __init__(self) -> None:
            self.value = datetime.now(UTC)

        def __call__(self) -> datetime:
            return self.value

    wall = FakeWall()
    clock = FakeClock()
    server = FakeQuotaServer()
    five_reset = int((wall.value + timedelta(seconds=5)).timestamp())
    weekly_reset = int((wall.value + timedelta(seconds=8)).timestamp())
    server.rate_limits = _raw_limits(five_reset=five_reset, weekly_reset=weekly_reset)
    quota = QuotaSupervisor(
        server, data_dir=tmp_path, clock=clock, wall_clock=wall, poll_interval=3600
    )
    await quota.refresh()
    proposal = await quota.propose_budget(
        execution_id="EX.01",
        project_id="PROJECT.01",
        plan_hash=None,
        windows=_budget_config(),
    )
    await quota.authorize_budget("EX.01", proposal["proposal_id"], proposal["digest"])
    assert quota.view()["available"] is True
    wall.value += timedelta(seconds=9)
    view = quota.view()
    assert view["available"] is False
    assert view["freshness"]["resets_valid"] is False
    assert quota.execution("EX.01")["status"] == "STOPPING"
    await quota._stop_tasks["EX.01"]
    await quota.close()


@pytest.mark.asyncio
async def test_partial_and_duplicate_events_do_not_refresh_untouched_quota_data(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    quota, server, _ = await _authorized_supervisor(tmp_path, clock=clock)
    quota._event_task = asyncio.create_task(quota._consume_events())
    resets = quota.view()["windows"]
    clock.value = 110
    event = JsonRpcNotification(
        "account/rateLimits/updated",
        {
            "rateLimits": {
                "limitId": "codex",
                "primary": {
                    "usedPercent": 12,
                    "windowDurationMins": 300,
                    "resetsAt": resets["five_hours"]["reset_epoch"],
                },
            }
        },
        received_monotonic=110,
    )
    server.events.put_nowait(event)
    for _ in range(100):
        if quota.view()["source"] == "event":
            break
        await asyncio.sleep(0.005)
    first = quota.view()
    assert first["freshness"]["window_age_seconds"]["five_hours"] == 0
    assert first["freshness"]["window_age_seconds"]["weekly"] == 10
    assert first["freshness"]["ordinary_usage_age_seconds"] == 10

    clock.value = 120
    server.events.put_nowait(
        JsonRpcNotification(
            event.method,
            event.params,
            received_monotonic=120,
        )
    )
    for _ in range(100):
        if quota._last_event_monotonic == 120:
            break
        await asyncio.sleep(0.005)
    duplicate = quota.view()
    assert duplicate["freshness"]["window_age_seconds"]["five_hours"] == 10
    assert duplicate["freshness"]["window_age_seconds"]["weekly"] == 20
    assert duplicate["freshness"]["ordinary_usage_age_seconds"] == 20
    clock.value = 231
    assert quota.view()["available"] is False
    await quota.close()


@pytest.mark.asyncio
async def test_empty_quota_event_is_not_a_window_observation() -> None:
    snapshot = normalize_rate_limits(_raw_limits(), source="read")
    with pytest.raises(QuotaDataError, match="window observation"):
        merge_rate_limit_event(snapshot, {"rateLimits": {"limitId": "codex"}})


@pytest.mark.asyncio
async def test_full_quota_reads_are_serialized_and_late_older_snapshot_is_ignored(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    active = 0
    maximum_active = 0
    calls = 0

    async def controlled_read(*, timeout: float | None = None):
        nonlocal active, maximum_active, calls
        calls += 1
        request_number = calls
        captured = server.rate_limits
        active += 1
        maximum_active = max(maximum_active, active)
        if request_number == 1:
            first_entered.set()
            await release_first.wait()
        active -= 1
        return {"account": {"type": "chatgpt"}}, captured, quota.clock()

    server.read_quota_metadata = controlled_read  # type: ignore[method-assign]
    first = asyncio.create_task(quota.refresh())
    await first_entered.wait()
    resets = quota.view()["windows"]
    server.rate_limits = _raw_limits(
        five_hours=17,
        weekly=24,
        five_reset=resets["five_hours"]["reset_epoch"],
        weekly_reset=resets["weekly"]["reset_epoch"],
    )
    second = asyncio.create_task(quota.refresh())
    await asyncio.sleep(0)
    assert calls == 1
    release_first.set()
    await first
    await second
    assert maximum_active == 1
    assert quota.view()["windows"]["five_hours"]["used_percent"] == 17

    older = normalize_rate_limits(_raw_limits(five_hours=16), source="read")
    newer = normalize_rate_limits(_raw_limits(five_hours=18), source="read")
    assert await quota._accept_full_snapshot(newer, read_started=200, generation=100)
    accepted = await quota._accept_full_snapshot(older, read_started=199, generation=101)
    assert accepted is False
    assert quota.view()["windows"]["five_hours"]["used_percent"] == 18
    await quota.close()


@pytest.mark.asyncio
async def test_server_active_session_without_local_active_turn_is_not_paused(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    session = SimpleNamespace(
        thread_id="thread-owned",
        execution_id="EX.01",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id=None,
        turns={},
        server_thread_state="active",
    )
    server.sessions.append(session)
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())

    stopped = await quota.request_stop("EX.01", "manual_pause")
    assert stopped["status"] == "INTERRUPTION_UNCONFIRMED"
    assert stopped["interruption"]["confirmed"] is False
    assert server.interrupt_calls == []
    assert any(
        item.get("status") == "active_session_without_owned_turn"
        for item in stopped["interruption"]["outcomes"]
    )
    await quota.close()


@pytest.mark.asyncio
async def test_violation_during_final_reconciliation_cannot_be_overwritten(
    tmp_path: Path,
) -> None:
    server = FakeQuotaServer()
    session = SimpleNamespace(
        thread_id="thread-owned",
        execution_id="EX.01",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(session)
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")

    def violate_on_second_reconcile(runtime_session: Any, count: int) -> None:
        if count == 2:
            quota.record_violation(
                "EX.01",
                "unmanaged_child_session_observed",
                runtime_session.thread_id,
                schedule_stop=False,
            )

    server.reconcile_hook = violate_on_second_reconcile
    stopped = await quota.request_stop("EX.01", "manual_pause")
    assert stopped["status"] == "BLOCKED"
    assert stopped["interruption"]["confirmed"] is False
    assert stopped["violations"]
    await quota.close()


@pytest.mark.parametrize("fail_stage", ["reconcile", "finish"])
@pytest.mark.asyncio
async def test_storage_failure_during_reconciliation_or_final_balance_stays_unconfirmed(
    tmp_path: Path, fail_stage: str
) -> None:
    server = FakeQuotaServer()
    session = SimpleNamespace(
        thread_id="thread-owned",
        execution_id="EX.01",
        starting_turn=False,
        start_uncertain=False,
        event_continuity_valid=True,
        native_delegation_violation=False,
        active_turn_id="turn-1",
        turns={
            "turn-1": SimpleNamespace(
                turn_id="turn-1",
                client_user_message_id="client-1",
                requested_effort="low",
                status="inProgress",
                terminal_event_seen=False,
            )
        },
    )
    server.sessions.append(session)
    quota, server, _ = await _authorized_supervisor(tmp_path, server=server)
    quota.register_session(_session())
    quota.turn_start_result(_session(), "client-1", turn_id="turn-1", status="inProgress")
    if fail_stage == "reconcile":

        def fail_reconcile(*_args, **_kwargs):
            from agent_studio.storage import StorageError

            raise StorageError("simulated reconciliation persistence failure")

        quota._reconcile_persisted_session_state = fail_reconcile  # type: ignore[method-assign]
    else:
        original_update = quota.store.update

        def fail_finish_update(mutate):
            if getattr(mutate, "__name__", "") == "finish":
                from agent_studio.storage import StorageError

                raise StorageError("simulated final balance persistence failure")
            return original_update(mutate)

        quota.store.update = fail_finish_update  # type: ignore[method-assign]
    stopped = await quota.request_stop("EX.01", "manual_pause")
    assert stopped["status"] == "INTERRUPTION_UNCONFIRMED"
    assert stopped["interruption"]["confirmed"] is False
    assert quota.store.read()["executions"]["EX.01"]["status"] == "STOPPING"
    await quota.close()


@pytest.mark.asyncio
async def test_quota_snapshot_persistence_failure_closes_runtime_admission(tmp_path: Path) -> None:
    quota, server, _ = await _authorized_supervisor(tmp_path)

    def fail_update(_mutate):
        from agent_studio.storage import StorageError

        raise StorageError("simulated quota snapshot write failure")

    quota.store.update = fail_update  # type: ignore[method-assign]
    status = await quota.refresh()
    assert status["available"] is False
    assert quota._runtime_blocked_executions == {"EX.01"}
    assert server.blocked[-1] == ("EX.01", "quota_state_persistence_failed")
    await quota.close()


def _set_running(state: dict[str, Any]) -> dict[str, Any]:
    state["executions"]["EX.01"]["status"] = "RUNNING"
    return state


def test_usage_history_export_is_filtered_to_one_execution(tmp_path: Path) -> None:
    quota = QuotaSupervisor(FakeQuotaServer(), data_dir=tmp_path)
    quota._append_usage_rows(
        [
            {
                "timestamp": "2026-01-01T00:00:00Z",
                "execution_id": "EX.01",
                "bucket": "codex",
                "window": "weekly",
                "used_percent": 20.0,
                "reset_at": "2026-01-02T00:00:00Z",
                "event": "sample",
                "account_increment_observed": 0,
                "state": "READY",
            },
            {
                "timestamp": "2026-01-01T00:01:00Z",
                "execution_id": "EX.02",
                "bucket": "codex",
                "window": "weekly",
                "used_percent": 30.0,
                "reset_at": "2026-01-02T00:00:00Z",
                "event": "other_execution",
                "account_increment_observed": 10,
                "state": "READY",
            },
        ]
    )
    rows = quota.usage_history("EX.01")
    assert len(rows) == 1
    assert rows[0]["execution_id"] == "EX.01"
    assert rows[0]["used_percent"] == "20.0"
