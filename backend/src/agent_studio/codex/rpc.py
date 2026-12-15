"""Asynchronous line-delimited JSON-RPC transport for a child process."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

JsonValue = Any
ServerRequestHandler = Callable[[str, JsonValue], Awaitable[JsonValue]]


class JsonRpcError(Exception):
    """A JSON-RPC error returned by the peer."""

    def __init__(self, code: int, message: str, data: JsonValue = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class JsonRpcProtocolError(Exception):
    """The peer emitted data that is not a valid JSON-RPC message."""


class JsonRpcDisconnectedError(Exception):
    """The peer process closed its protocol stream."""


class JsonRpcTimeoutError(TimeoutError):
    """A JSON-RPC request did not receive a response in time."""


@dataclass(frozen=True)
class JsonRpcNotification:
    method: str
    params: JsonValue


class JsonRpcClient:
    """Own one JSON-RPC subprocess and multiplex its bidirectional stdio stream."""

    def __init__(
        self,
        command: tuple[str, ...],
        *,
        request_timeout: float = 30.0,
        server_request_handler: ServerRequestHandler | None = None,
        notification_queue_size: int = 256,
    ) -> None:
        if not command:
            raise ValueError("command must not be empty")
        self.command = command
        self.request_timeout = request_timeout
        self.server_request_handler = server_request_handler
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[int | str, asyncio.Future[JsonValue]] = {}
        self._next_id = 0
        self._write_lock = asyncio.Lock()
        self._notifications: asyncio.Queue[JsonRpcNotification] = asyncio.Queue(
            maxsize=notification_queue_size
        )
        self._closed = False
        self._reader_error: Exception | None = None

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None and not self._closed

    @property
    def returncode(self) -> int | None:
        return None if self._process is None else self._process.returncode

    async def start(self) -> None:
        if self._process is not None:
            raise RuntimeError("JSON-RPC process has already been started")
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=1024 * 1024,
            )
        except OSError as exc:
            raise JsonRpcDisconnectedError("Unable to start the Codex App Server process") from exc

        self._reader_task = asyncio.create_task(self._read_stdout(), name="codex-jsonrpc-reader")
        self._stderr_task = asyncio.create_task(self._drain_stderr(), name="codex-stderr-drain")

    async def request(
        self,
        method: str,
        params: JsonValue | None = None,
        *,
        timeout: float | None = None,
    ) -> JsonValue:
        process = self._require_process()
        if process.stdin is None:
            raise JsonRpcDisconnectedError("Codex App Server stdin is unavailable")

        self._next_id += 1
        request_id = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        message: dict[str, JsonValue] = {"id": request_id, "method": method}
        if params is not None:
            message["params"] = params

        try:
            await self._write(message)
            try:
                return await asyncio.wait_for(future, timeout or self.request_timeout)
            except TimeoutError as exc:
                message = f"Timed out waiting for JSON-RPC method {method}"
                raise JsonRpcTimeoutError(message) from exc
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()

    async def notify(self, method: str, params: JsonValue | None = None) -> None:
        message: dict[str, JsonValue] = {"method": method}
        if params is not None:
            message["params"] = params
        await self._write(message)

    async def next_notification(self, *, timeout: float | None = None) -> JsonRpcNotification:
        try:
            if timeout is None:
                return await self._notifications.get()
            return await asyncio.wait_for(self._notifications.get(), timeout)
        except TimeoutError as exc:
            raise JsonRpcTimeoutError("Timed out waiting for a Codex notification") from exc

    async def close(self, *, grace_period: float = 3.0) -> None:
        if self._closed:
            return
        self._closed = True
        process = self._process
        if process is not None and process.returncode is None:
            if process.stdin is not None:
                try:
                    await self._write({"method": "exit"}, allow_closed=True)
                except (BrokenPipeError, JsonRpcDisconnectedError, RuntimeError):
                    pass
            try:
                await asyncio.wait_for(process.wait(), timeout=grace_period)
            except TimeoutError:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=grace_period)
                except TimeoutError:
                    process.kill()
                    await process.wait()

        self._fail_pending(JsonRpcDisconnectedError("Codex App Server process closed"))
        tasks = [task for task in (self._reader_task, self._stderr_task) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _require_process(self) -> asyncio.subprocess.Process:
        process = self._process
        if process is None or process.returncode is not None or self._closed:
            raise JsonRpcDisconnectedError("Codex App Server is not connected")
        return process

    async def _write(self, message: Mapping[str, JsonValue], *, allow_closed: bool = False) -> None:
        process = self._process
        if process is None or process.stdin is None or process.returncode is not None:
            raise JsonRpcDisconnectedError("Codex App Server is not connected")
        if self._closed and not allow_closed:
            raise JsonRpcDisconnectedError("Codex App Server connection is closing")

        encoded = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"
        async with self._write_lock:
            try:
                process.stdin.write(encoded)
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise JsonRpcDisconnectedError("Codex App Server closed its input stream") from exc

    async def _read_stdout(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        failure: Exception | None = None
        try:
            while line := await process.stdout.readline():
                try:
                    message = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise JsonRpcProtocolError("Codex App Server emitted malformed JSON") from exc
                await self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # Fail pending requests if the stream or peer becomes unusable.
            failure = exc
            self._reader_error = exc
        finally:
            detail = "Codex App Server closed its output stream"
            self._fail_pending(failure or JsonRpcDisconnectedError(detail))

    async def _dispatch(self, message: JsonValue) -> None:
        if not isinstance(message, dict):
            raise JsonRpcProtocolError("Codex App Server emitted a non-JSON-RPC message")
        if "jsonrpc" in message and message.get("jsonrpc") != "2.0":
            raise JsonRpcProtocolError("Codex App Server used an unsupported JSON-RPC version")

        if "id" in message and ("result" in message or "error" in message):
            request_id = message["id"]
            future = self._pending.get(request_id)
            if future is None or future.done():
                return  # A timed-out request may still receive a late response.
            if "error" in message:
                error = message["error"]
                if not isinstance(error, dict) or not isinstance(error.get("code"), int):
                    future.set_exception(JsonRpcProtocolError("Invalid JSON-RPC error response"))
                    return
                future.set_exception(
                    JsonRpcError(
                        error["code"],
                        str(error.get("message", "RPC failed")),
                        error.get("data"),
                    )
                )
            else:
                future.set_result(message.get("result"))
            return

        method = message.get("method")
        if not isinstance(method, str):
            message = "Codex App Server message is missing a method or response id"
            raise JsonRpcProtocolError(message)
        params = message.get("params", {})
        if "id" in message:
            await self._handle_server_request(message["id"], method, params)
            return
        notification = JsonRpcNotification(method=method, params=params)
        if self._notifications.full():
            self._notifications.get_nowait()
        self._notifications.put_nowait(notification)

    async def _handle_server_request(
        self,
        request_id: int | str,
        method: str,
        params: JsonValue,
    ) -> None:
        if self.server_request_handler is None:
            response: dict[str, JsonValue] = {
                "id": request_id,
                "error": {"code": -32601, "message": "Unsupported server request"},
            }
        else:
            try:
                result = await self.server_request_handler(method, params)
                response = {"id": request_id, "result": result}
            except JsonRpcError as exc:
                response = {
                    "id": request_id,
                    "error": {"code": exc.code, "message": exc.message, "data": exc.data},
                }
            except Exception:
                response = {
                    "id": request_id,
                    "error": {"code": -32603, "message": "Server request handler failed"},
                }
        await self._write(response)

    async def _drain_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        try:
            while await process.stderr.read(4096):
                # Stderr is drained to avoid blocking the child, but never retained or logged.
                pass
        except asyncio.CancelledError:
            raise

    def _fail_pending(self, exc: Exception) -> None:
        for future in tuple(self._pending.values()):
            if not future.done():
                future.set_exception(type(exc)(str(exc)))
