"""Local-only API for diagnostics and deterministic project preparation."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

from fastapi import (
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agent_studio.agents.configuration import (
    AgentConfigurationError,
    available_skill_ids,
    read_role_instructions,
    read_skill,
)
from agent_studio.codex.app_server import CodexAppServer, CodexUnavailableError
from agent_studio.codex.service import CodexDiagnostics
from agent_studio.evidence import EvidenceError, EvidenceStore
from agent_studio.executions import (
    AutonomyDisabledError,
    ExecutionError,
    ExecutionPolicy,
    ExecutionService,
)
from agent_studio.local_security import (
    ALLOWED_UI_ORIGINS,
    LocalApiToken,
    LocalAuthorizationError,
    agent_data_dir,
    config_home,
    origin_is_allowed,
)
from agent_studio.notifications import NotificationDispatcher
from agent_studio.plans.importer import (
    MAX_ARCHIVE_BYTES,
    MAX_SINGLE_FILE_BYTES,
    MAX_TOTAL_UNCOMPRESSED_BYTES,
    PlanImportError,
    PlanSnapshotStore,
    validate_uploaded_entries,
    validate_zip,
)
from agent_studio.projects.git import GitOperationError
from agent_studio.projects.registry import (
    DuplicateProjectError,
    ProjectError,
    ProjectNotFoundError,
    ProjectRegistry,
    SettingsService,
)
from agent_studio.projects.service import PreparationError, PreparationService, ProjectPlanService
from agent_studio.projects.state import OperationStore
from agent_studio.quotas import BudgetPolicyError, QuotaSupervisor
from agent_studio.results import (
    REPORT_NAMES,
    ResultsError,
    build_reports,
    create_zip,
    preview_bundle,
)
from agent_studio.storage import StorageError

ServerFactory = Callable[[], CodexAppServer]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class ProjectCreate(StrictModel):
    path: str = Field(min_length=1, max_length=4096)
    name: str | None = Field(default=None, max_length=128)
    description: str = Field(default="", max_length=2000)


class ProjectPatch(StrictModel):
    name: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=2000)


class PlanFolderEntry(StrictModel):
    path: str = Field(min_length=1, max_length=4096)
    content_base64: str = Field(max_length=14 * 1024 * 1024)


class PlanFolderImport(StrictModel):
    source_name: str = Field(default="folder-upload", max_length=255)
    files: list[PlanFolderEntry] = Field(min_length=1, max_length=512)


class PreparationRequest(StrictModel):
    snapshot_id: str
    base_ref: str = Field(min_length=1, max_length=255)
    target_branch: str = Field(min_length=1, max_length=255)
    branch_mode: str
    remote: str | None = Field(default=None, max_length=255)


class AuthorizePreparation(StrictModel):
    authorization_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class CheckpointRequest(StrictModel):
    files: list[str] = Field(min_length=1, max_length=256)
    message: str = Field(min_length=1, max_length=512)


class CheckpointCommit(CheckpointRequest):
    authorization_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class PushCommit(StrictModel):
    authorization_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class RecoveryBranch(StrictModel):
    branch: str = Field(min_length=1, max_length=255)
    source_sha: str = Field(pattern=r"^[0-9a-fA-F]{40,64}$")


class RecoveryRevert(StrictModel):
    commit_sha: str = Field(pattern=r"^[0-9a-fA-F]{40,64}$")


class SettingsPatch(StrictModel):
    worktree_root: str | None = Field(default=None, max_length=4096)
    protected_branches: list[str] | None = Field(default=None, max_length=128)
    notifications_enabled: bool | None = None


class WindowBudgetRequest(StrictModel):
    mode: str = Field(pattern=r"^(additional|all)$")
    limit_points: float | None = Field(default=None, ge=0, le=100)
    margin_points: float = Field(default=3, ge=0, le=100)
    minimum_remaining_points: float | None = Field(default=None, ge=0, le=100)


class BudgetProposalRequest(StrictModel):
    execution_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    project_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    plan_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    five_hours: WindowBudgetRequest
    weekly: WindowBudgetRequest


class BudgetAuthorizeRequest(StrictModel):
    proposal_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class BudgetPauseRequest(StrictModel):
    reason: str = Field(default="manual_pause", pattern=r"^manual_pause$")


class ExecutionProposalRequest(StrictModel):
    execution_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    project_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    snapshot_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    preparation_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    policy: ExecutionPolicy


class ExecutionAuthorizeRequest(StrictModel):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class ExecutionStopRequest(StrictModel):
    reason: str = Field(default="manual_pause", pattern=r"^manual_pause$")


class ExecutionCancelRequest(StrictModel):
    reason: str = Field(default="user_cancelled", pattern=r"^user_cancelled$")


class ResultsExportRequest(StrictModel):
    revision: int = Field(ge=0)
    generated_at: str = Field(min_length=20, max_length=64)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class EvidenceUploadRequest(StrictModel):
    milestone_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    filename: str = Field(min_length=1, max_length=160)
    content_base64: str = Field(min_length=4, max_length=16 * 1024 * 1024)
    evidence_type: str = Field(
        pattern=r"^(screenshot|browser_report|test_result|implementation_report|validation_report|other)$"
    )
    task_id: str | None = Field(default=None, max_length=128)
    attempt: int | None = Field(default=None, ge=1, le=100)
    tree_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40,64}$")


def create_app(
    server_factory: ServerFactory = CodexAppServer,
    *,
    quota_data_dir: Path | None = None,
    execution_data_dir: Path | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        projects = ProjectRegistry()
        settings = SettingsService()
        snapshots = PlanSnapshotStore(agent_data_dir())
        app.state.local_token = LocalApiToken()
        app.state.projects = projects
        app.state.settings = settings
        app.state.plans = ProjectPlanService(snapshots, projects)
        app.state.operations = OperationStore()
        app.state.preparations = PreparationService(
            projects,
            settings,
            snapshots,
            app.state.operations,
        )
        server = server_factory()
        app.state.codex_server = server
        app.state.codex_diagnostics = CodexDiagnostics(server)
        quota = QuotaSupervisor(server, data_dir=quota_data_dir)
        app.state.quotas = quota
        executions = ExecutionService(
            projects=projects,
            plans=app.state.plans,
            preparations=app.state.preparations,
            quotas=quota,
            data_dir=execution_data_dir,
            codex_server=server,
        )
        app.state.executions = executions
        app.state.evidence = EvidenceStore(executions.store)
        app.state.result_export_slots = threading.BoundedSemaphore(2)
        notifications = NotificationDispatcher(agent_data_dir() / "notifications.json")
        app.state.notifications = notifications
        executions.recover_abandoned()
        server.session_registered_handler = quota.register_session
        server.turn_start_gate = quota.before_turn_start
        server.turn_start_dispatch_guard = quota.before_turn_send
        server.turn_start_result_handler = quota.turn_start_result
        server.session_violation_handler = quota.record_session_violation
        server.inference_preflight_failure_handler = quota.preflight_failure
        server.execution_effort_authorizer = executions.authorize_runtime_effort
        server.execution_effort_result_handler = executions.settle_runtime_effort
        server.execution_turn_intent_handler = executions.record_runtime_turn_intent
        server.execution_turn_result_handler = executions.record_runtime_turn_result
        server.execution_turn_terminal_handler = executions.record_runtime_turn_terminal
        server.execution_context_compacted_handler = executions.record_runtime_context_compacted
        try:
            await server.start()
        except CodexUnavailableError:
            # Local project operations work without a running Codex CLI.
            pass
        try:
            await quota.start()
            await executions.reconcile_startup()
            notification_task = asyncio.create_task(notifications.run(executions, settings, quota))
            yield
        finally:
            if "notification_task" in locals():
                notification_task.cancel()
                await asyncio.gather(notification_task, return_exceptions=True)
            await quota.close()
            await server.close()

    app = FastAPI(title="Agent Studio local API", version="0.2.0", lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"],
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(ALLOWED_UI_ORIGINS),
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Accept",
            "Content-Type",
            "X-Agent-Studio-Token",
            "X-Plan-Source-Name",
        ],
        allow_credentials=False,
    )

    @app.exception_handler(StorageError)
    async def storage_error(_request: Request, _exc: StorageError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": "Local Agent Studio storage is unavailable"},
        )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "agent-studio-backend"}

    @app.get("/api/v1/local-token")
    async def local_token(request: Request, response: Response) -> dict[str, str]:
        _require_allowed_origin(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        try:
            token = request.app.state.local_token.get_or_create()
        except LocalAuthorizationError as exc:
            raise HTTPException(
                status_code=503, detail="Local API authorization is unavailable"
            ) from exc
        return {"token": token}

    @app.get("/api/v1/codex/status")
    async def codex_status(request: Request) -> dict[str, Any]:
        return await _diagnostics(request).status()

    @app.get("/api/v1/codex/models")
    async def codex_models(request: Request) -> dict[str, Any]:
        try:
            return await _diagnostics(request).luna_model()
        except Exception as exc:
            raise HTTPException(
                status_code=503, detail="Codex model catalog is unavailable"
            ) from exc

    @app.get("/api/v1/codex/quotas")
    async def codex_quotas(request: Request) -> dict[str, Any]:
        try:
            return await request.app.state.quotas.status(refresh_if_stale=True)
        except Exception as exc:
            raise HTTPException(status_code=503, detail="Codex quota data is unavailable") from exc

    @app.get("/api/v1/quotas/status")
    async def quota_status(request: Request) -> dict[str, Any]:
        return await request.app.state.quotas.status(refresh_if_stale=True)

    @app.post("/api/v1/budgets/proposals", status_code=201)
    async def propose_budget(body: BudgetProposalRequest, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return await request.app.state.quotas.propose_budget(
                execution_id=body.execution_id,
                project_id=body.project_id,
                plan_hash=body.plan_hash,
                windows={
                    "five_hours": body.five_hours.model_dump(),
                    "weekly": body.weekly.model_dump(),
                },
            )
        except BudgetPolicyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except StorageError as exc:
            raise HTTPException(
                status_code=503, detail="Local quota storage is unavailable"
            ) from exc

    @app.post("/api/v1/budgets/{execution_id}/authorize")
    async def authorize_budget(
        execution_id: str, body: BudgetAuthorizeRequest, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return await request.app.state.quotas.authorize_budget(
                execution_id, body.proposal_id, body.digest
            )
        except BudgetPolicyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except StorageError as exc:
            raise HTTPException(
                status_code=503, detail="Local quota storage is unavailable"
            ) from exc

    @app.get("/api/v1/budgets/{execution_id}")
    def get_budget(execution_id: str, request: Request) -> dict[str, Any]:
        try:
            return request.app.state.quotas.execution(execution_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Budget was not found") from exc
        except BudgetPolicyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/v1/budgets/{execution_id}/pause")
    async def pause_budget(
        execution_id: str, body: BudgetPauseRequest, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return await request.app.state.quotas.request_stop(execution_id, body.reason)
        except BudgetPolicyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/budgets/{execution_id}/resume")
    async def resume_budget(execution_id: str, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return await request.app.state.quotas.resume(execution_id)
        except BudgetPolicyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/executions/proposals", status_code=201)
    def propose_execution(body: ExecutionProposalRequest, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.executions.propose(
                execution_id=body.execution_id,
                project_id=body.project_id,
                snapshot_id=body.snapshot_id,
                preparation_id=body.preparation_id,
                policy=body.policy,
            )
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PlanImportError as exc:
            raise HTTPException(
                status_code=409, detail="Authorized plan snapshot is unavailable"
            ) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Project, plan, preparation, or budget was not found",
            ) from exc

    @app.get("/api/v1/executions/{execution_id}")
    def get_execution(execution_id: str, request: Request) -> dict[str, Any]:
        try:
            return request.app.state.executions.get(execution_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Execution was not found") from exc
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def result_snapshot(execution_id: str, request: Request, generated_at: str | None = None):
        try:
            state, revision, events = request.app.state.executions.store.read_events_snapshot(
                execution_id, 0
            )
            budget = {}
            try:
                budget = request.app.state.quotas.execution(execution_id)
                budget["usage_rows"] = request.app.state.quotas.usage_history(execution_id)
            except KeyError, BudgetPolicyError:
                pass
            structured_results = {
                reference: request.app.state.executions.store.read_result(execution_id, reference)
                for row in state.get("role_turns", [])
                if isinstance((reference := row.get("result_ref")), str)
            }
            timestamp = generated_at or datetime.now(UTC).isoformat()
            files = build_reports(
                state,
                events,
                generated_at=timestamp,
                evidence_root=request.app.state.executions.store.root,
                revision=revision,
                budget=budget,
                structured_results=structured_results,
            )
            return state, revision, timestamp, files, preview_bundle(files, revision, timestamp)
        except (ExecutionError, StorageError, ResultsError, ValueError, KeyError) as exc:
            raise HTTPException(
                status_code=409, detail="Execution results need reconciliation"
            ) from exc

    @app.get("/api/v1/executions/{execution_id}/results/preview")
    def preview_execution_results(execution_id: str, request: Request) -> dict[str, Any]:
        _state, _revision, _timestamp, files, manifest = result_snapshot(execution_id, request)
        evidence_index = json.loads(files["evidence-index.json"])
        return {
            **manifest,
            "summary_preview": files["SUMMARY.md"].decode("utf-8"),
            "complete": len(_state.get("completed_milestones", []))
            == len(_state.get("milestone_order", [])),
            "state": _state["state"],
            # Use the same portable, bundle-relative names in the UI preview
            # and ZIP. The artifact route serves only files rebuilt for this
            # exact execution snapshot, so no private storage path is exposed.
            "evidence_items": evidence_index.get("items", []),
        }

    @app.post("/api/v1/executions/{execution_id}/results/evidence", status_code=201)
    def upload_execution_evidence(
        execution_id: str, body: EvidenceUploadRequest, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.evidence.add(
                execution_id,
                milestone_id=body.milestone_id,
                filename=body.filename,
                content_base64=body.content_base64,
                evidence_type=body.evidence_type,
                role="user",
                task_id=body.task_id,
                attempt=body.attempt,
                tree_sha=body.tree_sha,
                source=(
                    "simulated"
                    if getattr(request.app.state.codex_server, "protocol_simulation", False)
                    else "user_submitted"
                ),
            )
        except EvidenceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (ExecutionError, StorageError, KeyError) as exc:
            raise HTTPException(
                status_code=404, detail="Execution or milestone was not found"
            ) from exc

    @app.get("/api/v1/executions/{execution_id}/results/report/{report_name}")
    def read_execution_report(execution_id: str, report_name: str, request: Request) -> Response:
        if report_name not in REPORT_NAMES:
            raise HTTPException(status_code=404, detail="Report was not found")
        _state, _revision, _timestamp, files, _manifest = result_snapshot(execution_id, request)
        return Response(
            content=files[report_name],
            media_type="text/csv" if report_name.endswith(".csv") else "text/plain; charset=utf-8",
            headers={"Content-Disposition": f'inline; filename="{report_name}"'},
        )

    @app.get("/api/v1/executions/{execution_id}/results/files/{artifact_path:path}")
    def read_execution_artifact(
        execution_id: str, artifact_path: str, request: Request
    ) -> Response:
        _state, _revision, _timestamp, files, _manifest = result_snapshot(execution_id, request)
        content = files.get(artifact_path)
        if content is None:
            raise HTTPException(status_code=404, detail="Result artifact was not found")
        media_type = (
            "image/png"
            if artifact_path.lower().endswith(".png")
            else "image/jpeg"
            if artifact_path.lower().endswith((".jpg", ".jpeg"))
            else "image/webp"
            if artifact_path.lower().endswith(".webp")
            else "application/json"
            if artifact_path.endswith(".json")
            else "text/plain; charset=utf-8"
        )
        return Response(
            content=content, media_type=media_type, headers={"X-Content-Type-Options": "nosniff"}
        )

    @app.post("/api/v1/executions/{execution_id}/results/export")
    def export_execution_results(
        execution_id: str, body: ResultsExportRequest, request: Request
    ) -> Response:
        _require_mutation(request)
        slots = request.app.state.result_export_slots
        if not slots.acquire(blocking=False):
            raise HTTPException(
                status_code=429, detail="Another result export is already in progress"
            )
        try:
            _state, revision, timestamp, files, manifest = result_snapshot(
                execution_id, request, body.generated_at
            )
            if revision != body.revision or manifest["manifest_sha256"] != body.manifest_sha256:
                raise HTTPException(status_code=409, detail="Execution changed after result review")
            payload = create_zip(files)
        except ResultsError as exc:
            raise HTTPException(
                status_code=413, detail="Result bundle exceeds safe export limits"
            ) from exc
        finally:
            slots.release()
        return Response(
            content=payload,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="agent-studio-{execution_id}.zip"'
            },
        )

    @app.get("/api/v1/executions")
    def list_executions(
        request: Request,
        project_id: str | None = None,
        state: str | None = None,
    ) -> dict[str, Any]:
        try:
            executions = request.app.state.executions.list()
        except (ExecutionError, StorageError) as exc:
            raise HTTPException(
                status_code=409, detail="Execution history requires reconciliation"
            ) from exc
        if project_id is not None:
            executions = [item for item in executions if item["project_id"] == project_id]
        if state is not None:
            executions = [item for item in executions if item["state"] == state]
        return {"executions": executions}

    @app.get("/api/v1/executions/{execution_id}/events")
    def get_execution_events(
        execution_id: str,
        request: Request,
        after_sequence: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        try:
            state, sequence, events = request.app.state.executions.store.read_events_snapshot(
                execution_id, after_sequence
            )
            return {
                "events": events,
                "last_sequence": sequence,
                "reconcile_required": after_sequence > sequence,
                "state": state if after_sequence > sequence else None,
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Execution was not found") from exc
        except (ExecutionError, StorageError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.websocket("/api/v1/executions/{execution_id}/stream")
    async def stream_execution(websocket: WebSocket, execution_id: str) -> None:
        offered = websocket.scope.get("subprotocols", [])
        token = next(
            (
                item.removeprefix("agent-studio-token.")
                for item in offered
                if item.startswith("agent-studio-token.")
            ),
            None,
        )
        origin = websocket.headers.get("origin")
        fetch_site = websocket.headers.get("sec-fetch-site")
        local_token = getattr(websocket.app.state, "local_token", None)
        if (
            not origin_is_allowed(origin, fetch_site)
            or not isinstance(local_token, LocalApiToken)
            or not local_token.verify(token)
            or "agent-studio.v1" not in offered
        ):
            await websocket.close(code=1008, reason="Local UI authorization is required")
            return
        try:
            after_sequence = int(websocket.query_params.get("after_sequence", "0"))
        except ValueError:
            await websocket.close(code=1008, reason="Event cursor is invalid")
            return
        if after_sequence < 0:
            await websocket.close(code=1008, reason="Event cursor is invalid")
            return

        await websocket.accept(subprotocol="agent-studio.v1")
        service = websocket.app.state.executions
        cursor = after_sequence
        try:
            state, sequence, replay = service.store.read_events_snapshot(
                execution_id, after_sequence
            )
            await websocket.send_json({"type": "snapshot", "sequence": sequence, "state": state})
            if after_sequence > sequence:
                await websocket.send_json(
                    {"type": "reconcile_required", "reason": "cursor_ahead_of_snapshot"}
                )
                cursor = sequence
            else:
                replay_cursor = after_sequence
                for item in replay:
                    if item["sequence"] != replay_cursor + 1:
                        await websocket.send_json(
                            {"type": "reconcile_required", "reason": "event_sequence_gap"}
                        )
                        break
                    await websocket.send_json({"type": "event", "event": item})
                    replay_cursor = item["sequence"]
                if replay_cursor != sequence:
                    await websocket.send_json(
                        {"type": "reconcile_required", "reason": "event_sequence_gap"}
                    )
                cursor = sequence

            while True:
                latest_state, latest_sequence = await asyncio.to_thread(
                    service.store.wait_for_change, execution_id, cursor, 15
                )
                if latest_sequence > cursor:
                    latest_state, latest_sequence, events = await asyncio.to_thread(
                        service.store.read_events_snapshot, execution_id, cursor
                    )
                    gap = False
                    for item in events:
                        if item["sequence"] != cursor + 1:
                            await websocket.send_json(
                                {"type": "reconcile_required", "reason": "event_sequence_gap"}
                            )
                            latest_state, latest_sequence = await asyncio.to_thread(
                                service.store.read_snapshot, execution_id
                            )
                            await websocket.send_json(
                                {
                                    "type": "snapshot",
                                    "sequence": latest_sequence,
                                    "state": latest_state,
                                }
                            )
                            gap = True
                            break
                        await websocket.send_json({"type": "event", "event": item})
                        cursor = item["sequence"]
                    if not gap and cursor != latest_sequence:
                        await websocket.send_json(
                            {"type": "reconcile_required", "reason": "event_sequence_gap"}
                        )
                        gap = True
                    if gap:
                        cursor = latest_sequence
                    await websocket.send_json(
                        {
                            "type": "snapshot",
                            "sequence": latest_sequence,
                            "state": latest_state,
                        }
                    )
                else:
                    await websocket.send_json({"type": "heartbeat", "sequence": cursor})
        except WebSocketDisconnect:
            return
        except ExecutionError, KeyError, StorageError:
            try:
                await websocket.send_json(
                    {"type": "reconcile_required", "reason": "execution_snapshot_unavailable"}
                )
                await websocket.close(code=1012, reason="Execution state requires reconciliation")
            except RuntimeError:
                return

    @app.get("/api/v1/agents/catalog")
    def agent_catalog() -> dict[str, Any]:
        manifest_path = files("agent_studio.agents").joinpath("data", "profiles-v1.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        roles = {
            role: {
                "approval_policy": policy["approval_policy"],
                "default_sandbox": policy["sandbox"],
                "allowed_skills": policy["allowed_skills"],
            }
            for role, policy in manifest["roles"].items()
        }
        return {
            "schema_version": manifest["schema_version"],
            "model": manifest["model"],
            "service_tier": manifest["service_tier"],
            "supported_efforts": ["low", "medium", "high", "xhigh"],
            "roles": roles,
            "skills": sorted(available_skill_ids()),
            "permission_limitations": [
                "El sandbox del workspace no equivale a aislamiento del sistema operativo.",
                "Full access requiere autorización explícita y no es un sandbox.",
                "Los procesos externos y el uso de herramientas multiagente no están completamente "
                "observados.",
            ],
            "hooks": {
                "policy": "verified_before_managed_session",
                "installed_by_agent_studio": False,
                "detail": "Agent Studio no instala hooks; Codex consulta los hooks del workspace "
                "antes de iniciar una sesión gestionada.",
            },
        }

    @app.get("/api/v1/agents/catalog/roles/{role_id}/instructions")
    def agent_instructions(role_id: str) -> dict[str, str]:
        try:
            content = read_role_instructions(role_id)
        except (AgentConfigurationError, ValueError) as exc:
            raise HTTPException(
                status_code=404, detail="Role instructions are unavailable"
            ) from exc
        return {"resource_id": role_id, "content": content}

    @app.get("/api/v1/agents/catalog/skills/{skill_id}")
    def agent_skill(skill_id: str) -> dict[str, str]:
        try:
            skill = read_skill(skill_id)
        except AgentConfigurationError as exc:
            raise HTTPException(status_code=404, detail="Skill is unavailable") from exc
        return {
            "resource_id": skill.skill_id,
            "content": skill.content,
            "sha256": skill.sha256,
        }

    @app.post("/api/v1/executions/{execution_id}/authorize")
    def authorize_execution(
        execution_id: str, body: ExecutionAuthorizeRequest, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.executions.authorize(execution_id, body.digest)
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Execution was not found") from exc

    @app.post("/api/v1/executions/{execution_id}/budget-reauthorize")
    def reauthorize_execution_budget(execution_id: str, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.executions.reauthorize_budget(execution_id)
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except BudgetPolicyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="Execution or budget was not found"
            ) from exc

    @app.post("/api/v1/executions/{execution_id}/start", status_code=423)
    def start_execution(execution_id: str, request: Request) -> None:
        _require_mutation(request)
        try:
            request.app.state.executions.start_live(execution_id)
        except AutonomyDisabledError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc

    @app.post("/api/v1/executions/{execution_id}/pause")
    async def pause_execution(
        execution_id: str, body: ExecutionStopRequest, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return await request.app.state.executions.request_pause(execution_id, body.reason)
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/executions/{execution_id}/cancel")
    async def cancel_execution(
        execution_id: str, body: ExecutionCancelRequest, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return await request.app.state.executions.request_cancel(execution_id, body.reason)
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Execution was not found") from exc

    @app.post("/api/v1/executions/{execution_id}/resume")
    async def resume_execution(execution_id: str, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return await request.app.state.executions.resume(execution_id)
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except BudgetPolicyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/executions/{execution_id}/reconcile")
    async def reconcile_execution(execution_id: str, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return await request.app.state.executions.reconcile(execution_id)
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Execution was not found") from exc

    @app.get("/api/v1/projects")
    def list_projects(request: Request) -> dict[str, Any]:
        return {"projects": [item.as_dict() for item in _projects(request).list()]}

    @app.post("/api/v1/projects", status_code=201)
    def register_project(body: ProjectCreate, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            project = _projects(request).register(
                body.path,
                name=body.name,
                description=body.description,
            )
        except DuplicateProjectError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (ProjectError, GitOperationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return project.as_dict()

    @app.get("/api/v1/projects/{project_id}")
    def get_project(project_id: str, request: Request) -> dict[str, Any]:
        try:
            return _projects(request).review_git(project_id)
        except ProjectNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ProjectError, GitOperationError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.patch("/api/v1/projects/{project_id}")
    def update_project(project_id: str, body: ProjectPatch, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            project = _projects(request).update_metadata(
                project_id,
                name=body.name,
                description=body.description,
            )
            return project.as_dict()
        except ProjectError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/v1/projects/{project_id}", status_code=204)
    def retire_project(project_id: str, request: Request) -> None:
        _require_mutation(request)
        try:
            _projects(request).retire(project_id)
        except ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/v1/settings")
    def get_settings(request: Request) -> dict[str, Any]:
        return {
            **request.app.state.settings.get(),
            "config_directory": str(config_home() / "agent-studio"),
            "data_directory": str(agent_data_dir()),
            "codex_config_directory": str(config_home() / "codex"),
        }

    @app.patch("/api/v1/settings")
    def patch_settings(body: SettingsPatch, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.settings.update(
                worktree_root=body.worktree_root,
                protected_branches=body.protected_branches,
                notifications_enabled=body.notifications_enabled,
            )
        except ProjectError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/v1/projects/{project_id}/plans")
    def list_plans(project_id: str, request: Request) -> dict[str, Any]:
        try:
            return {"plans": _plans(request).list(project_id)}
        except ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/projects/{project_id}/plans/archive", status_code=201)
    async def import_plan_archive(project_id: str, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        archive = await _read_body_limited(request, MAX_ARCHIVE_BYTES)
        try:
            validated = await run_in_threadpool(validate_zip, archive)
            snapshot = await run_in_threadpool(
                _plans(request).import_validated,
                project_id,
                validated,
                request.headers.get("x-plan-source-name", "plan.zip"),
            )
        except PlanImportError as exc:
            raise HTTPException(
                status_code=422, detail={"message": str(exc), "issues": exc.issues}
            ) from exc
        except ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return snapshot

    @app.post("/api/v1/projects/{project_id}/plans/folder", status_code=201)
    async def import_plan_folder(project_id: str, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        raw = await _read_body_limited(request, 68 * 1024 * 1024)
        try:
            value = json.loads(raw)
            body = PlanFolderImport.model_validate(value)
            entries: list[tuple[str, bytes]] = []
            total = 0
            for entry in body.files:
                try:
                    content = base64.b64decode(entry.content_base64, validate=True)
                except (ValueError, binascii.Error) as exc:
                    raise PlanImportError("Folder entry has invalid base64 content") from exc
                total += len(content)
                if len(content) > MAX_SINGLE_FILE_BYTES or total > MAX_TOTAL_UNCOMPRESSED_BYTES:
                    raise PlanImportError("Folder import exceeds plan file size limits")
                entries.append((entry.path, content))
            validated = await run_in_threadpool(validate_uploaded_entries, entries)
            snapshot = await run_in_threadpool(
                _plans(request).import_validated,
                project_id,
                validated,
                body.source_name,
            )
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            if isinstance(exc, PlanImportError):
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            raise HTTPException(status_code=422, detail="Folder plan payload is invalid") from exc
        except ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return snapshot

    @app.get("/api/v1/projects/{project_id}/plans/{snapshot_id}")
    def get_plan(project_id: str, snapshot_id: str, request: Request) -> dict[str, Any]:
        try:
            record, validated = _plans(request).verify(project_id, snapshot_id)
        except PlanImportError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "snapshot": record,
            "manifest": validated.manifest,
            "topological_order": validated.topological_order,
        }

    @app.get("/api/v1/preparations")
    def list_preparations(request: Request, project_id: str | None = None) -> dict[str, Any]:
        return {"preparations": request.app.state.preparations.list_preparations(project_id)}

    @app.post("/api/v1/projects/{project_id}/preparations", status_code=201)
    def propose_preparation(
        project_id: str, body: PreparationRequest, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.preparations.propose(
                project_id,
                body.snapshot_id,
                base_ref=body.base_ref,
                target_branch=body.target_branch,
                branch_mode=body.branch_mode,
                remote=body.remote,
            )
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/v1/preparations/{preparation_id}")
    def get_preparation(preparation_id: str, request: Request) -> dict[str, Any]:
        try:
            return request.app.state.preparations.get_preparation(preparation_id)
        except PreparationError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/v1/preparations/{preparation_id}/git")
    def review_preparation_git(preparation_id: str, request: Request) -> dict[str, Any]:
        try:
            return request.app.state.preparations.git_review(preparation_id)
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/preparations/{preparation_id}/authorize")
    def authorize_preparation(
        preparation_id: str, body: AuthorizePreparation, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.preparations.authorize(
                preparation_id, body.authorization_digest
            )
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/preparations/{preparation_id}/worktree")
    def create_worktree(preparation_id: str, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.preparations.create_worktree(preparation_id)
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/preparations/{preparation_id}/checkpoint-preview")
    def preview_checkpoint(
        preparation_id: str, body: CheckpointRequest, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.preparations.checkpoint_preview(
                preparation_id, body.files, body.message
            )
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/preparations/{preparation_id}/checkpoints", status_code=201)
    def create_checkpoint(
        preparation_id: str, body: CheckpointCommit, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.preparations.create_checkpoint(
                preparation_id,
                files=body.files,
                message=body.message,
                authorization_digest=body.authorization_digest,
            )
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/preparations/{preparation_id}/push-preview")
    def preview_push(preparation_id: str, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.preparations.push_preview(preparation_id)
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/preparations/{preparation_id}/push")
    def push(preparation_id: str, body: PushCommit, request: Request) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.preparations.push(preparation_id, body.authorization_digest)
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/preparations/{preparation_id}/recoveries/branch", status_code=201)
    def recover_branch(
        preparation_id: str, body: RecoveryBranch, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.preparations.recover_new_branch(
                preparation_id, branch=body.branch, source_sha=body.source_sha.lower()
            )
        except PreparationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/v1/preparations/{preparation_id}/recoveries/revert", status_code=201)
    def recover_revert(
        preparation_id: str, body: RecoveryRevert, request: Request
    ) -> dict[str, Any]:
        _require_mutation(request)
        try:
            return request.app.state.preparations.recover_revert(
                preparation_id, body.commit_sha.lower()
            )
        except PreparationError as exc:
            detail: str | dict[str, Any] = str(exc)
            if exc.outcome is not None:
                detail = {
                    "message": str(exc),
                    "outcome": exc.outcome,
                    "recovery_required": exc.recovery_required,
                }
            raise HTTPException(status_code=409, detail=detail) from exc

    return app


async def _read_body_limited(request: Request, limit: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > limit:
                raise HTTPException(
                    status_code=413, detail="Request body exceeds the supported limit"
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid content length") from exc
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail="Request body exceeds the supported limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _require_allowed_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    if not origin_is_allowed(origin, fetch_site):
        raise HTTPException(status_code=403, detail="Browser origin is not authorized")


def _require_mutation(request: Request) -> None:
    _require_allowed_origin(request)
    token = getattr(request.app.state, "local_token", None)
    candidate = request.headers.get("x-agent-studio-token")
    if not isinstance(token, LocalApiToken) or not token.verify(candidate):
        raise HTTPException(status_code=403, detail="Local API authorization is required")


def _projects(request: Request) -> ProjectRegistry:
    return request.app.state.projects


def _plans(request: Request) -> ProjectPlanService:
    return request.app.state.plans


def _diagnostics(request: Request) -> CodexDiagnostics:
    diagnostics = getattr(request.app.state, "codex_diagnostics", None)
    if not isinstance(diagnostics, CodexDiagnostics):
        raise HTTPException(status_code=503, detail="Codex diagnostics are not initialized")
    return diagnostics
