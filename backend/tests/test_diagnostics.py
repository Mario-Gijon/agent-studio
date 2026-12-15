from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_studio.api import create_app
from agent_studio.codex.app_server import CodexAppServer
from agent_studio.codex.service import CodexDiagnostics
from agent_studio.local_security import LocalApiToken


class FakeCodexAppServer(CodexAppServer):
    def __init__(self) -> None:
        super().__init__(command=("codex", "app-server"))
        self.last_error = None
        self._cli_version = "0.175.0"
        self.calls: list[str] = []
        self.account_response: dict[str, Any] = {
            "requiresOpenaiAuth": True,
            "account": {
                "type": "chatgpt",
                "planType": "plus",
                "email": "private@example.invalid",
            },
            "userId": "private-user-id",
        }
        self.rate_limit_response: dict[str, Any] = {
            "accountId": "private-account-id",
            "ordinaryUsageAllowed": True,
            "rateLimitsByLimitId": {
                "codex": {
                    "primary": {
                        "usedPercent": 31,
                        "windowDurationMins": 10080,
                        "resetsAt": 1_900_000_000,
                    },
                    "secondary": {
                        "usedPercent": 7,
                        "windowDurationMins": 300,
                        "resetsAt": 1_800_000_000,
                    },
                },
                "other-private-bucket": {"primary": {"usedPercent": 99}},
            },
        }
        self.model_response = {
            "model": "gpt-6-luna",
            "displayName": "GPT-6 Luna",
            "hidden": False,
            "isDefault": False,
            "multiAgentVersion": "v2",
            "supportedReasoningEfforts": [
                {"reasoningEffort": "low", "description": "Low"},
                {"reasoningEffort": "medium", "description": "Medium"},
                {"reasoningEffort": "high", "description": "High"},
                {"reasoningEffort": "xhigh", "description": "Extra High"},
                {"reasoningEffort": "max", "description": "Maximum"},
            ],
            "serviceTiers": [{"id": "fast", "name": "Fast", "description": "Fast"}],
        }

    @property
    def connected(self) -> bool:
        return True

    @property
    def server_version(self) -> str:
        return "0.175.0"

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def read_account(self, *, timeout: float | None = None) -> dict[str, Any]:
        self.calls.append("account/read")
        return self.account_response

    async def read_rate_limits(self, *, timeout: float | None = None) -> dict[str, Any]:
        self.calls.append("account/rateLimits/read")
        return self.rate_limit_response

    async def read_quota_metadata(
        self, *, timeout: float | None = None
    ) -> tuple[dict[str, Any], dict[str, Any], float]:
        started = asyncio.get_running_loop().time()
        account = await self.read_account(timeout=timeout)
        limits = await self.read_rate_limits(timeout=timeout)
        return account, limits, started

    async def list_models(self) -> list[dict[str, Any]]:
        self.calls.append("model/list")
        return [self.model_response]


@pytest.mark.asyncio
async def test_diagnostics_sanitize_account_model_and_quota_responses() -> None:
    codex = FakeCodexAppServer()
    diagnostics = CodexDiagnostics(codex)

    status = await diagnostics.status()
    model = await diagnostics.luna_model()
    quotas = await diagnostics.quotas()

    assert status["authentication"] == {
        "state": "authenticated",
        "provider": "chatgpt",
        "plan": "plus",
    }
    assert "private@example.invalid" not in str(status)
    assert "private-user-id" not in str(status)
    assert model["available"] is True
    assert model["model"] == "gpt-6-luna"
    assert model["is_catalog_default"] is False
    assert model["supported_reasoning_efforts"] == ["low", "medium", "high", "xhigh"]
    assert model["multi_agent_version"] == "v2"
    assert model["standard_tier_requested"] == "default"
    assert "fast" not in str(model).lower()
    assert quotas["available"] is True
    assert quotas["windows"]["five_hours"]["used_percent"] == 7
    assert quotas["windows"]["weekly"]["used_percent"] == 31
    assert "private-account-id" not in str(quotas)
    assert "other-private-bucket" not in str(quotas)
    assert codex.calls == ["account/read", "model/list", "account/rateLimits/read"]


@pytest.mark.asyncio
async def test_quota_reader_does_not_use_an_unrelated_bucket() -> None:
    codex = FakeCodexAppServer()
    codex.rate_limit_response["rateLimitsByLimitId"] = {
        "other-private-bucket": {
            "primary": {"usedPercent": 1, "windowDurationMins": 300},
            "secondary": {"usedPercent": 2, "windowDurationMins": 10080},
        }
    }

    quotas = await CodexDiagnostics(codex).quotas()

    assert quotas["available"] is False
    assert quotas["reason"] == "codex_bucket_unavailable"


@pytest.mark.asyncio
async def test_local_api_exposes_only_sanitized_real_diagnostic_contract(
    tmp_path: Path,
) -> None:
    codex = FakeCodexAppServer()
    app = create_app(
        lambda: codex,
        quota_data_dir=tmp_path / "quota",
        execution_data_dir=tmp_path / "executions",
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            assert (await client.get("/health")).json() == {
                "status": "ok",
                "service": "agent-studio-backend",
            }
            status = (await client.get("/api/v1/codex/status")).json()
            model = (await client.get("/api/v1/codex/models")).json()
            quotas = (await client.get("/api/v1/codex/quotas")).json()

    assert status["connected"] is True
    assert status["authentication"]["plan"] == "plus"
    assert model["available"] is True
    assert quotas["windows"]["weekly"]["remaining_percent"] == 69
    assert "private@example.invalid" not in str((status, model, quotas))
    assert "private-account-id" not in str(quotas)


@pytest.mark.asyncio
async def test_budget_mutations_require_local_origin_and_csrf_token(tmp_path: Path) -> None:
    app = create_app(
        lambda: FakeCodexAppServer(),
        quota_data_dir=tmp_path / "quota",
        execution_data_dir=tmp_path / "executions",
    )
    origin = "http://127.0.0.1:5173"
    budget_body = {
        "execution_id": "EX.01",
        "project_id": "PROJECT.01",
        "plan_hash": "a" * 64,
        "five_hours": {
            "mode": "additional",
            "limit_points": 15,
            "margin_points": 3,
            "minimum_remaining_points": None,
        },
        "weekly": {
            "mode": "additional",
            "limit_points": 10,
            "margin_points": 3,
            "minimum_remaining_points": None,
        },
    }
    async with app.router.lifespan_context(app):
        app.state.local_token = LocalApiToken(tmp_path / "config" / "local-token")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            no_origin = await client.post("/api/v1/budgets/proposals", json=budget_body)
            no_token = await client.post(
                "/api/v1/budgets/proposals",
                json=budget_body,
                headers={"Origin": origin},
            )
            token_response = await client.get("/api/v1/local-token", headers={"Origin": origin})
            token = token_response.json()["token"]
            headers = {"Origin": origin, "X-Agent-Studio-Token": token}
            proposal_response = await client.post(
                "/api/v1/budgets/proposals", json=budget_body, headers=headers
            )
            proposal = proposal_response.json()
            authorization_response = await client.post(
                "/api/v1/budgets/EX.01/authorize",
                json={"proposal_id": proposal["proposal_id"], "digest": proposal["digest"]},
                headers=headers,
            )
            pause_response = await client.post(
                "/api/v1/budgets/EX.01/pause",
                json={"reason": "manual_pause"},
                headers=headers,
            )

    assert no_origin.status_code == 403
    assert no_token.status_code == 403
    assert proposal_response.status_code == 201
    assert authorization_response.status_code == 200
    assert authorization_response.json()["status"] == "READY"
    assert pause_response.status_code == 200
    assert pause_response.json()["status"] == "PAUSED"


@pytest.mark.asyncio
async def test_live_execution_api_remains_hard_disabled(tmp_path: Path) -> None:
    codex = FakeCodexAppServer()
    app = create_app(
        lambda: codex,
        quota_data_dir=tmp_path / "quota",
        execution_data_dir=tmp_path / "executions",
    )
    origin = "http://127.0.0.1:5173"
    async with app.router.lifespan_context(app):
        app.state.local_token = LocalApiToken(tmp_path / "config" / "local-token")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            denied = await client.post("/api/v1/executions/EX.01/start")
            token_response = await client.get("/api/v1/local-token", headers={"Origin": origin})
            headers = {
                "Origin": origin,
                "X-Agent-Studio-Token": token_response.json()["token"],
            }
            blocked = await client.post("/api/v1/executions/EX.01/start", headers=headers)

    assert denied.status_code == 403
    assert blocked.status_code == 423
    assert "disabled" in blocked.json()["detail"]
    assert not any(method in {"thread/start", "turn/start"} for method in codex.calls)
