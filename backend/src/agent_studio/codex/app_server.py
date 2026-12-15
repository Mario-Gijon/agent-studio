"""Codex App Server lifecycle and version-pinned RPC operations."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_studio.codex.rpc import (
    JsonRpcClient,
    JsonRpcNotification,
    ServerRequestHandler,
)

CODEX_MODEL = "gpt-6-luna"
STANDARD_SERVICE_TIER = "default"
ALLOWED_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
PROTOCOL_VERSION = "0.175.0"
DEFAULT_COMMAND = ("codex", "app-server", "--listen", "stdio://")
TurnEventHandler = Callable[[JsonRpcNotification], Awaitable[None]]


class CodexUnavailableError(RuntimeError):
    """The owned App Server process is not ready for requests."""


@dataclass(frozen=True)
class NativeAgentPolicy:
    """Conservative per-thread multi-agent v2 settings for AS.01."""

    max_concurrent_threads: int = 2
    subagent_effort: str = "low"

    def as_codex_config(self) -> dict[str, Any]:
        if self.max_concurrent_threads != 2:
            raise ValueError("AS.01 limits native multi-agent sessions to two concurrent threads")
        if self.subagent_effort not in ALLOWED_EFFORTS:
            raise ValueError("unsupported subagent reasoning effort")
        return {
            "agents": {
                "default_subagent_model": CODEX_MODEL,
                "default_subagent_reasoning_effort": self.subagent_effort,
                "implementer": {
                    "description": (
                        "Complete only the assigned bounded task; do not delegate further."
                    ),
                },
            },
            "features": {
                "multi_agent_v2": {
                    "enabled": True,
                    "max_concurrent_threads_per_session": self.max_concurrent_threads,
                    "expose_spawn_agent_model_overrides": False,
                    "non_code_mode_only": False,
                }
            },
        }


class CodexEventSubscription:
    """Independent event queue for one root Codex thread and its child threads."""

    def __init__(self, root_thread_id: str, *, queue_size: int = 256) -> None:
        self.root_thread_id = root_thread_id
        self._queue: asyncio.Queue[JsonRpcNotification] = asyncio.Queue(maxsize=queue_size)

    def publish(self, event: JsonRpcNotification) -> None:
        if self._queue.full():
            self._queue.get_nowait()
        self._queue.put_nowait(event)

    async def next_event(self, *, timeout: float | None = None) -> JsonRpcNotification:
        if timeout is None:
            return await self._queue.get()
        return await asyncio.wait_for(self._queue.get(), timeout)

class CodexAppServer:
    """Owns one Codex App Server process and exposes typed domain operations."""

    def __init__(
        self,
        *,
        command: tuple[str, ...] | None = None,
        request_timeout: float = 30.0,
        startup_timeout: float = 20.0,
        native_agent_policy: NativeAgentPolicy | None = None,
        server_request_handler: ServerRequestHandler | None = None,
        client_factory: Callable[..., JsonRpcClient] = JsonRpcClient,
    ) -> None:
        override = os.environ.get("CODEX_APP_SERVER_COMMAND")
        self.command = command or (tuple(shlex.split(override)) if override else DEFAULT_COMMAND)
        if not self.command:
            raise ValueError("Codex App Server command must not be empty")
        self.request_timeout = request_timeout
        self.startup_timeout = startup_timeout
        self.native_agent_policy = native_agent_policy or NativeAgentPolicy()
        self.server_request_handler = server_request_handler
        self.client_factory = client_factory
        self._rpc: JsonRpcClient | None = None
        self._cli_version: str | None = None
        self._server_version: str | None = None
        self.last_error: str | None = None
        self._event_task: asyncio.Task[None] | None = None
        self._all_events: asyncio.Queue[JsonRpcNotification] = asyncio.Queue(maxsize=512)
        self._event_subscribers: set[CodexEventSubscription] = set()
        self._thread_roots: dict[str, str] = {}

    @property
    def connected(self) -> bool:
        return self._rpc is not None and self._rpc.is_running

    @property
    def server_version(self) -> str | None:
        return self._server_version

    @property
    def cli_version(self) -> str | None:
        return self._cli_version

    async def start(self) -> None:
        if self.connected:
            return
        rpc = self.client_factory(
            self.command,
            request_timeout=self.request_timeout,
            server_request_handler=self.server_request_handler,
        )
        self._rpc = rpc
        try:
            self._cli_version = await self._detect_cli_version()
            await rpc.start()
            response = await rpc.request(
                "initialize",
                {
                    "clientInfo": {
                        "name": "agent-studio",
                        "title": "Agent Studio",
                        "version": "0.1.0",
                    },
                    "capabilities": {"experimentalApi": True},
                },
                timeout=self.startup_timeout,
            )
            await rpc.notify("initialized")
            if isinstance(response, dict):
                server_info = response.get("serverInfo")
                if isinstance(server_info, dict) and isinstance(server_info.get("version"), str):
                    self._server_version = server_info["version"]
            self._event_task = asyncio.create_task(
                self._dispatch_events(),
                name="codex-session-event-dispatcher",
            )
            self.last_error = None
        except Exception as exc:
            self.last_error = (
                str(exc) if isinstance(exc, CodexUnavailableError) else _safe_error_message(exc)
            )
            await rpc.close()
            self._rpc = None
            raise CodexUnavailableError(self.last_error) from exc

    async def _detect_cli_version(self) -> str | None:
        if Path(self.command[0]).name not in {"codex", "codex.exe"}:
            return None
        try:
            process = await asyncio.create_subprocess_exec(
                self.command[0],
                "--version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=5)
        except (OSError, TimeoutError) as exc:
            raise CodexUnavailableError("Unable to verify the installed Codex CLI version") from exc
        match = re.search(rb"\b(\d+\.\d+\.\d+)\b", stdout)
        if process.returncode != 0 or match is None:
            raise CodexUnavailableError("Unable to verify the installed Codex CLI version")
        version = match.group(1).decode("ascii")
        if version != PROTOCOL_VERSION:
            raise CodexUnavailableError(
                f"Codex CLI {version} is incompatible; this adapter supports {PROTOCOL_VERSION}"
            )
        return version

    async def close(self) -> None:
        rpc, self._rpc = self._rpc, None
        if rpc is not None:
            await rpc.close()
        if self._event_task is not None:
            if not self._event_task.done():
                self._event_task.cancel()
            await asyncio.gather(self._event_task, return_exceptions=True)
            self._event_task = None
        self._event_subscribers.clear()
        self._thread_roots.clear()

    async def request(self, method: str, params: Any = None) -> Any:
        rpc = self._rpc
        if rpc is None or not rpc.is_running:
            raise CodexUnavailableError("Codex App Server is disconnected")
        return await rpc.request(method, params)

    async def next_event(self, *, timeout: float | None = None) -> JsonRpcNotification:
        if timeout is None:
            return await self._all_events.get()
        try:
            return await asyncio.wait_for(self._all_events.get(), timeout)
        except TimeoutError as exc:
            raise TimeoutError("Timed out waiting for a Codex event") from exc

    def subscribe_events(self, root_thread_id: str) -> CodexEventSubscription:
        if not root_thread_id.strip():
            raise ValueError("root_thread_id must not be empty")
        subscription = CodexEventSubscription(root_thread_id)
        self._event_subscribers.add(subscription)
        self._thread_roots.setdefault(root_thread_id, root_thread_id)
        return subscription

    def unsubscribe_events(self, subscription: CodexEventSubscription) -> None:
        self._event_subscribers.discard(subscription)

    async def read_account(self) -> dict[str, Any]:
        response = await self.request("account/read", {"refreshToken": False})
        return response if isinstance(response, dict) else {}

    async def read_rate_limits(self) -> dict[str, Any]:
        response = await self.request("account/rateLimits/read", {})
        return response if isinstance(response, dict) else {}

    async def list_models(self) -> list[dict[str, Any]]:
        models: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(20):
            params: dict[str, Any] = {"includeHidden": False}
            if cursor is not None:
                params["cursor"] = cursor
            response = await self.request("model/list", params)
            if not isinstance(response, dict) or not isinstance(response.get("data"), list):
                raise CodexUnavailableError("Codex returned an invalid model catalog")
            models.extend(model for model in response["data"] if isinstance(model, dict))
            cursor = response.get("nextCursor")
            if not cursor:
                return models
        raise CodexUnavailableError("Codex model catalog exceeded the supported page limit")

    async def start_thread(
        self,
        cwd: str | Path,
        *,
        ephemeral: bool = False,
        approval_policy: str = "never",
        sandbox: str = "workspace-write",
    ) -> dict[str, Any]:
        workdir = _absolute_directory(cwd)
        _validate_thread_policy(approval_policy, sandbox)
        response = await self.request(
            "thread/start",
            {
                "cwd": str(workdir),
                "runtimeWorkspaceRoots": [str(workdir)],
                "model": CODEX_MODEL,
                "allowProviderModelFallback": False,
                "serviceTier": STANDARD_SERVICE_TIER,
                "approvalPolicy": approval_policy,
                "sandbox": sandbox,
                "ephemeral": ephemeral,
                "config": self.native_agent_policy.as_codex_config(),
            },
        )
        self._verify_thread_policy(
            response,
            approval_policy=approval_policy,
            sandbox=sandbox,
        )
        thread = response.get("thread") if isinstance(response, dict) else None
        if isinstance(thread, dict) and isinstance(thread.get("id"), str):
            self._thread_roots[thread["id"]] = thread["id"]
        return response

    async def resume_thread(self, thread_id: str, cwd: str | Path) -> dict[str, Any]:
        if not thread_id.strip():
            raise ValueError("thread_id must not be empty")
        workdir = _absolute_directory(cwd)
        response = await self.request(
            "thread/resume",
            {
                "threadId": thread_id,
                "cwd": str(workdir),
                "runtimeWorkspaceRoots": [str(workdir)],
                "model": CODEX_MODEL,
                "serviceTier": STANDARD_SERVICE_TIER,
                "approvalPolicy": "never",
                "sandbox": "workspace-write",
            },
        )
        self._verify_thread_policy(
            response,
            approval_policy="never",
            sandbox="workspace-write",
        )
        thread = response.get("thread") if isinstance(response, dict) else None
        if isinstance(thread, dict) and isinstance(thread.get("id"), str):
            self._thread_roots[thread["id"]] = thread["id"]
        return response

    async def start_turn(
        self,
        thread_id: str,
        prompt: str,
        *,
        effort: str,
        approval_policy: str = "never",
    ) -> dict[str, Any]:
        if effort not in ALLOWED_EFFORTS:
            raise ValueError(f"unsupported reasoning effort: {effort}")
        _validate_approval_policy(approval_policy)
        if not thread_id.strip() or not prompt.strip():
            raise ValueError("thread_id and prompt must not be empty")
        params: dict[str, Any] = {
            "threadId": thread_id,
            "input": [{"type": "text", "text": prompt}],
            "model": CODEX_MODEL,
            "effort": effort,
            "serviceTierForTurn": STANDARD_SERVICE_TIER,
            "approvalPolicy": approval_policy,
        }
        response = await self.request("turn/start", params)
        return response if isinstance(response, dict) else {}

    async def interrupt_turn(self, thread_id: str, turn_id: str) -> dict[str, Any]:
        if not thread_id.strip() or not turn_id.strip():
            raise ValueError("thread_id and turn_id must not be empty")
        response = await self.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})
        return response if isinstance(response, dict) else {}

    async def read_thread_status(self, thread_id: str) -> dict[str, Any]:
        if not thread_id.strip():
            raise ValueError("thread_id must not be empty")
        response = await self.request(
            "thread/read",
            {"threadId": thread_id, "includeTurns": True},
        )
        thread = response.get("thread") if isinstance(response, dict) else None
        if not isinstance(thread, dict):
            raise CodexUnavailableError("Codex returned an invalid thread status")
        status = thread.get("status")
        turn_statuses = [
            turn.get("status")
            for turn in thread.get("turns", [])
            if isinstance(turn, dict) and isinstance(turn.get("status"), str)
        ]
        return {
            "thread_id": thread.get("id"),
            "thread_status": status if isinstance(status, dict) else None,
            "turn_statuses": turn_statuses,
        }

    async def stream_turn_events(
        self,
        root_thread_id: str,
        handler: TurnEventHandler,
        *,
        stop_when: Callable[[JsonRpcNotification], bool] | None = None,
        timeout: float | None = None,
    ) -> list[str]:
        """Deliver events in arrival order until a predicate matches or the stream ends."""
        methods: list[str] = []
        subscription = self.subscribe_events(root_thread_id)
        try:
            while True:
                event = await subscription.next_event(timeout=timeout)
                methods.append(event.method)
                await handler(event)
                if stop_when is not None and stop_when(event):
                    return methods
        finally:
            self.unsubscribe_events(subscription)

    async def _dispatch_events(self) -> None:
        rpc = self._rpc
        if rpc is None:
            return
        try:
            while True:
                event = await rpc.next_notification()
                root_id = self._root_for_event(event)
                if self._all_events.full():
                    self._all_events.get_nowait()
                self._all_events.put_nowait(event)
                for subscriber in tuple(self._event_subscribers):
                    if root_id is None or root_id == subscriber.root_thread_id:
                        subscriber.publish(event)
        except asyncio.CancelledError:
            raise
        except Exception:
            return

    def _root_for_event(self, event: JsonRpcNotification) -> str | None:
        params = event.params
        if not isinstance(params, dict):
            return None
        thread = params.get("thread")
        if event.method == "thread/started" and isinstance(thread, dict):
            thread_id = thread.get("id")
            parent_id = thread.get("parentThreadId")
            if isinstance(thread_id, str):
                if isinstance(parent_id, str):
                    root_id = self._thread_roots.get(parent_id, parent_id)
                else:
                    root_id = thread_id
                self._thread_roots[thread_id] = root_id
                return root_id
        thread_id = params.get("threadId")
        if not isinstance(thread_id, str) and isinstance(thread, dict):
            thread_id = thread.get("id")
        if isinstance(thread_id, str):
            return self._thread_roots.get(thread_id, thread_id)
        return None

    @staticmethod
    def _verify_thread_policy(
        response: Any,
        *,
        approval_policy: str,
        sandbox: str,
    ) -> None:
        if not isinstance(response, dict) or response.get("model") != CODEX_MODEL:
            raise CodexUnavailableError("Codex did not confirm the requested model for the thread")
        if response.get("approvalPolicy") != approval_policy:
            raise CodexUnavailableError("Codex did not confirm the requested approval policy")
        policy = response.get("sandbox")
        expected_type = {"read-only": "readOnly", "workspace-write": "workspaceWrite"}[
            sandbox
        ]
        if not isinstance(policy, dict) or policy.get("type") != expected_type:
            raise CodexUnavailableError("Codex did not confirm the requested workspace sandbox")


def _absolute_directory(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise ValueError("cwd must point to an existing directory")
    return path


def _validate_thread_policy(approval_policy: str, sandbox: str) -> None:
    _validate_approval_policy(approval_policy)
    if sandbox not in {"read-only", "workspace-write"}:
        raise ValueError("AS.01 supports only read-only or workspace-write sandbox modes")


def _validate_approval_policy(approval_policy: str) -> None:
    if approval_policy not in {"never", "on-request"}:
        raise ValueError("AS.01 supports only 'never' or 'on-request' approval policies")


def _safe_error_message(error: Exception) -> str:
    # Do not place child stderr or raw protocol payloads in API-visible errors.
    name = type(error).__name__
    if name in {"JsonRpcTimeoutError", "TimeoutError"}:
        return "Codex App Server handshake timed out"
    if name == "FileNotFoundError":
        return "Codex CLI executable was not found"
    return "Codex App Server could not be started or initialized"
