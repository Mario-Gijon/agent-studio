from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest

from agent_studio.codex.app_server import CodexAppServer, CodexUnavailableError
from agent_studio.codex.events import EventStreamInvalidatedError
from agent_studio.codex.rpc import (
    JsonRpcClient,
    JsonRpcDisconnectedError,
    JsonRpcError,
    JsonRpcEventOverflowError,
    JsonRpcPreSendError,
    JsonRpcProtocolError,
    JsonRpcTimeoutError,
)


@pytest.mark.asyncio
async def test_handshake_and_graceful_process_close(fake_server_command: tuple[str, ...]) -> None:
    app_server = CodexAppServer(command=fake_server_command, request_timeout=1)

    await app_server.start()
    assert app_server.connected
    assert app_server.server_version == "0.175.0"

    await app_server.close()
    assert not app_server.connected


@pytest.mark.asyncio
async def test_concurrent_requests_correlate_responses_out_of_order(
    fake_server_command: tuple[str, ...],
) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    try:
        first, second = await asyncio.gather(
            client.request("test/concurrent", {"value": "first", "delay": 0.05}),
            client.request("test/concurrent", {"value": "second", "delay": 0.01}),
        )
        assert first == {"value": "first"}
        assert second == {"value": "second"}
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_pre_send_guard_rechecks_policy_after_waiting_for_transport_write_lock(
    fake_server_command: tuple[str, ...],
) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    admission_open = True

    def guard() -> None:
        if not admission_open:
            raise RuntimeError("admission closed")

    await client._write_lock.acquire()
    try:
        request = asyncio.create_task(
            client.request("test/ping", {}, before_send=guard)
        )
        for _ in range(100):
            if client.pending_count:
                break
            await asyncio.sleep(0.001)
        assert client.pending_count == 1
        admission_open = False
    finally:
        client._write_lock.release()
    try:
        with pytest.raises(JsonRpcPreSendError):
            await request
        assert client.pending_count == 0
        assert client.is_running
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_notifications_are_received_between_request_and_response(
    fake_server_command: tuple[str, ...],
) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    try:
        request = asyncio.create_task(
            client.request("test/concurrent", {"value": "interleaved", "delay": 0.05})
        )
        event = await client.next_notification(timeout=1)
        result = await request
        assert event.method == "thread/started"
        assert event.params == {"threadId": "thread-test"}
        assert result == {"value": "interleaved"}
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_incoming_server_requests_are_handled(
    fake_server_command: tuple[str, ...],
) -> None:
    handled: list[tuple[str, object]] = []

    async def handler(method: str, params: object) -> object:
        handled.append((method, params))
        return {"accepted": True}

    client = JsonRpcClient(
        fake_server_command,
        request_timeout=1,
        server_request_handler=handler,
    )
    await client.start()
    try:
        result = await client.request("test/server-request", {})
        assert handled == [("server/check", {"challenge": "ok"})]
        assert result["server_response"]["result"] == {"accepted": True}
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_incoming_request_can_issue_nested_rpc_without_blocking_reader(
    fake_server_command: tuple[str, ...],
) -> None:
    client: JsonRpcClient

    async def handler(method: str, params: object) -> object:
        nested = await client.request("test/nested-ping")
        return {"nested": nested, "method": method, "params": params}

    client = JsonRpcClient(
        fake_server_command,
        request_timeout=1,
        server_request_timeout=1,
        server_request_handler=handler,
    )
    await client.start()
    try:
        result = await client.request("test/nested-server-request")
        assert result["server_response"]["result"]["nested"]["ok"] is True
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_unknown_server_request_fails_safely(fake_server_command: tuple[str, ...]) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    try:
        response = await client.request("test/server-request")
        error = response["server_response"]["error"]
        assert error["code"] == -32601
        assert "Unsupported" in error["message"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_server_request_handler_timeout_is_bounded(
    fake_server_command: tuple[str, ...],
) -> None:
    async def slow_handler(method: str, params: object) -> object:
        await asyncio.sleep(0.1)
        return {"accepted": True}

    client = JsonRpcClient(
        fake_server_command,
        request_timeout=1,
        server_request_timeout=0.01,
        server_request_handler=slow_handler,
    )
    await client.start()
    try:
        response = await client.request("test/server-request-timeout")
        assert response["server_response"]["error"]["code"] == -32000
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_close_cancels_owned_incoming_request_tasks(
    fake_server_command: tuple[str, ...],
) -> None:
    async def slow_handler(method: str, params: object) -> object:
        await asyncio.sleep(10)
        return {"accepted": True}

    client = JsonRpcClient(
        fake_server_command,
        request_timeout=5,
        server_request_timeout=20,
        server_request_handler=slow_handler,
    )
    await client.start()
    request = asyncio.create_task(client.request("test/server-request-timeout"))
    await asyncio.sleep(0.02)
    process = client._process
    await client.close(grace_period=1)

    assert process is not None and process.returncode == 0
    assert not client._server_request_tasks
    with pytest.raises(JsonRpcDisconnectedError):
        await request


@pytest.mark.asyncio
async def test_notification_overflow_invalidates_transport_without_silent_drop(
    fake_server_command: tuple[str, ...],
) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1, notification_queue_size=2)
    await client.start()
    try:
        with pytest.raises(JsonRpcEventOverflowError):
            await client.request("test/burst", {"count": 5})
        assert client.is_running is False
        assert client.transport_error == "notification_stream_invalidated"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_stdout_disconnect_is_observable_while_child_process_stays_alive(
    fake_server_command: tuple[str, ...],
) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    process = client._process
    try:
        with pytest.raises(JsonRpcDisconnectedError):
            await client.request("test/close-stdout")
        assert process is not None and process.returncode is None
        assert client.is_running is False
        with pytest.raises(JsonRpcDisconnectedError):
            await client.request("test/ping")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_rpc_errors_are_propagated(fake_server_command: tuple[str, ...]) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    try:
        with pytest.raises(JsonRpcError, match="simulated failure") as error:
            await client.request("test/error")
        assert error.value.code == -32001
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_malformed_rpc_error_invalidates_transport(
    fake_server_command: tuple[str, ...],
) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    try:
        with pytest.raises(JsonRpcProtocolError, match="invalid JSON-RPC error"):
            await client.request("test/invalid-rpc-error")
        assert client.is_running is False
        assert client.transport_error == "protocol_stream_failed"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_timeout_removes_pending_request(fake_server_command: tuple[str, ...]) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=0.05)
    await client.start()
    try:
        with pytest.raises(JsonRpcTimeoutError):
            await client.request("test/timeout")
        assert client._pending == {}
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_malformed_protocol_fails_pending_request(
    fake_server_command: tuple[str, ...],
) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    try:
        with pytest.raises(JsonRpcProtocolError, match="malformed JSON"):
            await client.request("test/malformed")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_peer_disconnect_fails_pending_request(fake_server_command: tuple[str, ...]) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    try:
        with pytest.raises(JsonRpcDisconnectedError):
            await client.request("test/disconnect")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_close_only_terminates_owned_process(fake_server_command: tuple[str, ...]) -> None:
    client = JsonRpcClient(fake_server_command, request_timeout=1)
    await client.start()
    response = await client.request("test/ping")
    assert "jsonrpc" not in response["request_keys"]
    process = client._process
    assert process is not None

    await client.close()
    assert process.returncode == 0
    assert not client.is_running


@pytest.mark.asyncio
async def test_session_event_subscriptions_are_independent(
    fake_server_command: tuple[str, ...],
) -> None:
    app_server = CodexAppServer(command=fake_server_command, request_timeout=1)
    await app_server.start()
    with tempfile.TemporaryDirectory() as temp_dir:
        root_a_session = await app_server.create_session(Path(temp_dir), role="a")
        root_b_session = await app_server.create_session(Path(temp_dir), role="b")
    root_a = app_server.subscribe_events(root_a_session.thread_id)
    root_b = app_server.subscribe_events(root_b_session.thread_id)
    try:
        await app_server._request(
            "test/emit",
            {
                "method": "item/agentMessage/delta",
                "event": {"threadId": "unknown-thread", "item": {"id": "unknown-item"}},
            },
        )
        with pytest.raises(TimeoutError):
            await root_a.next_event(timeout=0.01)
        with pytest.raises(TimeoutError):
            await root_b.next_event(timeout=0.01)

        await app_server._request(
            "test/emit",
            {
                "method": "item/agentMessage/delta",
                "event": {"threadId": root_a_session.thread_id, "item": {"id": "item-a"}},
            },
        )
        event_a = await root_a.next_event(timeout=1)
        assert event_a.params["threadId"] == root_a_session.thread_id
        with pytest.raises(TimeoutError):
            await root_b.next_event(timeout=0.02)

        await app_server._request(
            "test/emit",
            {
                "method": "item/agentMessage/delta",
                "event": {"threadId": root_b_session.thread_id, "item": {"id": "item-b"}},
            },
        )
        event_b = await root_b.next_event(timeout=1)
        assert event_b.params["threadId"] == root_b_session.thread_id
    finally:
        app_server.unsubscribe_events(root_a)
        app_server.unsubscribe_events(root_b)
        await app_server.close()


@pytest.mark.asyncio
async def test_global_event_stream_preserves_order_and_invalidates_on_overflow(
    fake_server_command: tuple[str, ...],
) -> None:
    app_server = CodexAppServer(
        command=fake_server_command,
        request_timeout=1,
        event_queue_size=3,
    )
    await app_server.start()
    try:
        await app_server._request("test/burst", {"count": 3})
        events = [await app_server.next_event(timeout=1) for _ in range(3)]
        assert [event.params["index"] for event in events] == [0, 1, 2]

        await app_server._request("test/burst", {"count": 5})
        with pytest.raises(EventStreamInvalidatedError, match="global event stream overflowed"):
            await app_server.next_event(timeout=1)
        assert app_server._global_events.continuity_valid is False
        assert app_server.last_error == "global_event_stream_invalidated"
    finally:
        await app_server.close()


@pytest.mark.asyncio
async def test_dispatcher_failure_is_visible_and_blocks_new_work(
    fake_server_command: tuple[str, ...],
    tmp_path,
) -> None:
    app_server = CodexAppServer(command=fake_server_command, request_timeout=1)
    await app_server.start()
    session = await app_server.create_session(tmp_path)
    try:
        with pytest.raises(JsonRpcProtocolError):
            await app_server._request("test/malformed")
        await asyncio.sleep(0.02)
        assert app_server.connected is False
        assert app_server.last_error == "Codex JSON-RPC protocol failed"
        assert session.event_continuity_valid is False
        with pytest.raises(CodexUnavailableError, match="transport is unavailable"):
            await app_server.start_turn(session.thread_id, "blocked", effort="low")
    finally:
        await app_server.close()
