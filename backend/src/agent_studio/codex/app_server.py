"""Version-pinned Codex App Server transport and supervised session adapter."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_studio.agents.configuration import (
    EFFORT_RANK,
    AgentConfigurationError,
    AgentProfile,
    PermissionProfile,
    profile_audit,
    validate_permission_profile,
    validate_resolved_profile,
)
from agent_studio.codex.events import BoundedEventStream, EventStreamInvalidatedError
from agent_studio.codex.rpc import (
    JsonRpcClient,
    JsonRpcError,
    JsonRpcNotification,
    JsonRpcPreSendError,
    JsonRpcTimeoutError,
    JsonRpcTransportError,
    ServerRequestHandler,
)
from agent_studio.quotas import QuotaDataError, normalize_rate_limits

CODEX_MODEL = "gpt-6-luna"
STANDARD_SERVICE_TIER = "default"
ALLOWED_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
PROTOCOL_VERSION = "0.175.0"
DEFAULT_COMMAND = (
    "codex",
    "app-server",
    "--listen",
    "stdio://",
    "--disable",
    "multi_agent_v2",
    "--disable",
    "multi_agent",
)
TurnEventHandler = Callable[[JsonRpcNotification], Awaitable[None]]
SessionRegisteredHandler = Callable[["ManagedSession"], None]
TurnStartGate = Callable[..., None]
TurnStartResultHandler = Callable[["ManagedSession", str, str | None, str], None]
TurnStartDispatchGuard = Callable[["ManagedSession", str, str], None]
SessionViolationHandler = Callable[["ManagedSession", str], None]
InferencePreflightFailureHandler = Callable[["ManagedSession", str], None]
TERMINAL_TURN_STATES = frozenset({"completed", "interrupted", "failed"})
GLOBAL_METHOD_PREFIXES = ("account/", "model/", "config/", "deprecation/")


class CodexUnavailableError(RuntimeError):
    """The owned App Server process or managed session is not ready."""


class SessionPolicyError(CodexUnavailableError):
    """A managed session no longer meets its explicit execution policy."""


class SessionOwnershipError(CodexUnavailableError):
    """An operation targets a thread or turn not owned by this adapter."""


class SafeSessionReplacementRequired(SessionOwnershipError):
    """An owned idle thread is fully reconciled but cannot be resumed safely."""


class TurnStartAmbiguousError(CodexUnavailableError):
    """The server may have started a turn after the local request timed out."""


@dataclass
class ManagedTurn:
    turn_id: str
    client_user_message_id: str
    requested_effort: str
    status: str = "inProgress"
    terminal_event_seen: bool = False
    slot_token: str | None = None


@dataclass
class EscalationReservation:
    state: str
    thread_id: str
    effort: str


@dataclass
class ManagedSession:
    session_id: str
    thread_id: str
    workspace: Path
    role: str
    task_id: str | None
    approval_policy: str
    sandbox: str
    ephemeral: bool
    delegation_disable_requested: bool
    process_delegation_disable_flags_requested: bool
    model_fallback_disable_requested: bool
    policy_confirmed: bool
    agent_profile: AgentProfile | None = None
    permission_requested: PermissionProfile | None = None
    workspace_scope_confirmed: bool = False
    native_delegation_config_requested: bool = True
    native_delegation_violation: bool = False
    unmanaged_child_thread_ids: set[str] = field(default_factory=set)
    hooks_inventory_checked: bool = False
    hooks_policy_confirmed: bool = False
    hooks_policy_violation: bool = False
    configured_hook_count: int = 0
    escalation_attempted: bool = False
    escalation_state: str = "unused"
    current_effort: str | None = None
    policy_violation_before_start: bool = False
    policy_violation_during_turn: bool = False
    stop_required: bool = False
    stop_required_reason: str | None = None
    turns: dict[str, ManagedTurn] = field(default_factory=dict)
    active_turn_id: str | None = None
    start_uncertain: bool = False
    starting_turn: bool = False
    event_continuity_valid: bool = True
    state_condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    subscribers: set[CodexEventSubscription] = field(default_factory=set)
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending_turn_events: deque[JsonRpcNotification] = field(default_factory=deque)
    pre_subscription_events: deque[JsonRpcNotification] = field(default_factory=deque)
    awaiting_first_subscriber: bool = True
    pending_baseline_turn_ids: set[str] | None = None
    pending_client_message_id: str | None = None
    turn_slot_token: str | None = None


class CodexEventSubscription:
    """Bounded per-session stream. Overflow is visible and requires reconciliation."""

    def __init__(self, thread_id: str, *, queue_size: int = 256) -> None:
        self.root_thread_id = thread_id
        self._stream = BoundedEventStream(maxsize=queue_size, name="session event stream")

    def publish(self, event: JsonRpcNotification) -> None:
        self._stream.publish(event)

    def invalidate(self, reason: str) -> None:
        self._stream.invalidate(reason)

    async def next_event(self, *, timeout: float | None = None) -> JsonRpcNotification:
        return await self._stream.next_event(timeout=timeout)

    def reset_after_reconciliation(self) -> None:
        self._stream.reset_after_reconciliation()


class CodexAppServer:
    """Owns one Codex process and only operates on explicitly registered threads."""

    def __init__(
        self,
        *,
        command: tuple[str, ...] | None = None,
        request_timeout: float = 30.0,
        startup_timeout: float = 20.0,
        turn_start_timeout: float | None = None,
        server_request_handler: ServerRequestHandler | None = None,
        client_factory: Callable[..., JsonRpcClient] = JsonRpcClient,
        event_queue_size: int = 512,
        session_queue_size: int = 256,
        max_unmatched_events: int = 128,
        max_concurrent_turns: int = 2,
        turn_slot_timeout: float = 10.0,
    ) -> None:
        # Production always starts the installed Codex CLI. Tests inject their
        # transport command explicitly; an ambient environment variable must not
        # silently replace the runtime or weaken protocol-version checks.
        chosen = command or DEFAULT_COMMAND
        self.command = _with_delegation_disabled(chosen)
        if not self.command:
            raise ValueError("Codex App Server command must not be empty")
        self.request_timeout = request_timeout
        self.startup_timeout = startup_timeout
        self.turn_start_timeout = turn_start_timeout or request_timeout
        self.server_request_handler = server_request_handler
        self.client_factory = client_factory
        self.event_queue_size = event_queue_size
        self.session_queue_size = session_queue_size
        self.max_unmatched_events = max_unmatched_events
        if max_concurrent_turns < 1 or turn_slot_timeout <= 0:
            raise ValueError("turn concurrency and timeout must be positive")
        self.max_concurrent_turns = max_concurrent_turns
        self.turn_slot_timeout = turn_slot_timeout
        self._turn_slots = asyncio.BoundedSemaphore(max_concurrent_turns)
        self._rpc: JsonRpcClient | None = None
        self._cli_version: str | None = None
        self._server_version: str | None = None
        self.last_error: str | None = None
        self._event_task: asyncio.Task[None] | None = None
        self._global_events = BoundedEventStream(
            maxsize=event_queue_size, name="global event stream"
        )
        self._unmatched_events: deque[JsonRpcNotification] = deque()
        self._sessions: dict[str, ManagedSession] = {}
        self._sessions_by_local_id: dict[str, ManagedSession] = {}
        self._milestone_escalations: dict[tuple[str, str, str], EscalationReservation] = {}
        self._escalation_lock = asyncio.Lock()
        self._quota_metadata_lock = asyncio.Lock()
        self._quota_metadata_generation = 0
        self.session_registered_handler: SessionRegisteredHandler | None = None
        self.turn_start_gate: TurnStartGate | None = None
        self.turn_start_result_handler: TurnStartResultHandler | None = None
        self.turn_start_dispatch_guard: TurnStartDispatchGuard | None = None
        self.execution_effort_authorizer: Callable[..., Any] | None = None
        self.execution_effort_result_handler: Callable[..., None] | None = None
        self.execution_turn_intent_handler: Callable[..., None] | None = None
        self.execution_turn_result_handler: Callable[..., None] | None = None
        self.execution_turn_terminal_handler: Callable[..., None] | None = None
        self.execution_compaction_authorizer: Callable[..., None] | None = None
        self.execution_context_compacted_handler: Callable[..., None] | None = None
        self.session_violation_handler: SessionViolationHandler | None = None
        self.inference_preflight_failure_handler: InferencePreflightFailureHandler | None = None
        self.latest_quota_event_monotonic: float | None = None
        self._event_lock = asyncio.Lock()
        self._closing = False

    @property
    def connected(self) -> bool:
        return (
            self._rpc is not None
            and self._rpc.is_running
            and self._event_task is not None
            and not self._event_task.done()
            and not self._closing
        )

    @property
    def protocol_simulation(self) -> bool:
        """Only a test adapter can opt into the simulated execution evidence mode."""
        return False

    @property
    def server_version(self) -> str | None:
        return self._server_version

    @property
    def cli_version(self) -> str | None:
        return self._cli_version

    @property
    def transport_error(self) -> str | None:
        return None if self._rpc is None else self._rpc.transport_error

    async def start(self) -> None:
        if self.connected:
            return
        rpc = self.client_factory(
            self.command,
            request_timeout=self.request_timeout,
            server_request_handler=self.server_request_handler,
        )
        self._rpc = rpc
        self._closing = False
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
                info = response.get("serverInfo")
                if isinstance(info, dict) and isinstance(info.get("version"), str):
                    self._server_version = info["version"]
            self._event_task = asyncio.create_task(
                self._dispatch_events(), name="codex-session-event-dispatcher"
            )
            self.last_error = None
        except Exception as exc:
            self.last_error = _safe_error_message(exc)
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
        self._closing = True
        rpc, self._rpc = self._rpc, None
        if rpc is not None:
            await rpc.close()
        task, self._event_task = self._event_task, None
        if task is not None:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for session in tuple(self._sessions.values()):
            for subscription in tuple(session.subscribers):
                subscription.invalidate("owned App Server closed")
            session.subscribers.clear()
            self._release_turn_slot(session, session.turn_slot_token)
        self._sessions.clear()
        self._sessions_by_local_id.clear()
        self._global_events.close("owned App Server closed")

    async def _request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: float | None = None,
        before_send: Callable[[], None] | None = None,
    ) -> Any:
        rpc = self._rpc
        if not self.connected or rpc is None:
            self.last_error = rpc.transport_error if rpc is not None else "disconnected"
            raise CodexUnavailableError("Codex App Server transport is unavailable")
        try:
            return await rpc.request(method, params, timeout=timeout, before_send=before_send)
        except Exception:
            if not rpc.is_running:
                self.last_error = rpc.transport_error or "disconnected"
            raise

    async def read_account(self, *, timeout: float | None = None) -> dict[str, Any]:
        async with self._quota_metadata_lock:
            response = await self._request("account/read", {"refreshToken": False}, timeout=timeout)
        return response if isinstance(response, dict) else {}

    async def read_rate_limits(self, *, timeout: float | None = None) -> dict[str, Any]:
        async with self._quota_metadata_lock:
            response = await self._request("account/rateLimits/read", {}, timeout=timeout)
        return response if isinstance(response, dict) else {}

    async def read_quota_metadata(
        self, *, timeout: float | None = None
    ) -> tuple[dict[str, Any], dict[str, Any], float, int]:
        """Serialize complete account/quota reads with all individual metadata reads."""
        async with self._quota_metadata_lock:
            started = asyncio.get_running_loop().time()
            self._quota_metadata_generation += 1
            generation = self._quota_metadata_generation
            account, rate_limits = await asyncio.wait_for(
                asyncio.gather(
                    self._request("account/read", {"refreshToken": False}, timeout=timeout),
                    self._request("account/rateLimits/read", {}, timeout=timeout),
                ),
                timeout=timeout,
            )
        return (
            account if isinstance(account, dict) else {},
            rate_limits if isinstance(rate_limits, dict) else {},
            started,
            generation,
        )

    async def list_models(self) -> list[dict[str, Any]]:
        models: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(20):
            params: dict[str, Any] = {"includeHidden": False}
            if cursor is not None:
                params["cursor"] = cursor
            response = await self._request("model/list", params)
            if not isinstance(response, dict) or not isinstance(response.get("data"), list):
                raise CodexUnavailableError("Codex returned an invalid model catalog")
            models.extend(item for item in response["data"] if isinstance(item, dict))
            cursor = response.get("nextCursor")
            if not cursor:
                return models
        raise CodexUnavailableError("Codex model catalog exceeded the supported page limit")

    async def create_session(
        self,
        cwd: str | Path,
        *,
        role: str = "worker",
        ephemeral: bool = True,
        approval_policy: str = "never",
        sandbox: str = "workspace-write",
        agent_profile: AgentProfile | None = None,
        task_id: str | None = None,
        permission: PermissionProfile | None = None,
    ) -> ManagedSession:
        if agent_profile is not None:
            try:
                validate_resolved_profile(agent_profile)
            except AgentConfigurationError as exc:
                raise SessionPolicyError("resolved agent profile is not authorized") from exc
        workdir = _absolute_directory(cwd)
        if task_id is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", task_id):
            raise SessionPolicyError("task identity is invalid")
        if not role or len(role) > 40:
            raise ValueError("role must be a short non-empty label")
        if agent_profile is not None:
            if role != "worker" and role != agent_profile.role.value:
                raise SessionPolicyError("requested role differs from the resolved agent profile")
            role = agent_profile.role.value
            approval_policy = agent_profile.permission.approval_policy
            sandbox = agent_profile.permission.sandbox
            if permission is not None and permission != agent_profile.permission:
                raise SessionPolicyError("permission override differs from the resolved profile")
            permission = agent_profile.permission
            if (
                agent_profile.model != CODEX_MODEL
                or agent_profile.service_tier != STANDARD_SERVICE_TIER
            ):
                raise SessionPolicyError("agent profile model or service tier is not authorized")
            _validate_thread_policy(
                agent_profile.permission.approval_policy,
                agent_profile.permission.sandbox,
            )
            if agent_profile.role.value in {"implementer", "validator"} and task_id is None:
                raise SessionPolicyError(
                    "Implementer and Validator sessions require a task identity"
                )
            if not self._delegation_disabled_in_command():
                raise SessionPolicyError(
                    "managed role sessions require native delegation disabled at process startup"
                )
            configured_hook_count = await self._assert_no_enabled_hooks(workdir)
        else:
            configured_hook_count = 0
        if permission is None:
            permission = PermissionProfile(
                approval_policy=approval_policy,
                sandbox=sandbox,
            )
        try:
            validate_permission_profile(permission)
        except AgentConfigurationError as exc:
            raise SessionPolicyError("session permission request is not authorized") from exc
        if permission.approval_policy != approval_policy or permission.sandbox != sandbox:
            raise SessionPolicyError("session permission differs from the requested policy")
        _validate_thread_policy(approval_policy, sandbox)
        additional_roots = [str(_absolute_directory(root)) for root in permission.additional_roots]
        if str(workdir) in additional_roots:
            raise SessionPolicyError("additional writable root duplicates the workspace")
        runtime_roots = [str(workdir), *additional_roots]
        config = {
            "agents": {"enabled": False},
            "features": {
                "multi_agent_v2": {
                    "enabled": False,
                    "disable_native_tools": True,
                }
            },
        }
        if sandbox == "workspace-write":
            config["sandbox_workspace_write"] = {
                "network_access": permission.network_access,
                "writable_roots": additional_roots,
            }
        params: dict[str, Any] = {
            "cwd": str(workdir),
            "runtimeWorkspaceRoots": runtime_roots,
            "model": CODEX_MODEL,
            "allowProviderModelFallback": False,
            "serviceTier": STANDARD_SERVICE_TIER,
            "approvalPolicy": approval_policy,
            "sandbox": sandbox,
            "ephemeral": ephemeral,
            "config": config,
        }
        if agent_profile is not None:
            params["developerInstructions"] = agent_profile.developer_instructions
        response = await self._request("thread/start", params)
        thread = response.get("thread") if isinstance(response, dict) else None
        thread_id = thread.get("id") if isinstance(thread, dict) else None
        if not isinstance(thread_id, str) or not thread_id:
            raise CodexUnavailableError("Codex did not return a thread identifier")
        if thread_id in self._sessions:
            raise CodexUnavailableError(
                "Codex returned an identifier already owned by this process"
            )
        policy_error: SessionPolicyError | None = None
        try:
            confirmed = _verify_session_policy(
                response,
                thread_id=thread_id,
                workspace=workdir,
                approval_policy=approval_policy,
                sandbox=sandbox,
                network_access=permission.network_access,
                additional_roots=tuple(additional_roots),
            )
        except SessionPolicyError as exc:
            confirmed = False
            policy_error = exc
        session = ManagedSession(
            session_id=str(uuid.uuid4()),
            thread_id=thread_id,
            workspace=workdir,
            role=role,
            task_id=task_id,
            approval_policy=approval_policy,
            sandbox=sandbox,
            ephemeral=ephemeral,
            delegation_disable_requested=True,
            process_delegation_disable_flags_requested=self._delegation_disabled_in_command(),
            model_fallback_disable_requested=True,
            policy_confirmed=confirmed,
            agent_profile=agent_profile,
            permission_requested=permission,
            workspace_scope_confirmed=confirmed and sandbox != "danger-full-access",
            hooks_inventory_checked=agent_profile is not None,
            hooks_policy_confirmed=agent_profile is not None,
            configured_hook_count=configured_hook_count,
            current_effort=(agent_profile.initial_effort if agent_profile is not None else None),
        )
        if agent_profile is not None:
            async with self._escalation_lock:
                reservation = self._milestone_escalations.get(_profile_effort_key(agent_profile))
                if reservation is not None and reservation.state == "used":
                    session.current_effort = reservation.effort
                    session.escalation_attempted = True
                    session.escalation_state = "used"
        async with self._event_lock:
            self._sessions[thread_id] = session
            self._sessions_by_local_id[session.session_id] = session
            await self._replay_early_events_locked(thread_id, session)
        if agent_profile is not None and self.session_registered_handler is not None:
            try:
                self.session_registered_handler(session)
            except Exception as exc:
                session.policy_violation_before_start = True
                session.stop_required = True
                session.stop_required_reason = "execution_session_registration_failed"
                self.last_error = "execution_session_registration_failed"
                raise SessionPolicyError(
                    "managed session could not be durably associated with its execution"
                ) from exc
        if policy_error is not None:
            self.last_error = "session_policy_mismatch"
            raise SessionPolicyError(
                "Codex created a managed thread whose policy is unconfirmed; no turn was started"
            ) from policy_error
        return session

    async def create_agent_session(
        self, cwd: str | Path, profile: AgentProfile, *, task_id: str | None = None
    ) -> ManagedSession:
        """Create a fresh, owned role session from a resolved backend profile."""
        try:
            validate_resolved_profile(profile)
        except AgentConfigurationError as exc:
            raise SessionPolicyError("resolved agent profile is not authorized") from exc
        return await self.create_session(
            cwd,
            role=profile.role.value,
            ephemeral=False,
            approval_policy=profile.permission.approval_policy,
            sandbox=profile.permission.sandbox,
            agent_profile=profile,
            task_id=task_id,
        )

    async def start_thread(
        self,
        cwd: str | Path,
        *,
        ephemeral: bool = False,
        approval_policy: str = "never",
        sandbox: str = "workspace-write",
    ) -> dict[str, Any]:
        """Compatibility wrapper; the returned thread is registered as owned."""
        session = await self.create_session(
            cwd, ephemeral=ephemeral, approval_policy=approval_policy, sandbox=sandbox
        )
        return {"thread": {"id": session.thread_id}, "session_id": session.session_id}

    async def resume_session(self, thread_id: str) -> ManagedSession:
        session = self._owned_session(thread_id)
        if not session.policy_confirmed:
            raise SessionPolicyError("thread policy is unconfirmed; resume is blocked")
        if session.start_uncertain:
            raise TurnStartAmbiguousError("reconcile the pending turn before resuming this session")
        if session.agent_profile is not None:
            await self._refresh_session_hook_policy(session)
        permission = session.permission_requested or PermissionProfile(
            approval_policy=session.approval_policy,
            sandbox=session.sandbox,
        )
        runtime_roots = [str(session.workspace), *permission.additional_roots]
        config: dict[str, Any] = {
            "agents": {"enabled": False},
            "features": {
                "multi_agent_v2": {
                    "enabled": False,
                    "disable_native_tools": True,
                }
            },
        }
        if session.sandbox == "workspace-write":
            config["sandbox_workspace_write"] = {
                "network_access": permission.network_access,
                "writable_roots": list(permission.additional_roots),
            }
        params: dict[str, Any] = {
            "threadId": session.thread_id,
            "cwd": str(session.workspace),
            "runtimeWorkspaceRoots": runtime_roots,
            "model": CODEX_MODEL,
            "serviceTier": STANDARD_SERVICE_TIER,
            "approvalPolicy": session.approval_policy,
            "sandbox": session.sandbox,
            "config": config,
        }
        if session.agent_profile is not None:
            params["developerInstructions"] = session.agent_profile.developer_instructions
        response = await self._request("thread/resume", params)
        confirmed = _verify_session_policy(
            response,
            thread_id=session.thread_id,
            workspace=session.workspace,
            approval_policy=session.approval_policy,
            sandbox=session.sandbox,
            network_access=permission.network_access,
            additional_roots=permission.additional_roots,
        )
        session.policy_confirmed = confirmed
        session.process_delegation_disable_flags_requested = self._delegation_disabled_in_command()
        session.native_delegation_config_requested = True
        return session

    async def recover_agent_session(
        self,
        *,
        thread_id: str,
        session_id: str,
        workspace: str | Path,
        task_id: str,
        profile: AgentProfile,
        known_turns: dict[str, dict[str, Any]],
    ) -> ManagedSession:
        """Restore only a persisted Agent Studio session after verifying its history."""
        try:
            validate_resolved_profile(profile)
        except AgentConfigurationError as exc:
            raise SessionPolicyError("persisted role profile is no longer authorized") from exc
        root = _absolute_directory(workspace)
        existing = self._sessions.get(thread_id)
        if existing is not None:
            if (
                existing.session_id != session_id
                or existing.workspace != root
                or existing.task_id != task_id
                or existing.agent_profile is None
                or existing.agent_profile.profile_id != profile.profile_id
            ):
                raise SessionOwnershipError(
                    "persisted role session conflicts with current ownership"
                )
        if not isinstance(session_id, str) or not session_id or not isinstance(task_id, str):
            raise SessionOwnershipError("persisted role session identity is invalid")
        permission = profile.permission
        baseline = await self._request("thread/read", {"threadId": thread_id, "includeTurns": True})
        thread = baseline.get("thread") if isinstance(baseline, dict) else None
        if (
            not isinstance(thread, dict)
            or thread.get("id") != thread_id
            or thread.get("cwd") != str(root)
            or thread.get("model") != CODEX_MODEL
        ):
            raise SessionOwnershipError("persisted Codex thread identity could not be verified")
        runtime_turns = await self._list_full_turns(thread_id)
        runtime_by_id = {
            item["id"]: item
            for item in runtime_turns
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        if set(runtime_by_id) != set(known_turns):
            raise SessionOwnershipError(
                "Codex turn history differs from persisted Agent Studio ownership"
            )
        restored_turns: dict[str, ManagedTurn] = {}
        for turn_id, saved in known_turns.items():
            observed = runtime_by_id[turn_id]
            status = observed.get("status")
            if (
                status not in TERMINAL_TURN_STATES
                or saved.get("status") != status
                or not isinstance(saved.get("requested_effort"), str)
            ):
                raise TurnStartAmbiguousError("persisted role turn is not confirmed terminal")
            restored_turns[turn_id] = ManagedTurn(
                turn_id=turn_id,
                client_user_message_id=f"recovered:{turn_id}",
                requested_effort=saved["requested_effort"],
                status=status,
                terminal_event_seen=True,
            )
        if _thread_state(baseline) != "idle":
            raise TurnStartAmbiguousError("persisted Codex thread status is active or unconfirmed")
        if existing is None:
            session = ManagedSession(
                session_id=session_id,
                thread_id=thread_id,
                workspace=root,
                role=profile.role.value,
                task_id=task_id,
                approval_policy=permission.approval_policy,
                sandbox=permission.sandbox,
                ephemeral=False,
                delegation_disable_requested=True,
                process_delegation_disable_flags_requested=self._delegation_disabled_in_command(),
                model_fallback_disable_requested=True,
                # The persisted ownership record and complete thread history were
                # verified above. resume_session now rechecks the effective policy
                # against the runtime before this restored session can be used.
                policy_confirmed=True,
                agent_profile=profile,
                permission_requested=permission,
                turns=restored_turns,
                current_effort=profile.initial_effort,
            )
        else:
            session = existing
            for prior_turn in session.turns.values():
                if prior_turn.status in TERMINAL_TURN_STATES:
                    self._release_turn_slot(session, prior_turn.slot_token)
            session.turns = restored_turns
            session.active_turn_id = None
            session.start_uncertain = False
            session.current_effort = profile.initial_effort
        self._sessions[thread_id] = session
        self._sessions_by_local_id[session_id] = session
        try:
            await self.resume_session(thread_id)
        except Exception as exc:
            self._sessions.pop(thread_id, None)
            self._sessions_by_local_id.pop(session_id, None)
            try:
                latest = await self._request(
                    "thread/read", {"threadId": thread_id, "includeTurns": True}
                )
                latest_thread = latest.get("thread") if isinstance(latest, dict) else None
                if (
                    not isinstance(latest_thread, dict)
                    or latest_thread.get("id") != thread_id
                    or latest_thread.get("cwd") != str(root)
                    or latest_thread.get("model") != CODEX_MODEL
                    or _thread_state(latest) != "idle"
                ):
                    raise SessionOwnershipError("owned thread is no longer confirmed idle")
                latest_turns = await self._list_full_turns(thread_id)
                latest_by_id = {
                    turn.get("id"): turn.get("status")
                    for turn in latest_turns
                    if isinstance(turn, dict) and isinstance(turn.get("id"), str)
                }
                known_statuses = {
                    turn_id: saved.get("status") for turn_id, saved in known_turns.items()
                }
                if latest_by_id != known_statuses or any(
                    status not in TERMINAL_TURN_STATES for status in latest_by_id.values()
                ):
                    raise SessionOwnershipError(
                        "owned thread history changed while confirming a replacement"
                    )
            except Exception as reconcile_exc:
                raise SessionOwnershipError(
                    "owned thread could not be proven idle for replacement"
                ) from reconcile_exc
            raise SafeSessionReplacementRequired(
                "owned idle session could not be resumed; a fresh authorized session is required"
            ) from exc
        return session

    def record_execution_context_compacted(self, thread_id: str, source_turn_id: str) -> None:
        """Persist the source turn's successful native context recovery."""
        session = self._owned_session(thread_id)
        if (
            session.agent_profile is not None
            and self.execution_context_compacted_handler is not None
        ):
            self.execution_context_compacted_handler(session, source_turn_id)

    async def _list_full_turns(self, thread_id: str) -> list[dict[str, Any]]:
        cursor: str | None = None
        turns: list[dict[str, Any]] = []
        for _ in range(20):
            params: dict[str, Any] = {
                "threadId": thread_id,
                "itemsView": "full",
                "limit": 100,
                "sortDirection": "asc",
            }
            if cursor is not None:
                params["cursor"] = cursor
            response = await self._request("thread/turns/list", params)
            if not isinstance(response, dict) or not isinstance(response.get("data"), list):
                raise CodexUnavailableError("Codex returned an invalid persisted turn history")
            turns.extend(item for item in response["data"] if isinstance(item, dict))
            cursor = response.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                return turns
        raise CodexUnavailableError("Codex turn history exceeded the supported page limit")

    async def resume_thread(self, thread_id: str, cwd: str | Path | None = None) -> dict[str, Any]:
        session = self._owned_session(thread_id)
        if cwd is not None and _absolute_directory(cwd) != session.workspace:
            raise SessionPolicyError("thread resume workspace differs from its owned workspace")
        resumed = await self.resume_session(thread_id)
        return {"thread": {"id": resumed.thread_id}, "session_id": resumed.session_id}

    async def start_turn(
        self,
        thread_id: str,
        prompt: str,
        *,
        effort: str,
        output_schema: dict[str, Any] | None = None,
        approval_policy: str | None = None,
        escalation_reason: str | None = None,
    ) -> dict[str, Any]:
        session = self._owned_session(thread_id)
        self._assert_session_start_policy(session)
        if effort not in ALLOWED_EFFORTS:
            raise ValueError(f"unsupported reasoning effort: {effort}")
        escalation_key: tuple[str, str, str] | None = None
        is_escalation = False
        persistent_effort = (
            session.agent_profile is not None
            and session.agent_profile.execution_id is not None
            and self.execution_effort_authorizer is not None
        )
        if persistent_effort and any(
            handler is None
            for handler in (
                self.execution_effort_result_handler,
                self.execution_turn_intent_handler,
                self.execution_turn_result_handler,
            )
        ):
            raise SessionPolicyError("durable execution effort and turn tracking is unavailable")
        if session.agent_profile is not None:
            profile = session.agent_profile
            if effort not in profile.allowed_efforts:
                raise SessionPolicyError("requested effort exceeds this role and milestone profile")
            if not persistent_effort:
                escalation_key = _profile_effort_key(profile)
        if approval_policy is not None and approval_policy != session.approval_policy:
            raise SessionPolicyError(
                "turn approval policy differs from the authorized session policy"
            )
        if not prompt.strip():
            raise ValueError("prompt must not be empty")
        if output_schema is not None:
            _validate_output_schema(output_schema)

        async with session.turn_lock:
            if session.start_uncertain:
                raise TurnStartAmbiguousError("a prior turn start has an unresolved outcome")
            self._assert_session_start_policy(session)
            try:
                await asyncio.wait_for(self._turn_slots.acquire(), timeout=self.turn_slot_timeout)
            except TimeoutError as exc:
                raise SessionPolicyError(
                    "the managed turn concurrency limit is currently full"
                ) from exc
            client_message_id = str(uuid.uuid4())
            session.turn_slot_token = client_message_id
            request_maybe_active = False
            execution_effort_reserved = False
            execution_turn_intent_created = False
            turn_result_notified = False

            def notify_result(turn_id: str | None, result_status: str) -> None:
                nonlocal turn_result_notified
                turn_result_notified = True
                self._notify_turn_start_result(session, client_message_id, turn_id, result_status)

            try:
                # Revalidate after every wait. Hook state, events and available
                # quota can change while a session waits for its turn slot.
                if session.agent_profile is not None and escalation_key is not None:
                    async with self._escalation_lock:
                        is_escalation = self._validate_effort_locked(
                            session, effort, escalation_key, escalation_reason
                        )
                if session.agent_profile is not None:
                    await self._refresh_session_hook_policy(session)
                self._assert_session_start_policy(session)
                quota_read = await self._assert_inference_preconditions(session, effort)
                baseline = await self._read_thread(thread_id)
                _validate_read_thread(baseline, session)
                self._assert_session_start_policy(session)
                known_ids = _turn_ids(baseline)
                unknown_active_turn = any(
                    isinstance(item, dict)
                    and item.get("status") == "inProgress"
                    and item.get("id") not in session.turns
                    for item in baseline["thread"].get("turns", [])
                )
                if unknown_active_turn or (
                    session.ephemeral
                    and _thread_state(baseline) == "active"
                    and session.active_turn_id is None
                ):
                    session.start_uncertain = True
                    raise TurnStartAmbiguousError(
                        "thread has unowned active work; reconcile before starting"
                    )
                if session.active_turn_id is not None:
                    active = session.turns.get(session.active_turn_id)
                    if active is not None and active.status == "inProgress":
                        raise SessionPolicyError("session already has an active turn")

                # The reservation and last synchronous policy check are atomic
                # with respect to other starters on this App Server instance.
                async with self._escalation_lock:
                    self._assert_session_start_policy(session)
                    if session.agent_profile is not None and escalation_key is not None:
                        is_escalation = self._validate_effort_locked(
                            session, effort, escalation_key, escalation_reason
                        )
                    elif session.agent_profile is not None:
                        if persistent_effort:
                            self.execution_effort_authorizer(
                                session, effort, client_message_id, escalation_reason
                            )
                            execution_effort_reserved = True
                        else:
                            raise SessionPolicyError("profile effort scope is unavailable")
                    if (
                        session.agent_profile is not None
                        and persistent_effort
                        and escalation_key is None
                        and not execution_effort_reserved
                    ):
                        self.execution_effort_authorizer(
                            session, effort, client_message_id, escalation_reason
                        )
                        execution_effort_reserved = True
                    if (
                        self.execution_turn_intent_handler is not None
                        and session.agent_profile is not None
                    ):
                        self.execution_turn_intent_handler(session, client_message_id, effort)
                        execution_turn_intent_created = True
                    if is_escalation and escalation_key is not None:
                        self._milestone_escalations[escalation_key] = EscalationReservation(
                            state="reserved", thread_id=thread_id, effort=effort
                        )
                        session.escalation_attempted = True
                        session.escalation_state = "reserved"
                    if self.turn_start_gate is None:
                        raise SessionPolicyError(
                            "managed turn budget gate is unavailable; inference is disabled"
                        )
                    if self.turn_start_dispatch_guard is None:
                        raise SessionPolicyError(
                            "managed turn dispatch guard is unavailable; inference is disabled"
                        )
                    raw_limits, quota_read_started, quota_read_generation = quota_read
                    self.turn_start_gate(
                        session,
                        effort,
                        raw_limits,
                        client_message_id,
                        read_started=quota_read_started,
                        read_generation=quota_read_generation,
                    )
                    params = {
                        "threadId": thread_id,
                        "input": [{"type": "text", "text": prompt}],
                        "model": CODEX_MODEL,
                        "effort": effort,
                        "serviceTierForTurn": STANDARD_SERVICE_TIER,
                        "approvalPolicy": session.approval_policy,
                        "clientUserMessageId": client_message_id,
                    }
                    if output_schema is not None:
                        params["outputSchema"] = output_schema
                    session.starting_turn = True

                # From here, cancellation or transport loss is ambiguous. Keep
                # the slot and any escalation reservation until reconciliation.
                request_maybe_active = True
                try:
                    response = await self._request(
                        "turn/start",
                        params,
                        timeout=self.turn_start_timeout,
                        before_send=lambda: self.turn_start_dispatch_guard(
                            session, effort, client_message_id
                        ),
                    )
                except JsonRpcPreSendError as exc:
                    session.starting_turn = False
                    notify_result(None, "rejected_confirmed")
                    self._reject_escalation(session, escalation_key)
                    self._release_turn_slot(session, client_message_id)
                    request_maybe_active = False
                    raise SessionPolicyError(
                        "execution admission closed before turn/start was sent"
                    ) from exc
                except (JsonRpcTimeoutError, JsonRpcTransportError) as exc:
                    self._mark_ambiguous_start(session, known_ids, client_message_id)
                    self._mark_escalation_ambiguous(session, escalation_key, effort)
                    notify_result(None, "ambiguous")
                    await self._reconcile_ambiguous_start(session, known_ids, client_message_id)
                    raise TurnStartAmbiguousError(
                        "turn/start transport ended ambiguously; outcome was reconciled "
                        "and not retried"
                    ) from exc
                except asyncio.CancelledError:
                    self._mark_ambiguous_start(session, known_ids, client_message_id)
                    self._mark_escalation_ambiguous(session, escalation_key, effort)
                    notify_result(None, "ambiguous")
                    try:
                        await asyncio.shield(
                            self._reconcile_ambiguous_start(session, known_ids, client_message_id)
                        )
                    except Exception as exc:
                        self.last_error = _safe_error_message(exc)
                    raise
                except JsonRpcError:
                    session.starting_turn = False
                    notify_result(None, "rejected_confirmed")
                    self._reject_escalation(session, escalation_key)
                    self._release_turn_slot(session, client_message_id)
                    request_maybe_active = False
                    raise
                turn = response.get("turn") if isinstance(response, dict) else None
                turn_id = turn.get("id") if isinstance(turn, dict) else None
                status = turn.get("status") if isinstance(turn, dict) else None
                if not isinstance(turn_id, str) or status not in {
                    "inProgress",
                    *TERMINAL_TURN_STATES,
                }:
                    self._mark_ambiguous_start(session, known_ids, client_message_id)
                    self._mark_escalation_ambiguous(session, escalation_key, effort)
                    notify_result(None, "ambiguous")
                    await self._reconcile_ambiguous_start(session, known_ids, client_message_id)
                    raise TurnStartAmbiguousError("Codex returned an invalid turn start response")
                if turn_id in session.turns:
                    self._mark_ambiguous_start(session, known_ids, client_message_id)
                    self._mark_escalation_ambiguous(session, escalation_key, effort)
                    notify_result(None, "ambiguous")
                    await self._reconcile_ambiguous_start(session, known_ids, client_message_id)
                    raise TurnStartAmbiguousError("Codex reused a turn identifier")
                if is_escalation:
                    self._mark_escalation_used(session, escalation_key, effort)
                elif session.agent_profile is not None:
                    session.current_effort = effort
                record = ManagedTurn(
                    turn_id=turn_id,
                    client_user_message_id=client_message_id,
                    requested_effort=effort,
                    status=status,
                    slot_token=client_message_id,
                )
                session.turns[turn_id] = record
                session.active_turn_id = turn_id if status == "inProgress" else None
                session.starting_turn = False
                session.start_uncertain = False
                session.pending_baseline_turn_ids = None
                session.pending_client_message_id = None
                notify_result(turn_id, status)
                await self._replay_early_turn_events(session, turn_id)
                if record.status in TERMINAL_TURN_STATES:
                    self._release_turn_slot(session, record.slot_token)
                return {
                    "thread_id": thread_id,
                    "turn_id": turn_id,
                    "status": record.status,
                    "requested_model": CODEX_MODEL,
                    "requested_effort": effort,
                    "effective_effort_confirmed": False,
                    "service_tier": STANDARD_SERVICE_TIER,
                    "profile_id": (
                        session.agent_profile.profile_id
                        if session.agent_profile is not None
                        else None
                    ),
                    "escalation_reason": (escalation_reason if is_escalation else None),
                }
            except BaseException:
                if execution_turn_intent_created and not turn_result_notified:
                    notify_result(
                        None,
                        "ambiguous" if request_maybe_active else "rejected_confirmed",
                    )
                if not request_maybe_active:
                    self._reject_escalation(session, escalation_key)
                    self._release_turn_slot(session, client_message_id)
                raise

    def _notify_turn_start_result(
        self,
        session: ManagedSession,
        client_message_id: str,
        turn_id: str | None,
        status: str,
    ) -> None:
        callbacks: list[Callable[[], None]] = []
        if self.turn_start_result_handler is not None:
            callbacks.append(
                lambda: self.turn_start_result_handler(session, client_message_id, turn_id, status)
            )
        if session.agent_profile is not None and self.execution_effort_result_handler is not None:
            effort_outcome = (
                "ambiguous"
                if status == "ambiguous"
                else "rejected_confirmed"
                if turn_id is None
                else "accepted"
            )
            callbacks.append(
                lambda: self.execution_effort_result_handler(
                    session, client_message_id, effort_outcome
                )
            )
        if session.agent_profile is not None and self.execution_turn_result_handler is not None:
            callbacks.append(
                lambda: self.execution_turn_result_handler(
                    session, client_message_id, turn_id, status
                )
            )
        errors: list[Exception] = []
        for callback in callbacks:
            try:
                callback()
            except Exception as exc:
                errors.append(exc)
        if errors:
            exc = errors[0]
            session.start_uncertain = True
            session.stop_required = True
            session.stop_required_reason = "turn_start_persistence_failed"
            self.last_error = "turn_start_persistence_failed"
            if self.session_violation_handler is not None:
                self.session_violation_handler(session, "turn_start_persistence_failed")
            raise TurnStartAmbiguousError(
                "turn outcome could not be persisted and requires reconciliation"
            ) from exc

    def record_execution_turn_terminal(self, thread_id: str, turn_id: str, status: str) -> None:
        """Persist a terminal role turn before the executor interprets its output."""
        session = self._owned_session(thread_id)
        if status not in TERMINAL_TURN_STATES:
            raise SessionPolicyError("Codex terminal turn status is invalid")
        if self.execution_turn_terminal_handler is not None and session.agent_profile is not None:
            self.execution_turn_terminal_handler(session, turn_id, status)

    def _assert_session_start_policy(self, session: ManagedSession) -> None:
        if not session.policy_confirmed or not session.delegation_disable_requested:
            raise SessionPolicyError(
                "session policy is not confirmed or delegation is not disabled"
            )
        if (
            not session.process_delegation_disable_flags_requested
            or not session.native_delegation_config_requested
        ):
            raise SessionPolicyError("native delegation disable settings were not requested")
        if session.agent_profile is not None and (
            not session.hooks_inventory_checked
            or not session.hooks_policy_confirmed
            or session.hooks_policy_violation
        ):
            raise SessionPolicyError("session hook inventory is not verified safe")
        if session.native_delegation_violation:
            raise SessionPolicyError("unmanaged child session observed; role policy is blocked")
        if session.policy_violation_before_start or session.stop_required:
            raise SessionPolicyError("session has a sticky policy violation requiring review")
        if not session.event_continuity_valid:
            raise SessionPolicyError("session event continuity needs state reconciliation")

    def _mark_escalation_ambiguous(
        self,
        session: ManagedSession,
        key: tuple[str, str, str] | None,
        effort: str,
    ) -> None:
        if key is None:
            return
        reservation = self._milestone_escalations.get(key)
        if reservation is not None and reservation.thread_id == session.thread_id:
            reservation.state = "ambiguous"
            reservation.effort = effort
            session.escalation_attempted = True
            session.escalation_state = "ambiguous"

    def _refresh_current_effort_locked(
        self,
        session: ManagedSession,
        key: tuple[str, str, str],
    ) -> str:
        """Synchronize a role's current effort from its shared backend reservation.

        Caller must hold ``_escalation_lock`` so parallel sessions cannot observe
        an older effort while another session is reserving or using an escalation.
        """
        profile = session.agent_profile
        if profile is None:
            raise SessionPolicyError("session has no authorized reasoning profile")
        reservation = self._milestone_escalations.get(key)
        if reservation is not None:
            if reservation.state == "used":
                if EFFORT_RANK[reservation.effort] > EFFORT_RANK[profile.max_effort]:
                    raise SessionPolicyError("stored reasoning effort exceeds the profile maximum")
                if (
                    session.current_effort is None
                    or EFFORT_RANK[reservation.effort] > EFFORT_RANK[session.current_effort]
                ):
                    session.current_effort = reservation.effort
                session.escalation_attempted = True
                session.escalation_state = "used"
            elif reservation.state in {"reserved", "ambiguous"}:
                session.escalation_attempted = True
                session.escalation_state = reservation.state
        return session.current_effort or profile.initial_effort

    def _validate_effort_locked(
        self,
        session: ManagedSession,
        effort: str,
        key: tuple[str, str, str],
        escalation_reason: str | None,
    ) -> bool:
        current_effort = self._refresh_current_effort_locked(session, key)
        if EFFORT_RANK[effort] < EFFORT_RANK[current_effort]:
            raise SessionPolicyError(
                "reasoning downgrade below the current authorized effort is not permitted"
            )
        is_escalation = EFFORT_RANK[effort] > EFFORT_RANK[current_effort]
        if is_escalation and (
            not isinstance(escalation_reason, str)
            or len(escalation_reason) > 500
            or len(escalation_reason.strip()) < 12
        ):
            raise SessionPolicyError("reasoning escalation requires a concise justification")
        if not is_escalation and escalation_reason is not None:
            raise SessionPolicyError("escalation reason supplied without an escalation")
        reservation = self._milestone_escalations.get(key)
        if reservation is not None and reservation.state in {"reserved", "ambiguous"}:
            raise SessionPolicyError(
                "role effort change is reserved or ambiguous; reconcile before starting"
            )
        if is_escalation and (session.escalation_attempted or reservation is not None):
            raise SessionPolicyError(
                "role already used or reserved its milestone reasoning escalation"
            )
        return is_escalation

    def _reject_escalation(self, session: ManagedSession, key: tuple[str, str, str] | None) -> None:
        if key is None:
            return
        reservation = self._milestone_escalations.get(key)
        if reservation is not None and reservation.thread_id == session.thread_id:
            if reservation.state == "reserved":
                self._milestone_escalations.pop(key, None)
                session.escalation_attempted = False
                session.escalation_state = "rejected_confirmed"

    def _mark_escalation_used(
        self,
        session: ManagedSession,
        key: tuple[str, str, str] | None,
        effort: str,
    ) -> None:
        if key is None:
            return
        reservation = self._milestone_escalations.get(key)
        if reservation is not None and reservation.thread_id == session.thread_id:
            reservation.state = "used"
            reservation.effort = effort
        session.escalation_attempted = True
        session.escalation_state = "used"
        session.current_effort = effort

    def _reconcile_session_escalation(self, session: ManagedSession) -> None:
        if session.agent_profile is None:
            return
        key = _profile_effort_key(session.agent_profile)
        reservation = self._milestone_escalations.get(key)
        if reservation is not None and reservation.thread_id == session.thread_id:
            self._mark_escalation_used(session, key, reservation.effort)

    def _record_policy_violation(self, session: ManagedSession, reason: str) -> None:
        active = session.starting_turn or (
            session.active_turn_id is not None
            and session.turns.get(session.active_turn_id) is not None
            and session.turns[session.active_turn_id].status == "inProgress"
        )
        if active:
            session.policy_violation_during_turn = True
            session.stop_required = True
            session.stop_required_reason = reason
        else:
            session.policy_violation_before_start = True
        if self.session_violation_handler is not None:
            self.session_violation_handler(session, reason)

    async def interrupt_turn(
        self,
        thread_id: str,
        turn_id: str,
        *,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        session = self._owned_session(thread_id)
        turn = session.turns.get(turn_id)
        if turn is None:
            raise SessionOwnershipError("turn is not owned by this Agent Studio session")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if turn.status in TERMINAL_TURN_STATES:
            read = await self._read_thread(thread_id)
            observed = _turn_status(read, turn_id)
            if observed in TERMINAL_TURN_STATES:
                self._release_turn_slot(session, turn.slot_token)
            return _cancel_result(
                turn,
                observed,
                event_required=True,
                thread_state=_thread_state(read),
                ephemeral=session.ephemeral,
            )
        response = await self._request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})
        accepted = isinstance(response, dict)
        deadline = asyncio.get_running_loop().time() + timeout
        async with session.state_condition:
            while not turn.terminal_event_seen and session.event_continuity_valid:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    await asyncio.wait_for(session.state_condition.wait(), remaining)
                except TimeoutError:
                    break
        read_status: str | None = None
        thread_state: str | None = None
        try:
            read = await self._read_thread(thread_id)
            read_status = _turn_status(read, turn_id)
            thread_state = _thread_state(read)
            _validate_read_thread(read, session)
        except CodexUnavailableError, SessionPolicyError:
            pass
        if read_status in TERMINAL_TURN_STATES:
            turn.status = read_status
            self._release_turn_slot(session, turn.slot_token)
            if session.active_turn_id == turn_id:
                session.active_turn_id = None
        target_not_active = read_status in TERMINAL_TURN_STATES or (
            session.ephemeral and thread_state == "idle"
        )
        if target_not_active and session.active_turn_id == turn_id:
            session.active_turn_id = None
            if turn.status == "inProgress" and not turn.terminal_event_seen:
                turn.status = "terminalUnknown"
            self._release_turn_slot(session, turn.slot_token)
        if not (turn.terminal_event_seen and target_not_active):
            session.event_continuity_valid = False
            for subscription in tuple(session.subscribers):
                subscription.invalidate(
                    "cancellation lacks matching terminal event; reconcile state"
                )
        return {
            "thread_id": thread_id,
            "turn_id": turn_id,
            "interrupt_request_accepted": accepted,
            "terminal_event_seen": turn.terminal_event_seen,
            "terminal_status": turn.status if turn.status in TERMINAL_TURN_STATES else None,
            "thread_read_status": read_status,
            "thread_status": thread_state,
            "target_turn_not_active": target_not_active,
            "confirmed": (
                accepted
                and turn.terminal_event_seen
                and turn.status == "interrupted"
                and target_not_active
                and (session.ephemeral or read_status == "interrupted")
            ),
        }

    async def session_status(self, thread_id: str) -> dict[str, Any]:
        session = self._owned_session(thread_id)
        response = await self._read_thread(thread_id)
        _validate_read_thread(response, session)
        thread = response["thread"]
        turns = thread.get("turns", [])
        statuses: list[dict[str, Any]] = []
        for item in turns:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            status = item.get("status")
            statuses.append({"turn_id": item["id"], "status": status})
            record = session.turns.get(item["id"])
            if record and isinstance(status, str) and status in TERMINAL_TURN_STATES:
                record.status = status
                self._release_turn_slot(session, record.slot_token)
                if session.active_turn_id == item["id"]:
                    session.active_turn_id = None
            elif status == "inProgress" and record is None:
                session.start_uncertain = True
                session.active_turn_id = item["id"]
        if session.ephemeral and not turns:
            statuses = [
                {"turn_id": item.turn_id, "status": item.status} for item in session.turns.values()
            ]
            state = _thread_state(response)
            if state == "active" and session.active_turn_id is None:
                session.start_uncertain = True
            elif state == "idle" and session.active_turn_id is not None:
                active = session.turns.get(session.active_turn_id)
                if active is not None and active.status == "inProgress":
                    active.status = "terminalUnknown"
                    session.active_turn_id = None
                    session.event_continuity_valid = False
                    self._release_turn_slot(session, active.slot_token)
        return {
            "session_id": session.session_id,
            "thread_id": thread_id,
            "role": session.role,
            "task_id": session.task_id,
            "workspace": str(session.workspace),
            "thread_status": thread.get("status"),
            "turns": statuses,
            "active_turn_id": session.active_turn_id,
            "event_continuity_valid": session.event_continuity_valid,
            "execution_policy_confirmed": session.policy_confirmed,
            "workspace_scope_confirmed": session.workspace_scope_confirmed,
            "approval_policy_requested": session.approval_policy,
            "sandbox_requested": session.sandbox,
            "full_access_mode_confirmed": (
                session.policy_confirmed and session.sandbox == "danger-full-access"
            ),
            "network_access_requested": (
                session.permission_requested.network_access
                if session.permission_requested is not None
                else False
            ),
            "network_access_confirmed": (
                session.policy_confirmed and session.sandbox != "danger-full-access"
            ),
            "network_access_effective": (
                session.permission_requested.network_access
                if session.policy_confirmed and session.sandbox != "danger-full-access"
                else None
            ),
            "additional_roots_requested": (
                list(session.permission_requested.additional_roots)
                if session.permission_requested is not None
                else []
            ),
            "additional_roots_confirmed": (
                session.policy_confirmed and session.sandbox != "danger-full-access"
            ),
            "additional_roots_effective": (
                list(session.permission_requested.additional_roots)
                if session.policy_confirmed
                and session.sandbox != "danger-full-access"
                and session.permission_requested is not None
                else None
            ),
            "delegation_disable_requested": session.delegation_disable_requested,
            "native_delegation_disable_confirmed": False,
            "native_delegation_behavior_tested": False,
            "native_delegation_violation": session.native_delegation_violation,
            "process_delegation_disable_flags_requested": (
                session.process_delegation_disable_flags_requested
            ),
            "native_delegation_config_requested": session.native_delegation_config_requested,
            "hooks_inventory_checked": session.hooks_inventory_checked,
            "hooks_policy_confirmed": session.hooks_policy_confirmed,
            "hooks_policy_violation": session.hooks_policy_violation,
            "configured_hook_count": session.configured_hook_count,
            "model_fallback_disable_requested": session.model_fallback_disable_requested,
            "model_fallback_disable_confirmed": False,
            "agent_profile": (
                profile_audit(session.agent_profile) if session.agent_profile is not None else None
            ),
            "agent_profile_confirmed": False,
            "requested_effort": (
                session.turns[session.active_turn_id].requested_effort
                if session.active_turn_id in session.turns
                else None
            ),
            "effective_effort_confirmed": False,
            "escalation_attempted": session.escalation_attempted,
            "escalation_state": session.escalation_state,
            "current_effort_requested": session.current_effort,
            "policy_violation_before_start": session.policy_violation_before_start,
            "policy_violation_during_turn": session.policy_violation_during_turn,
            "stop_required": session.stop_required,
            "stop_required_reason": session.stop_required_reason,
        }

    def subscribe_events(self, thread_id: str) -> CodexEventSubscription:
        session = self._owned_session(thread_id)
        subscription = CodexEventSubscription(thread_id, queue_size=self.session_queue_size)
        session.subscribers.add(subscription)
        if session.awaiting_first_subscriber:
            session.awaiting_first_subscriber = False
            while session.pre_subscription_events:
                subscription.publish(session.pre_subscription_events.popleft())
        if not session.event_continuity_valid:
            subscription.invalidate("session event continuity needs reconciliation")
        return subscription

    def unsubscribe_events(self, subscription: CodexEventSubscription) -> None:
        session = self._sessions.get(subscription.root_thread_id)
        if session is not None:
            session.subscribers.discard(subscription)

    async def next_event(self, *, timeout: float | None = None) -> JsonRpcNotification:
        return await self._global_events.next_event(timeout=timeout)

    @property
    def quota_event_received_monotonic(self) -> float | None:
        return self.latest_quota_event_monotonic

    def reset_global_event_stream(self) -> None:
        """Reset global continuity only after a full quota snapshot reconciles it."""
        self._global_events.reset_after_reconciliation()
        if self.last_error == "global_event_stream_invalidated":
            self.last_error = None

    def managed_sessions_for_execution(self, execution_id: str) -> tuple[ManagedSession, ...]:
        return tuple(
            session
            for session in self._sessions.values()
            if session.agent_profile is not None
            and session.agent_profile.execution_id == execution_id
        )

    def managed_execution_ids(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    session.agent_profile.execution_id
                    for session in self._sessions.values()
                    if session.agent_profile is not None
                    and isinstance(session.agent_profile.execution_id, str)
                }
            )
        )

    def block_execution_starts(self, execution_id: str, reason: str) -> None:
        for session in self.managed_sessions_for_execution(execution_id):
            session.stop_required = True
            session.stop_required_reason = reason

    def resume_execution_starts(self, execution_id: str) -> None:
        for session in self.managed_sessions_for_execution(execution_id):
            if (
                session.native_delegation_violation
                or session.hooks_policy_violation
                or session.policy_violation_before_start
                or session.policy_violation_during_turn
            ):
                raise SessionPolicyError("critical session policy violation blocks resumption")
        for session in self.managed_sessions_for_execution(execution_id):
            session.stop_required = False
            session.stop_required_reason = None

    async def stream_turn_events(
        self,
        root_thread_id: str,
        handler: TurnEventHandler,
        *,
        stop_when: Callable[[JsonRpcNotification], bool] | None = None,
        timeout: float | None = None,
    ) -> list[str]:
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

    async def read_thread_status(self, thread_id: str) -> dict[str, Any]:
        session = self._owned_session(thread_id)
        response = await self._read_thread(thread_id)
        _validate_read_thread(response, session)
        thread = response["thread"]
        thread_turns = thread.get("turns", [])
        if session.ephemeral and not thread_turns:
            turn_statuses = [
                {"turn_id": item.turn_id, "status": item.status} for item in session.turns.values()
            ]
        else:
            turn_statuses = [
                {"turn_id": item["id"], "status": item.get("status")}
                for item in thread_turns
                if isinstance(item, dict) and isinstance(item.get("id"), str)
            ]
        return {
            "thread_id": thread_id,
            "thread_status": thread.get("status")
            if isinstance(thread.get("status"), dict)
            else None,
            "turn_statuses": turn_statuses,
        }

    async def read_turn(self, thread_id: str, turn_id: str) -> dict[str, Any] | None:
        """Read one persisted turn with its complete items using the 0.175.0 contract."""
        self._owned_session(thread_id)
        if not isinstance(turn_id, str) or not turn_id:
            raise SessionOwnershipError("turn identity is invalid")
        cursor: str | None = None
        for _ in range(20):
            params: dict[str, Any] = {
                "threadId": thread_id,
                "itemsView": "full",
                "limit": 100,
                "sortDirection": "desc",
            }
            if cursor is not None:
                params["cursor"] = cursor
            response = await self._request("thread/turns/list", params)
            if not isinstance(response, dict) or not isinstance(response.get("data"), list):
                raise CodexUnavailableError("Codex returned an invalid turn history page")
            for turn in response["data"]:
                if isinstance(turn, dict) and turn.get("id") == turn_id:
                    return turn
            cursor = response.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                return None
        raise CodexUnavailableError("Codex turn history exceeded the supported page limit")

    async def compact_session(
        self, thread_id: str, *, source_turn_id: str, effort: str, timeout: float = 30.0
    ) -> None:
        """Use the 0.175.0 native compaction request under the ordinary inference gate."""
        session = self._owned_session(thread_id)
        self._assert_session_start_policy(session)
        if (
            session.agent_profile is None
            or not session.agent_profile.execution_id
            or self.execution_compaction_authorizer is None
            or self.execution_effort_authorizer is None
            or self.execution_effort_result_handler is None
            or self.execution_turn_intent_handler is None
            or self.execution_turn_result_handler is None
            or self.turn_start_gate is None
            or self.turn_start_dispatch_guard is None
        ):
            raise SessionPolicyError("authorized durable context recovery is unavailable")
        if effort not in session.agent_profile.allowed_efforts:
            raise SessionPolicyError("context recovery effort is outside the authorized profile")
        if not isinstance(source_turn_id, str) or not source_turn_id:
            raise SessionPolicyError("context recovery has no source turn identity")
        async with session.turn_lock:
            if (
                session.start_uncertain
                or session.starting_turn
                or session.active_turn_id is not None
            ):
                raise TurnStartAmbiguousError("reconcile role session before context compaction")
            try:
                await asyncio.wait_for(self._turn_slots.acquire(), timeout=self.turn_slot_timeout)
            except TimeoutError as exc:
                raise SessionPolicyError("context recovery concurrency limit is full") from exc
            operation_id = str(uuid.uuid4())
            subscription = self.subscribe_events(thread_id)
            intent_created = False
            request_sent = False
            try:
                self._assert_session_start_policy(session)
                self.execution_compaction_authorizer(session, source_turn_id)
                quota_read = await self._assert_inference_preconditions(session, effort)
                self._assert_session_start_policy(session)
                self.execution_effort_authorizer(session, effort, operation_id, None)
                self.execution_turn_intent_handler(
                    session, operation_id, effort, operation_kind="compaction"
                )
                intent_created = True
                raw_limits, read_started, read_generation = quota_read
                self.turn_start_gate(
                    session,
                    effort,
                    raw_limits,
                    operation_id,
                    read_started=read_started,
                    read_generation=read_generation,
                )
                self._assert_session_start_policy(session)
                request_sent = True
                await self._request(
                    "thread/compact/start",
                    {"threadId": thread_id},
                    timeout=timeout,
                    before_send=lambda: self.turn_start_dispatch_guard(
                        session, effort, operation_id
                    ),
                )
                deadline = asyncio.get_running_loop().time() + timeout
                while True:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise TimeoutError("native compaction terminal event timed out")
                    event = await subscription.next_event(timeout=remaining)
                    params = event.params if isinstance(event.params, dict) else {}
                    if (
                        event.method == "thread/compacted"
                        and params.get("threadId") == thread_id
                        and params.get("turnId") == source_turn_id
                    ):
                        self._notify_turn_start_result(session, operation_id, None, "completed")
                        return
                    turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
                    if (
                        event.method == "turn/completed"
                        and turn.get("id") == source_turn_id
                        and _contains_context_compaction(turn)
                    ):
                        self._notify_turn_start_result(session, operation_id, None, "completed")
                        return
            except EventStreamInvalidatedError as exc:
                await self.reconcile_session(thread_id)
                try:
                    turn = await self.read_turn(thread_id, source_turn_id)
                except Exception:
                    turn = None
                if isinstance(turn, dict) and _contains_context_compaction(turn):
                    self._notify_turn_start_result(session, operation_id, None, "completed")
                    return
                if intent_created:
                    self._notify_turn_start_result(session, operation_id, None, "ambiguous")
                session.start_uncertain = True
                session.stop_required = True
                session.stop_required_reason = "context_compaction_outcome_ambiguous"
                raise TurnStartAmbiguousError(
                    "native context compaction outcome remains ambiguous"
                ) from exc
            except (JsonRpcTimeoutError, JsonRpcTransportError, TimeoutError) as exc:
                if intent_created:
                    self._notify_turn_start_result(session, operation_id, None, "ambiguous")
                session.start_uncertain = True
                session.stop_required = True
                session.stop_required_reason = "context_compaction_outcome_ambiguous"
                raise TurnStartAmbiguousError(
                    "native context compaction outcome remains ambiguous"
                ) from exc
            except JsonRpcPreSendError:
                if intent_created:
                    self._notify_turn_start_result(
                        session, operation_id, None, "rejected_confirmed"
                    )
                raise
            except JsonRpcError:
                if intent_created:
                    self._notify_turn_start_result(
                        session, operation_id, None, "rejected_confirmed"
                    )
                raise
            except BaseException:
                if intent_created and not request_sent:
                    self._notify_turn_start_result(
                        session, operation_id, None, "rejected_confirmed"
                    )
                raise
            finally:
                self.unsubscribe_events(subscription)
                self._turn_slots.release()

    async def reconcile_session(self, thread_id: str) -> dict[str, Any]:
        session = self._owned_session(thread_id)
        response = await self._read_thread(thread_id)
        _validate_read_thread(response, session)
        thread = response["thread"]
        known: set[str] = set()
        for item in thread.get("turns", []):
            if not isinstance(item, dict):
                continue
            turn_id, status = item.get("id"), item.get("status")
            if not isinstance(turn_id, str) or not isinstance(status, str):
                continue
            known.add(turn_id)
            record = session.turns.get(turn_id)
            if record is not None and status in TERMINAL_TURN_STATES:
                record.status = status
                self._release_turn_slot(session, record.slot_token)
                if session.active_turn_id == turn_id:
                    session.active_turn_id = None
            elif status == "inProgress" and record is None:
                session.start_uncertain = True
                session.active_turn_id = turn_id
        if session.ephemeral:
            self._resolve_ambiguous_start_from_events(session)
            state = _thread_state(response)
            if state == "idle" and session.active_turn_id is not None:
                active = session.turns.get(session.active_turn_id)
                if active is not None and active.status == "inProgress":
                    active.status = "terminalUnknown"
                    session.active_turn_id = None
                    self._release_turn_slot(session, active.slot_token)
            elif state == "active" and session.active_turn_id is None:
                session.start_uncertain = True
        if (
            not session.ephemeral
            and session.start_uncertain
            and session.pending_baseline_turn_ids is not None
        ):
            new_turns = [
                item
                for item in thread.get("turns", [])
                if isinstance(item, dict)
                and item.get("id") not in session.pending_baseline_turn_ids
            ]
            if len(new_turns) == 1:
                item = new_turns[0]
                turn_id, status = item.get("id"), item.get("status")
                if isinstance(turn_id, str) and isinstance(status, str):
                    session.turns[turn_id] = ManagedTurn(
                        turn_id,
                        session.pending_client_message_id or "reconciled",
                        "unknown",
                        status,
                        slot_token=session.turn_slot_token,
                    )
                    session.active_turn_id = turn_id if status == "inProgress" else None
                    if status in TERMINAL_TURN_STATES:
                        self._release_turn_slot(session, session.turns[turn_id].slot_token)
                    session.start_uncertain = False
                    session.pending_baseline_turn_ids = None
                    self._reconcile_session_escalation(session)
        session.event_continuity_valid = True
        for subscriber in tuple(session.subscribers):
            subscriber.reset_after_reconciliation()
        return await self.session_status(thread_id)

    async def _read_thread(self, thread_id: str) -> dict[str, Any]:
        session = self._owned_session(thread_id)
        params: dict[str, Any] = {"threadId": thread_id}
        # Codex 0.175 rejects includeTurns for ephemeral threads; their terminal
        # state is reconciled from turn/completed plus the thread-level active/idle status.
        if not session.ephemeral:
            params["includeTurns"] = True
        response = await self._request("thread/read", params)
        if not isinstance(response, dict) or not isinstance(response.get("thread"), dict):
            raise CodexUnavailableError("Codex returned an invalid thread status")
        if response["thread"].get("id") != thread_id:
            raise SessionPolicyError("Codex returned a different thread identity")
        return response

    async def _assert_no_enabled_hooks(
        self, workspace: Path, *, thread_id: str | None = None
    ) -> int:
        """List hooks before starting a managed role thread; never execute them."""
        params = {"threadId": thread_id} if thread_id else {"cwds": [str(workspace)]}
        try:
            response = await self._request("hooks/list", params)
        except Exception as exc:
            raise SessionPolicyError("Codex hook inventory could not be verified") from exc
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, list) or len(data) != 1:
            raise SessionPolicyError("Codex did not return a complete hook inventory")
        entry = data[0]
        if not isinstance(entry, dict) or entry.get("cwd") != str(workspace):
            raise SessionPolicyError("Codex hook inventory did not match the authorized workspace")
        errors = entry.get("errors")
        warnings = entry.get("warnings")
        if not isinstance(errors, list) or not isinstance(warnings, list):
            raise SessionPolicyError("Codex hook inventory is incomplete")
        if errors or warnings:
            raise SessionPolicyError("Codex hook inventory contains unresolved warnings or errors")
        hooks = entry.get("hooks")
        if not isinstance(hooks, list):
            raise SessionPolicyError("Codex returned an invalid hook inventory")
        for hook in hooks:
            if not isinstance(hook, dict) or not isinstance(hook.get("enabled"), bool):
                raise SessionPolicyError("Codex returned an incomplete hook entry")
            if hook["enabled"]:
                raise SessionPolicyError("Enabled hooks must be explicitly reviewed before use")
        return len(hooks)

    async def _refresh_session_hook_policy(self, session: ManagedSession) -> None:
        if session.hooks_policy_violation:
            raise SessionPolicyError("session hook policy violation is sticky")
        try:
            session.configured_hook_count = await self._assert_no_enabled_hooks(
                session.workspace, thread_id=session.thread_id
            )
        except SessionPolicyError:
            session.hooks_policy_confirmed = False
            session.hooks_policy_violation = True
            raise
        session.hooks_policy_confirmed = True

    def _resolve_ambiguous_start_from_events(self, session: ManagedSession) -> None:
        candidates: dict[str, tuple[str, bool]] = {}
        for event in session.pending_turn_events:
            params = event.params if isinstance(event.params, dict) else {}
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            turn_id = turn.get("id")
            if not isinstance(turn_id, str) or turn_id in session.turns:
                continue
            status = turn.get("status")
            if not isinstance(status, str):
                status = "inProgress" if event.method == "turn/started" else "unknown"
            candidates[turn_id] = (status, event.method == "turn/completed")
        if len(candidates) != 1:
            return
        turn_id, (status, terminal_event_seen) = next(iter(candidates.items()))
        client_message_id = (
            session.pending_client_message_id or session.turn_slot_token or "reconciled"
        )
        session.turns[turn_id] = ManagedTurn(
            turn_id,
            client_message_id,
            "unknown",
            status,
            terminal_event_seen=terminal_event_seen,
            slot_token=session.turn_slot_token,
        )
        session.active_turn_id = turn_id if status == "inProgress" else None
        if terminal_event_seen:
            self._release_turn_slot(session, session.turns[turn_id].slot_token)
        session.start_uncertain = False
        session.pending_baseline_turn_ids = None
        session.pending_client_message_id = None
        self._reconcile_session_escalation(session)

    async def _assert_inference_preconditions(
        self, session: ManagedSession, effort: str
    ) -> tuple[dict[str, Any], float, int]:
        try:
            (
                account_response,
                limits,
                quota_read_started,
                quota_read_generation,
            ) = await self.read_quota_metadata()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._signal_preflight_failure(session, "quota_read_unavailable")
            raise SessionPolicyError("account authorization could not be verified") from exc
        account = account_response.get("account") if isinstance(account_response, dict) else None
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            self._signal_preflight_failure(session, "ordinary_usage_not_authorized")
            raise SessionPolicyError("inference requires the existing ChatGPT account session")

        if not isinstance(limits, dict) or limits.get("ordinaryUsageAllowed") is not True:
            self._signal_preflight_failure(session, "ordinary_usage_not_authorized")
            raise SessionPolicyError("Codex ordinary usage is not currently authorized")
        try:
            snapshot = normalize_rate_limits(limits, source="read")
        except QuotaDataError as exc:
            self._signal_preflight_failure(session, "quota_window_unavailable")
            raise SessionPolicyError("Codex quota snapshot is incomplete or ambiguous") from exc
        quota_windows = list(snapshot["windows"].values())
        if any(window["used_percent"] >= 100 for window in quota_windows):
            self._signal_preflight_failure(session, "quota_exhausted")
            raise SessionPolicyError("Codex quota windows do not show remaining ordinary capacity")

        try:
            models = await self.list_models()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._signal_preflight_failure(session, "model_unavailable")
            raise SessionPolicyError("GPT-6 Luna availability could not be verified") from exc
        model = next((item for item in models if item.get("model") == CODEX_MODEL), None)
        if not isinstance(model, dict) or model.get("hidden", False):
            self._signal_preflight_failure(session, "model_unavailable")
            raise SessionPolicyError("GPT-6 Luna is not available in the Codex catalog")
        efforts = {
            item.get("reasoningEffort")
            for item in model.get("supportedReasoningEfforts", [])
            if isinstance(item, dict)
        }
        if effort not in efforts:
            self._signal_preflight_failure(session, "policy_violation")
            raise SessionPolicyError("requested reasoning effort is not available for GPT-6 Luna")
        if not self._global_events.continuity_valid:
            self._signal_preflight_failure(session, "quota_event_continuity_lost")
            raise SessionPolicyError("global account event continuity needs quota reconciliation")
        return limits, quota_read_started, quota_read_generation

    def _signal_preflight_failure(self, session: ManagedSession, reason: str) -> None:
        handler = self.inference_preflight_failure_handler
        if handler is not None:
            handler(session, reason)

    async def _reconcile_ambiguous_start(
        self, session: ManagedSession, known_ids: set[str], client_message_id: str
    ) -> None:
        session.pending_client_message_id = client_message_id
        session.pending_baseline_turn_ids = known_ids
        try:
            response = await self._read_thread(session.thread_id)
        except Exception:
            if session.ephemeral:
                self._resolve_ambiguous_start_from_events(session)
            return
        thread = response.get("thread", {})
        turns = thread.get("turns", [])
        matching = [
            item for item in turns if isinstance(item, dict) and item.get("id") not in known_ids
        ]
        if len(matching) == 1:
            item = matching[0]
            turn_id, status = item.get("id"), item.get("status")
            if isinstance(turn_id, str) and isinstance(status, str):
                session.turns[turn_id] = ManagedTurn(
                    turn_id,
                    client_message_id,
                    "unknown",
                    status,
                    terminal_event_seen=False,
                    slot_token=client_message_id,
                )
                session.active_turn_id = turn_id if status == "inProgress" else None
                if status in TERMINAL_TURN_STATES:
                    self._release_turn_slot(session, client_message_id)
                session.start_uncertain = False
                session.pending_baseline_turn_ids = None
                # The start outcome is reconciled, but no second turn may begin until
                # the caller has observed the existing turn or explicitly reconciled.
        elif not any(isinstance(item, dict) and item.get("id") not in known_ids for item in turns):
            session.start_uncertain = True
        if session.ephemeral:
            self._resolve_ambiguous_start_from_events(session)

    @staticmethod
    def _mark_ambiguous_start(
        session: ManagedSession,
        known_ids: set[str],
        client_message_id: str,
    ) -> None:
        session.starting_turn = False
        session.start_uncertain = True
        session.pending_baseline_turn_ids = known_ids
        session.pending_client_message_id = client_message_id

    async def _dispatch_events(self) -> None:
        rpc = self._rpc
        if rpc is None:
            return
        try:
            while True:
                event = await rpc.next_notification()
                async with self._event_lock:
                    thread_id = _event_thread_id(event)
                    if thread_id is None:
                        if event.method.startswith(GLOBAL_METHOD_PREFIXES):
                            if event.method == "account/rateLimits/updated":
                                self.latest_quota_event_monotonic = (
                                    event.received_monotonic or asyncio.get_running_loop().time()
                                )
                            if not self._global_events.publish(event):
                                self.last_error = "global_event_stream_invalidated"
                            continue
                        if len(self._unmatched_events) >= self.max_unmatched_events:
                            self._invalidate_all("unmatched event buffer overflowed")
                            self.last_error = "event_dispatch_invalidated"
                            continue
                        self._unmatched_events.append(event)
                        continue
                    session = self._sessions.get(thread_id)
                    if session is None:
                        parent_id = _event_parent_thread_id(event)
                        parent = self._sessions.get(parent_id) if parent_id else None
                        if parent is not None and event.method == "thread/started":
                            parent.event_continuity_valid = False
                            parent.native_delegation_violation = True
                            parent.unmanaged_child_thread_ids.add(thread_id)
                            self._record_policy_violation(
                                parent, "unmanaged child session observed"
                            )
                            self.last_error = "unmanaged_child_session_observed"
                            for subscription in tuple(parent.subscribers):
                                subscription.invalidate(
                                    "unmanaged child session observed; reconcile before continuing"
                                )
                        if len(self._unmatched_events) >= self.max_unmatched_events:
                            self._invalidate_all("unmatched event buffer overflowed")
                            self.last_error = "event_dispatch_invalidated"
                        else:
                            self._unmatched_events.append(event)
                        continue
                    await self._route_session_event(session, event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = _safe_error_message(exc)
            self._invalidate_all("event dispatcher failed; reconcile session state")

    async def _route_session_event(
        self, session: ManagedSession, event: JsonRpcNotification
    ) -> None:
        if session.agent_profile is not None and event.method in {
            "hook/started",
            "hook/completed",
        }:
            session.hooks_policy_confirmed = False
            session.hooks_policy_violation = True
            self._record_policy_violation(session, "unexpected Codex hook execution observed")
            self.last_error = "unexpected_codex_hook_execution_observed"
        params = event.params if isinstance(event.params, dict) else {}
        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
        turn_id = turn.get("id")
        if (
            isinstance(turn_id, str)
            and turn_id not in session.turns
            and event.method in {"turn/started", "turn/completed"}
        ):
            if not (session.starting_turn or session.start_uncertain):
                session.event_continuity_valid = False
                for subscription in tuple(session.subscribers):
                    subscription.invalidate(
                        "unknown turn event observed; reconcile before continuing"
                    )
            elif len(session.pending_turn_events) >= 64:
                session.event_continuity_valid = False
                for subscription in tuple(session.subscribers):
                    subscription.invalidate("turn event buffer overflowed before turn registration")
            else:
                session.pending_turn_events.append(event)
        if isinstance(turn_id, str) and turn_id in session.turns:
            record = session.turns[turn_id]
            status = turn.get("status")
            if event.method == "turn/completed" and isinstance(status, str):
                record.status = status
                record.terminal_event_seen = status in TERMINAL_TURN_STATES
                if record.terminal_event_seen:
                    self._release_turn_slot(session, record.slot_token)
                if record.terminal_event_seen and session.active_turn_id == turn_id:
                    session.active_turn_id = None
                async with session.state_condition:
                    session.state_condition.notify_all()
                if (
                    record.terminal_event_seen
                    and session.agent_profile is not None
                    and self.execution_turn_result_handler is not None
                ):
                    try:
                        self.execution_turn_result_handler(
                            session,
                            record.client_user_message_id,
                            turn_id,
                            status,
                        )
                    except Exception as exc:
                        session.stop_required = True
                        session.stop_required_reason = "turn_terminal_persistence_failed"
                        self.last_error = "turn_terminal_persistence_failed"
                        if self.session_violation_handler is not None:
                            self.session_violation_handler(
                                session, "turn_terminal_persistence_failed"
                            )
                        raise SessionPolicyError(
                            "terminal turn could not be durably associated"
                        ) from exc
        if session.awaiting_first_subscriber and session.event_continuity_valid:
            if len(session.pre_subscription_events) >= self.session_queue_size:
                session.event_continuity_valid = False
                session.pre_subscription_events.clear()
            else:
                session.pre_subscription_events.append(event)
        for subscription in tuple(session.subscribers):
            subscription.publish(event)
            if not subscription._stream.continuity_valid:
                session.event_continuity_valid = False

    async def _replay_early_turn_events(self, session: ManagedSession, turn_id: str) -> None:
        retained: deque[JsonRpcNotification] = deque()
        while session.pending_turn_events:
            event = session.pending_turn_events.popleft()
            params = event.params if isinstance(event.params, dict) else {}
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            if turn.get("id") == turn_id:
                # The event was already delivered to user subscriptions; update only
                # the internal turn record to avoid duplicate public delivery.
                record = session.turns[turn_id]
                status = turn.get("status")
                if event.method == "turn/completed" and isinstance(status, str):
                    record.status = status
                    record.terminal_event_seen = status in TERMINAL_TURN_STATES
                    if record.terminal_event_seen:
                        self._release_turn_slot(session, record.slot_token)
                    if session.active_turn_id == turn_id and record.terminal_event_seen:
                        session.active_turn_id = None
                    async with session.state_condition:
                        session.state_condition.notify_all()
            else:
                retained.append(event)
        session.pending_turn_events = retained

    def _release_turn_slot(self, session: ManagedSession, slot_token: str | None) -> bool:
        if slot_token is None or session.turn_slot_token != slot_token:
            return False
        session.turn_slot_token = None
        self._turn_slots.release()
        return True

    async def _replay_early_events_locked(self, thread_id: str, session: ManagedSession) -> None:
        retained: deque[JsonRpcNotification] = deque()
        while self._unmatched_events:
            event = self._unmatched_events.popleft()
            if _event_thread_id(event) == thread_id:
                await self._route_session_event(session, event)
            else:
                retained.append(event)
        self._unmatched_events = retained

    def _invalidate_all(self, reason: str) -> None:
        self._global_events.invalidate(reason)
        for session in self._sessions.values():
            session.event_continuity_valid = False
            for subscription in tuple(session.subscribers):
                subscription.invalidate(reason)

    def _owned_session(self, thread_id: str) -> ManagedSession:
        session = self._sessions.get(thread_id)
        if session is None:
            raise SessionOwnershipError("thread is not owned by this Agent Studio process")
        if not self.connected:
            raise CodexUnavailableError("Codex App Server transport is unavailable")
        return session

    def _delegation_disabled_in_command(self) -> bool:
        disabled = set()
        for index, value in enumerate(self.command[:-1]):
            if value == "--disable":
                disabled.add(self.command[index + 1])
        return {"multi_agent_v2", "multi_agent"}.issubset(disabled)


def _event_thread_id(event: JsonRpcNotification) -> str | None:
    params = event.params
    if not isinstance(params, dict):
        return None
    thread_id = params.get("threadId")
    if isinstance(thread_id, str):
        return thread_id
    thread = params.get("thread")
    if isinstance(thread, dict) and isinstance(thread.get("id"), str):
        return thread["id"]
    return None


def _event_parent_thread_id(event: JsonRpcNotification) -> str | None:
    params = event.params
    if not isinstance(params, dict):
        return None
    thread = params.get("thread")
    if isinstance(thread, dict) and isinstance(thread.get("parentThreadId"), str):
        return thread["parentThreadId"]
    return None


def _contains_context_compaction(turn: dict[str, Any]) -> bool:
    items = turn.get("items")
    return isinstance(items, list) and any(
        isinstance(item, dict) and item.get("type") == "contextCompaction" for item in items
    )


def _verify_session_policy(
    response: Any,
    *,
    thread_id: str,
    workspace: Path,
    approval_policy: str,
    sandbox: str,
    network_access: bool = False,
    additional_roots: tuple[str, ...] = (),
) -> bool:
    if not isinstance(response, dict):
        raise SessionPolicyError("Codex returned an invalid session policy response")
    thread = response.get("thread")
    if not isinstance(thread, dict) or thread.get("id") != thread_id:
        raise SessionPolicyError("Codex did not confirm the requested thread identity")
    if response.get("model") != CODEX_MODEL or thread.get("model") not in {None, CODEX_MODEL}:
        raise SessionPolicyError("Codex did not confirm GPT-6 Luna for the session")
    if response.get("serviceTier") != STANDARD_SERVICE_TIER:
        raise SessionPolicyError("Codex did not confirm the standard service tier")
    if response.get("approvalPolicy") != approval_policy:
        raise SessionPolicyError("Codex did not confirm the authorized approval policy")
    if response.get("cwd") != str(workspace) or thread.get("cwd") != str(workspace):
        raise SessionPolicyError("Codex did not confirm the authorized workspace")
    roots = response.get("runtimeWorkspaceRoots")
    expected_runtime_roots = [str(workspace), *additional_roots]
    if not isinstance(roots, list) or roots != expected_runtime_roots:
        raise SessionPolicyError("Codex did not confirm the runtime workspace boundary")
    policy = response.get("sandbox")
    expected_type = {
        "read-only": "readOnly",
        "workspace-write": "workspaceWrite",
        "danger-full-access": "dangerFullAccess",
    }[sandbox]
    if not isinstance(policy, dict) or policy.get("type") != expected_type:
        raise SessionPolicyError("Codex did not confirm the requested workspace sandbox")
    if sandbox == "danger-full-access":
        # Codex confirms this mode, but it does not expose a workspace boundary
        # or a separate network bit for it. Callers must never treat it as a sandbox.
        return True
    writable_roots = policy.get("writableRoots", [])
    if not isinstance(writable_roots, list):
        raise SessionPolicyError("Codex returned an invalid writable workspace root list")
    if sandbox == "workspace-write":
        if writable_roots != list(additional_roots):
            raise SessionPolicyError("Codex did not confirm the exact authorized writable roots")
    elif writable_roots:
        raise SessionPolicyError("Codex returned writable roots for a read-only session")
    if policy.get("networkAccess", False) is not network_access:
        raise SessionPolicyError("Codex did not confirm the requested network permission")
    return True


def _validate_read_thread(response: dict[str, Any], session: ManagedSession) -> None:
    thread = response.get("thread")
    if not isinstance(thread, dict) or thread.get("id") != session.thread_id:
        raise SessionPolicyError("Codex returned a different thread identity")
    if thread.get("model") != CODEX_MODEL:
        raise SessionPolicyError("session model drifted from GPT-6 Luna")
    if thread.get("cwd") != str(session.workspace):
        raise SessionPolicyError("session workspace drifted from its authorization")


def _turn_ids(response: dict[str, Any]) -> set[str]:
    thread = response.get("thread", {})
    turns = thread.get("turns", []) if isinstance(thread, dict) else []
    return {
        item["id"] for item in turns if isinstance(item, dict) and isinstance(item.get("id"), str)
    }


def _turn_status(response: dict[str, Any], turn_id: str) -> str | None:
    thread = response.get("thread", {})
    turns = thread.get("turns", []) if isinstance(thread, dict) else []
    for item in turns:
        if isinstance(item, dict) and item.get("id") == turn_id:
            return item.get("status") if isinstance(item.get("status"), str) else None
    return None


def _cancel_result(
    turn: ManagedTurn,
    status: str | None,
    *,
    event_required: bool,
    thread_state: str | None,
    ephemeral: bool,
) -> dict[str, Any]:
    target_not_active = status in TERMINAL_TURN_STATES or (ephemeral and thread_state == "idle")
    return {
        "turn_id": turn.turn_id,
        "interrupt_request_accepted": False,
        "terminal_event_seen": turn.terminal_event_seen,
        "terminal_status": turn.status if turn.status in TERMINAL_TURN_STATES else None,
        "thread_read_status": status,
        "thread_status": thread_state,
        "target_turn_not_active": target_not_active,
        "confirmed": (
            turn.terminal_event_seen
            and turn.status == "interrupted"
            and target_not_active
            and (ephemeral or status == "interrupted")
            if event_required
            else False
        ),
    }


def _thread_state(response: dict[str, Any]) -> str | None:
    thread = response.get("thread")
    status = thread.get("status") if isinstance(thread, dict) else None
    state = status.get("type") if isinstance(status, dict) else None
    return state if isinstance(state, str) else None


def _profile_effort_key(profile: AgentProfile) -> tuple[str, str, str]:
    return (
        profile.execution_id or "local",
        profile.milestone_id,
        profile.role.value,
    )


def _absolute_directory(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise ValueError("cwd must point to an existing directory")
    return path


def _validate_thread_policy(approval_policy: str, sandbox: str) -> None:
    if approval_policy not in {"never", "on-request"}:
        raise ValueError("supported approval policies are 'never' or 'on-request'")
    if sandbox not in {"read-only", "workspace-write", "danger-full-access"}:
        raise ValueError(
            "supported sandbox modes are 'read-only', 'workspace-write', or 'danger-full-access'"
        )


def _with_delegation_disabled(command: tuple[str, ...]) -> tuple[str, ...]:
    result = list(command)
    executable_is_codex = Path(result[0]).name in {"codex", "codex.exe"}
    is_app_server = "app-server" in result
    if executable_is_codex and is_app_server:
        for feature in ("multi_agent_v2", "multi_agent"):
            if not _has_disable_flag(result, feature):
                result.extend(("--disable", feature))
    return tuple(result)


def _has_disable_flag(command: list[str], feature: str) -> bool:
    return any(
        command[index] == "--disable" and index + 1 < len(command) and command[index + 1] == feature
        for index in range(len(command))
    )


def _validate_output_schema(schema: Any) -> None:
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("turn output schema must be a JSON object schema")
    if schema.get("additionalProperties") is not False:
        raise ValueError("turn output schema must reject unknown properties")
    try:
        encoded = json.dumps(
            schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("turn output schema is not valid JSON") from exc
    if len(encoded) > 64 * 1024:
        raise ValueError("turn output schema exceeds the supported size")

    def validate_refs(value: Any) -> None:
        if isinstance(value, dict):
            reference = value.get("$ref")
            if reference is not None and (
                not isinstance(reference, str)
                or not reference.startswith(("#/$defs/", "#/definitions/"))
            ):
                raise ValueError("turn output schema cannot reference external resources")
            for item in value.values():
                validate_refs(item)
        elif isinstance(value, list):
            for item in value:
                validate_refs(item)

    validate_refs(schema)


def _safe_error_message(error: Exception) -> str:
    name = type(error).__name__
    if name in {"JsonRpcTimeoutError", "TimeoutError"}:
        return "Codex App Server request timed out"
    if name == "FileNotFoundError":
        return "Codex CLI executable was not found"
    if name == "JsonRpcEventOverflowError":
        return "Codex event stream was invalidated"
    if name == "JsonRpcProtocolError":
        return "Codex JSON-RPC protocol failed"
    return "Codex App Server could not be reached or processed the request"
