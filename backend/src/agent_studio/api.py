"""Local-only FastAPI diagnostic endpoints."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agent_studio.codex.app_server import CodexAppServer, CodexUnavailableError
from agent_studio.codex.service import CodexDiagnostics

ServerFactory = Callable[[], CodexAppServer]


def create_app(server_factory: ServerFactory = CodexAppServer) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        server = server_factory()
        app.state.codex_server = server
        app.state.codex_diagnostics = CodexDiagnostics(server)
        try:
            await server.start()
        except CodexUnavailableError:
            # Backend health is independent of whether the optional local CLI is ready.
            pass
        try:
            yield
        finally:
            await server.close()

    app = FastAPI(title="Agent Studio local API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"],
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["GET"],
        allow_headers=["Accept", "Content-Type"],
        allow_credentials=False,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "agent-studio-backend"}

    @app.get("/api/v1/codex/status")
    async def codex_status(request: Request) -> dict[str, Any]:
        return await _diagnostics(request).status()

    @app.get("/api/v1/codex/models")
    async def codex_models(request: Request) -> dict[str, Any]:
        try:
            return await _diagnostics(request).luna_model()
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Codex model catalog is unavailable",
            ) from exc

    @app.get("/api/v1/codex/quotas")
    async def codex_quotas(request: Request) -> dict[str, Any]:
        try:
            return await _diagnostics(request).quotas()
        except Exception as exc:
            raise HTTPException(status_code=503, detail="Codex quota data is unavailable") from exc

    return app


def _diagnostics(request: Request) -> CodexDiagnostics:
    diagnostics = getattr(request.app.state, "codex_diagnostics", None)
    if not isinstance(diagnostics, CodexDiagnostics):
        raise HTTPException(status_code=503, detail="Codex diagnostics are not initialized")
    return diagnostics
