"""Resolve agent profiles against the live Codex model catalog without inference."""

from __future__ import annotations

from typing import Any, Protocol

from agent_studio.agents.configuration import (
    CODEX_MODEL,
    AgentProfile,
    AgentRole,
    PermissionProfile,
    resolve_profile,
)


class CatalogUnavailableError(RuntimeError):
    """The installed Codex catalog cannot satisfy an authorized role profile."""


class ModelCatalogReader(Protocol):
    connected: bool

    async def list_models(self) -> list[dict[str, Any]]: ...


async def resolve_live_profile(
    app_server: ModelCatalogReader,
    role: AgentRole | str,
    milestone_id: str,
    plan: dict[str, Any],
    *,
    skill_ids: tuple[str, ...] = (),
    permission: PermissionProfile | None = None,
    execution_id: str | None = None,
) -> AgentProfile:
    """Select only Luna and intersect role efforts with its current catalog entry."""
    if not app_server.connected:
        raise CatalogUnavailableError("Codex model catalog is unavailable while disconnected")
    models = await app_server.list_models()
    matches = [item for item in models if item.get("model") == CODEX_MODEL]
    if len(matches) != 1 or matches[0].get("hidden") is not False:
        raise CatalogUnavailableError("GPT-6 Luna is missing, hidden, or ambiguous in the catalog")
    raw_efforts = matches[0].get("supportedReasoningEfforts")
    if not isinstance(raw_efforts, list):
        raise CatalogUnavailableError("Codex did not return Luna reasoning efforts")
    efforts = {
        item.get("reasoningEffort")
        for item in raw_efforts
        if isinstance(item, dict) and isinstance(item.get("reasoningEffort"), str)
    }
    try:
        return resolve_profile(
            role,
            milestone_id,
            plan,
            supported_reasoning_efforts=efforts,
            skill_ids=skill_ids,
            permission=permission,
            execution_id=execution_id,
        )
    except ValueError as exc:
        raise CatalogUnavailableError(
            "Codex catalog cannot satisfy the authorized role profile"
        ) from exc
