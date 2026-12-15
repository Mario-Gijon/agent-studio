"""Versioned role configuration, task contracts, and bounded agent utilities."""

from agent_studio.agents.configuration import (
    ALLOWED_EFFORTS,
    AgentProfile,
    AgentRole,
    PermissionProfile,
    resolve_profile,
)

__all__ = [
    "ALLOWED_EFFORTS",
    "AgentProfile",
    "AgentRole",
    "PermissionProfile",
    "resolve_profile",
]
