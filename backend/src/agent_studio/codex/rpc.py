"""Bounded asynchronous stdio transport for a single owned JSON-RPC process."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

JsonValue = Any
ServerRequestHandler = Callable[[str, JsonValue], Awaitable[JsonValue]]


class JsonRpcTransportError(RuntimeError):
    """The stdio transport cannot preserve a healthy protocol stream."""


class JsonRpcProtocolError(JsonRpcTransportError):
    """The peer emitted malformed or unsupported protocol data."""


class JsonRpcDisconnectedError(JsonRpcTransportError):
    """The peer process or its stdout reader disconnected."""


class JsonRpcEventOverflowError(JsonRpcTransportError):
    """The bounded notification stream overflowed and lost continuity."""


class JsonRpcTimeoutError(TimeoutError):
    """A JSON-RPC request did not receive a response in time."""


class JsonRpcPreSendError(RuntimeError):
    """A local policy guard rejected a request before any bytes were written."""


class JsonRpcError(RuntimeError):
    def __init__(self, code: int, message: str, data: JsonValue = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


@dataclass(frozen=True)
class JsonRpcNotification:
    method: str
    params: JsonValue
    received_monotonic: float | None = None


class JsonRpcClient:
    """Own one App Server child and multiplex its bidirectional stdio stream."""

    def __init__(
        self,
        command: tuple[str, ...],
        *,
        request_timeout: float = 30.0,
        server_request_timeout: float = 5.0,
        server_request_handler: ServerRequestHandler | None = None,
        notification_queue_size: int = 256,
        max_server_requests: int = 8,
    ) -> None:
        if not command:
            raise ValueError("command must not be empty")
        if notification_queue_size < 1 or max_server_requests < 1:
            raise ValueError("queue and server-request limits must be positive")
        self.command = command
        self.request_timeout = request_timeout
        self.server_request_timeout = server_request_timeout
        self.server_request_handler = server_request_handler
        self.max_server_requests = max_server_requests
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[int | str, asyncio.Future[JsonValue]] = {}
        self._next_id = 0
        self._write_lock = asyncio.Lock()
        self._notifications: asyncio.Queue[JsonRpcNotification] = asyncio.Queue(
            maxsize=notification_queue_size
        )
        self._notification_ready = asyncio.Event()
        self._reader_error: JsonRpcTransportError | None = None
        self._reader_finished = False
        self._closed = False
        self._close_lock = asyncio.Lock()
        self._server_request_tasks: set[asyncio.Task[None]] = set()
        self._server_request_ids: set[int | str] = set()

    @property
    def is_running(self) -> bool:
        process = self._process
        reader = self._reader_task
        return (
            process is not None
            and process.returncode is None
            and not self._closed
            and self._reader_error is None
            and reader is not None
            and not reader.done()
        )

    @property
    def returncode(self) -> int | None:
        return None if self._process is None else self._process.returncode

    @property
    def transport_error(self) -> str | None:
        return _safe_transport_error(self._reader_error)

    @property
    def pending_count(self) -> int:
        return len(self._pending)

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
        before_send: Callable[[], None] | None = None,
    ) -> JsonValue:
        self._require_healthy_process()
        self._next_id += 1
        request_id = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        message: dict[str, JsonValue] = {"id": request_id, "method": method}
        if params is not None:
            message["params"] = params

        try:
            await self._write(message, before_send=before_send)
            request_timeout = self.request_timeout if timeout is None else timeout
            try:
                return await asyncio.wait_for(future, request_timeout)
            except TimeoutError as exc:
                raise JsonRpcTimeoutError(
                    f"Timed out waiting for JSON-RPC method {method}"
                ) from exc
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()

    async def notify(self, method: str, params: JsonValue | None = None) -> None:
        self._require_healthy_process()
        message: dict[str, JsonValue] = {"method": method}
        if params is not None:
            message["params"] = params
        await self._write(message)

    async def next_notification(self, *, timeout: float | None = None) -> JsonRpcNotification:
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            if self._reader_error is not None:
                raise _copy_transport_error(self._reader_error)
            try:
                notification = self._notifications.get_nowait()
            except asyncio.QueueEmpty:
                self._notification_ready.clear()
                if not self._notifications.empty():
                    continue
                if self._reader_error is not None or self._reader_finished:
                    raise JsonRpcDisconnectedError("Codex App Server notification stream ended")
                wait_timeout = None if deadline is None else deadline - loop.time()
                if wait_timeout is not None and wait_timeout <= 0:
                    raise JsonRpcTimeoutError("Timed out waiting for a Codex notification")
                try:
                    await asyncio.wait_for(self._notification_ready.wait(), wait_timeout)
                except TimeoutError as exc:
                    raise JsonRpcTimeoutError("Timed out waiting for a Codex notification") from exc
            else:
                if self._notifications.empty():
                    self._notification_ready.clear()
                return notification

    async def close(self, *, grace_period: float = 3.0) -> None:
        async with self._close_lock:
            if self._closed:
                await self._join_owned_tasks()
                return
            self._closed = True

            request_tasks = tuple(self._server_request_tasks)
            for task in request_tasks:
                task.cancel()
            if request_tasks:
                await asyncio.gather(*request_tasks, return_exceptions=True)
            self._server_request_tasks.clear()
            self._server_request_ids.clear()

            process = self._process
            if process is not None and process.returncode is None:
                if process.stdin is not None:
                    try:
                        await self._write({"method": "exit"}, allow_closed=True)
                    except BrokenPipeError, JsonRpcDisconnectedError, RuntimeError:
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

            self._mark_reader_failed(
                JsonRpcDisconnectedError("Codex App Server process closed"),
                notify_pending=True,
            )
            await self._join_owned_tasks()

    async def _join_owned_tasks(self) -> None:
        tasks = [task for task in (self._reader_task, self._stderr_task) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _require_healthy_process(self) -> asyncio.subprocess.Process:
        process = self._process
        if self._reader_error is not None:
            raise _copy_transport_error(self._reader_error)
        if (
            process is None
            or process.returncode is not None
            or self._closed
            or self._reader_task is None
            or self._reader_task.done()
        ):
            raise JsonRpcDisconnectedError("Codex App Server transport is unavailable")
        return process

    async def _write(
        self,
        message: Mapping[str, JsonValue],
        *,
        allow_closed: bool = False,
        before_send: Callable[[], None] | None = None,
    ) -> None:
        process = self._process
        if process is None or process.stdin is None or process.returncode is not None:
            raise JsonRpcDisconnectedError("Codex App Server is not connected")
        if self._closed and not allow_closed:
            raise JsonRpcDisconnectedError("Codex App Server connection is closing")

        encoded = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"
        async with self._write_lock:
            if before_send is not None:
                try:
                    before_send()
                except Exception as exc:
                    raise JsonRpcPreSendError(
                        "local request policy rejected the JSON-RPC operation"
                    ) from exc
            try:
                process.stdin.write(encoded)
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                error = JsonRpcDisconnectedError("Codex App Server closed its input stream")
                self._mark_reader_failed(error)
                raise error from exc

    async def _read_stdout(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            self._mark_reader_failed(JsonRpcDisconnectedError("Codex stdout is unavailable"))
            self._reader_finished = True
            return
        try:
            while line := await process.stdout.readline():
                try:
                    message = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise JsonRpcProtocolError("Codex App Server emitted malformed JSON") from exc
                await self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except JsonRpcTransportError as exc:
            self._mark_reader_failed(exc)
        except Exception:
            self._mark_reader_failed(
                JsonRpcProtocolError("Codex App Server response reader failed")
            )
        finally:
            self._reader_finished = True
            if not self._closed and self._reader_error is None:
                self._mark_reader_failed(
                    JsonRpcDisconnectedError("Codex App Server closed its output stream")
                )
            self._notification_ready.set()

    async def _dispatch(self, message: JsonValue) -> None:
        if not isinstance(message, dict):
            raise JsonRpcProtocolError("Codex App Server emitted a non-JSON-RPC message")
        if "jsonrpc" in message and message.get("jsonrpc") != "2.0":
            raise JsonRpcProtocolError("Codex App Server used an unsupported JSON-RPC version")

        if "id" in message and ("result" in message or "error" in message):
            request_id = message["id"]
            if not isinstance(request_id, (int, str)) or isinstance(request_id, bool):
                raise JsonRpcProtocolError("Codex sent an invalid response id")
            if "result" in message and "error" in message:
                raise JsonRpcProtocolError("Codex sent a response with both result and error")
            error = message.get("error")
            if "error" in message and (
                not isinstance(error, dict)
                or not isinstance(error.get("code"), int)
                or isinstance(error.get("code"), bool)
            ):
                raise JsonRpcProtocolError("Codex sent an invalid JSON-RPC error response")
            future = self._pending.get(request_id)
            if future is None or future.done():
                return
            if "error" in message:
                assert isinstance(error, dict)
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
            raise JsonRpcProtocolError("Codex message is missing a method or response id")
        params = message.get("params", {})
        if not isinstance(params, (dict, list)):
            raise JsonRpcProtocolError("Codex sent invalid JSON-RPC parameters")
        if "id" in message:
            request_id = message["id"]
            if not isinstance(request_id, (int, str)) or isinstance(request_id, bool):
                raise JsonRpcProtocolError("Codex sent an invalid server-request id")
            self._schedule_server_request(request_id, method, params)
            return

        if self._reader_error is not None:
            return
        notification = JsonRpcNotification(
            method=method,
            params=params,
            received_monotonic=asyncio.get_running_loop().time(),
        )
        if self._notifications.full():
            self._mark_reader_failed(
                JsonRpcEventOverflowError(
                    "Codex notification queue overflowed; reconcile session state before continuing"
                )
            )
            return
        self._notifications.put_nowait(notification)
        self._notification_ready.set()

    def _schedule_server_request(
        self, request_id: int | str, method: str, params: JsonValue
    ) -> None:
        if self._closed:
            return
        if request_id in self._server_request_ids:
            self._mark_reader_failed(
                JsonRpcProtocolError("Codex reused an active server-request id")
            )
            return
        if len(self._server_request_tasks) >= self.max_server_requests:
            self._mark_reader_failed(
                JsonRpcEventOverflowError(
                    "Too many concurrent Codex server requests; transport continuity invalidated"
                )
            )
            return
        self._server_request_ids.add(request_id)
        task = asyncio.create_task(
            self._handle_server_request(request_id, method, params),
            name=f"codex-server-request-{request_id}",
        )
        self._server_request_tasks.add(task)
        task.add_done_callback(self._server_request_finished)

    def _server_request_finished(self, task: asyncio.Task[None]) -> None:
        self._server_request_tasks.discard(task)

    async def _handle_server_request(
        self,
        request_id: int | str,
        method: str,
        params: JsonValue,
    ) -> None:
        try:
            if self.server_request_handler is None:
                response: dict[str, JsonValue] = {
                    "id": request_id,
                    "error": {"code": -32601, "message": "Unsupported server request"},
                }
            else:
                try:
                    result = await asyncio.wait_for(
                        self.server_request_handler(method, params),
                        timeout=self.server_request_timeout,
                    )
                    response = {"id": request_id, "result": result}
                except TimeoutError:
                    response = {
                        "id": request_id,
                        "error": {"code": -32000, "message": "Server request timed out"},
                    }
                except Exception:
                    response = {
                        "id": request_id,
                        "error": {"code": -32603, "message": "Server request handler failed"},
                    }
            await self._write(response)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._mark_reader_failed(
                JsonRpcDisconnectedError("Unable to respond to a Codex server request")
            )
        finally:
            self._server_request_ids.discard(request_id)

    async def _drain_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        try:
            while await process.stderr.read(4096):
                # stderr is drained to avoid blocking; its contents are never retained or logged.
                pass
        except asyncio.CancelledError:
            raise

    def _mark_reader_failed(
        self,
        error: JsonRpcTransportError,
        *,
        notify_pending: bool = True,
    ) -> None:
        if self._reader_error is None:
            self._reader_error = error
            if notify_pending:
                self._fail_pending(error)
        self._notification_ready.set()

    def _fail_pending(self, error: JsonRpcTransportError) -> None:
        for future in tuple(self._pending.values()):
            if not future.done():
                future.set_exception(_copy_transport_error(error))


def _copy_transport_error(error: JsonRpcTransportError) -> JsonRpcTransportError:
    return type(error)(str(error))


def _safe_transport_error(error: JsonRpcTransportError | None) -> str | None:
    if error is None:
        return None
    if isinstance(error, JsonRpcEventOverflowError):
        return "notification_stream_invalidated"
    if isinstance(error, JsonRpcProtocolError):
        return "protocol_stream_failed"
    return "disconnected"
