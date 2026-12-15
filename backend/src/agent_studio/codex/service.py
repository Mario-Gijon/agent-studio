"""Sanitized application-level diagnostics and Codex session operations."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from agent_studio.codex.app_server import ALLOWED_EFFORTS, CODEX_MODEL, CodexAppServer
from agent_studio.quotas import QuotaDataError, normalize_rate_limits


class CodexDiagnostics:
    """Maps raw App Server responses into small, account-safe diagnostic views."""

    def __init__(self, app_server: CodexAppServer) -> None:
        self.app_server = app_server

    async def status(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "connected": self.app_server.connected,
            "protocol_version": "0.175.0",
            "cli_version": self.app_server.cli_version,
            "server_version": self.app_server.server_version,
            "authentication": {"state": "unknown", "provider": None, "plan": None},
        }
        if not self.app_server.connected:
            result["state"] = "disconnected"
            result["message"] = self.app_server.last_error or "Codex App Server is disconnected"
            return result

        result["state"] = "connected"
        try:
            raw = await self.app_server.read_account()
        except Exception:
            result["authentication"] = {
                "state": "unavailable",
                "provider": None,
                "plan": None,
            }
            return result

        account = raw.get("account")
        if not isinstance(account, dict):
            auth = {"state": "unauthenticated", "provider": None, "plan": None}
        else:
            provider = account.get("type")
            plan = account.get("planType") if provider == "chatgpt" else None
            safe_provider = (
                provider if provider in {"chatgpt", "apiKey", "amazonBedrock", "gcp"} else "other"
            )
            auth = {
                "state": "authenticated",
                "provider": safe_provider,
                "plan": plan if isinstance(plan, str) else None,
            }
        result["authentication"] = auth
        return result

    async def luna_model(self) -> dict[str, Any]:
        if not self.app_server.connected:
            return {"available": False, "model": CODEX_MODEL, "reason": "codex_disconnected"}
        models = await self.app_server.list_models()
        model = next((item for item in models if item.get("model") == CODEX_MODEL), None)
        if model is None:
            return {"available": False, "model": CODEX_MODEL, "reason": "not_in_catalog"}
        supported_efforts = [
            option.get("reasoningEffort")
            for option in model.get("supportedReasoningEfforts", [])
            if isinstance(option, dict) and option.get("reasoningEffort") in ALLOWED_EFFORTS
        ]
        return {
            "available": not model.get("hidden", False),
            "model": CODEX_MODEL,
            "display_name": model.get("displayName"),
            "is_catalog_default": bool(model.get("isDefault", False)),
            "supported_reasoning_efforts": supported_efforts,
            "standard_tier_requested": "default",
            "multi_agent_version": model.get("multiAgentVersion"),
            "reason": None if not model.get("hidden", False) else "hidden_in_catalog",
        }

    async def quotas(self) -> dict[str, Any]:
        if not self.app_server.connected:
            return {
                "available": False,
                "bucket": "codex",
                "ordinary_usage_allowed": None,
                "windows": {"five_hours": None, "weekly": None},
                "sampled_at": _now_iso(),
                "reason": "codex_disconnected",
            }
        raw = await self.app_server.read_rate_limits()
        try:
            snapshot = normalize_rate_limits(raw, source="read")
        except QuotaDataError as exc:
            return {
                "available": False,
                "bucket": "codex",
                "ordinary_usage_allowed": raw.get("ordinaryUsageAllowed"),
                "windows": {"five_hours": None, "weekly": None},
                "sampled_at": _now_iso(),
                "reason": "codex_bucket_unavailable"
                if "bucket" in str(exc)
                else "required_window_unavailable",
            }
        mapped = snapshot["windows"]
        ordinary = snapshot["ordinary_usage_allowed"]
        missing = [name for name, value in mapped.items() if value is None]
        return {
            "available": not missing and ordinary is True,
            "bucket": "codex",
            "ordinary_usage_allowed": ordinary,
            "windows": mapped,
            "sampled_at": snapshot["observed_at"],
            "reason": (
                "ordinary_usage_not_authorized"
                if ordinary is not True
                else "required_window_unavailable"
                if missing
                else None
            ),
        }

def _now_iso() -> str:
    return datetime.now(UTC).isoformat()
