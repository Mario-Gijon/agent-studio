from __future__ import annotations

import asyncio

import pytest

from agent_studio.codex.app_server import CodexAppServer
from agent_studio.codex.rpc import (
    JsonRpcClient,
    JsonRpcDisconnectedError,
    JsonRpcError,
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
    root_a = app_server.subscribe_events("root-a")
    root_b = app_server.subscribe_events("root-b")
    try:
        await app_server.request(
            "test/emit",
            {"method": "turn/started", "event": {"threadId": "root-a", "turn": {"id": "turn-a"}}},
        )
        event_a = await root_a.next_event(timeout=1)
        assert event_a.params["threadId"] == "root-a"
        with pytest.raises(TimeoutError):
            await root_b.next_event(timeout=0.02)

        await app_server.request(
            "test/emit",
            {"method": "turn/started", "event": {"threadId": "root-b", "turn": {"id": "turn-b"}}},
        )
        event_b = await root_b.next_event(timeout=1)
        assert event_b.params["threadId"] == "root-b"
    finally:
        app_server.unsubscribe_events(root_a)
        app_server.unsubscribe_events(root_b)
        await app_server.close()
