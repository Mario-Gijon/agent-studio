"""Deterministic role, reasoning, permission, and contextual skill selection."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Any

CODEX_MODEL = "gpt-6-luna"
STANDARD_SERVICE_TIER = "default"
MILESTONE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
ALLOWED_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
EFFORT_RANK = {"low": 0, "medium": 1, "high": 2, "xhigh": 3}
EXPECTED_SKILLS = frozenset(
    {
        "milestone-execution",
        "task-delegation",
        "context-management",
        "software-development",
        "frontend-development",
        "backend-development",
        "debugging",
        "automated-testing",
        "code-review",
        "security-review",
        "browser-testing",
        "evidence-capture",
        "technical-reporting",
    }
)
MAX_SELECTED_SKILLS = 5


class AgentConfigurationError(ValueError):
    """Requested agent configuration does not satisfy the approved policy."""


class AgentRole(StrEnum):
    ORCHESTRATOR = "orchestrator"
    IMPLEMENTER = "implementer"
    VALIDATOR = "validator"


@dataclass(frozen=True)
class PermissionProfile:
    """Explicit session permission request; booleans are authorization assertions."""

    approval_policy: str = "never"
    sandbox: str = "workspace-write"
    network_access: bool = False
    additional_roots: tuple[str, ...] = ()
    explicit_full_access_authorization: bool = False
    explicit_network_authorization: bool = False
    explicit_roots_authorization: bool = False


@dataclass(frozen=True)
class Skill:
    skill_id: str
    description: str
    recipients: tuple[AgentRole, ...]
    content: str
    sha256: str


@dataclass(frozen=True)
class AgentProfile:
    role: AgentRole
    milestone_id: str
    execution_id: str | None
    model: str
    service_tier: str
    initial_effort: str
    max_effort: str
    allowed_efforts: frozenset[str]
    permission: PermissionProfile
    skill_ids: tuple[str, ...]
    skill_bundle: str
    skill_bundle_sha256: str
    developer_instructions: str

    @property
    def profile_id(self) -> str:
        execution = self.execution_id or "unbound"
        return f"{self.role.value}:{self.milestone_id}:{execution}"


_TASK_SKILLS = {
    "milestone": ("milestone-execution", "context-management"),
    "delegate": ("task-delegation", "context-management"),
    "frontend": ("frontend-development", "automated-testing"),
    "backend": ("backend-development", "automated-testing"),
    "debug": ("debugging", "automated-testing"),
    "review": ("code-review", "security-review"),
    "browser": ("browser-testing", "evidence-capture"),
    "report": ("technical-reporting", "context-management"),
}


def select_skill_ids(role: AgentRole | str, task_tags: tuple[str, ...]) -> tuple[str, ...]:
    """Select a small role-authorized set from explicit task tags."""
    resolved_role = _role(role)
    if not isinstance(task_tags, tuple) or any(not isinstance(tag, str) for tag in task_tags):
        raise AgentConfigurationError("Task skill tags must be a tuple of strings")
    selected: list[str] = []
    allowed = _profile_manifest()["roles"][resolved_role.value]["allowed_skills"]
    for tag in task_tags:
        if tag not in _TASK_SKILLS:
            raise AgentConfigurationError("Unknown task tag for skill selection")
        for skill_id in _TASK_SKILLS[tag]:
            if skill_id in allowed and skill_id not in selected:
                selected.append(skill_id)
    if len(selected) > MAX_SELECTED_SKILLS:
        raise AgentConfigurationError("Task selects more skills than the supported limit")
    return tuple(selected)


def available_skill_ids() -> frozenset[str]:
    skills = _load_skill_catalog()
    return frozenset(skills)


def read_role_instructions(role: str) -> str:
    """Return a versioned role instruction by its fixed catalog identifier."""
    return _role_instructions(_role(role))


def read_skill(skill_id: str) -> Skill:
    """Return one versioned skill by its fixed catalog identifier."""
    if not isinstance(skill_id, str) or skill_id not in EXPECTED_SKILLS:
        raise AgentConfigurationError("Skill is not present in the approved catalog")
    return _load_skill_catalog()[skill_id]


def resolve_profile(
    role: AgentRole | str,
    milestone_id: str,
    plan: dict[str, Any],
    *,
    supported_reasoning_efforts: set[str] | frozenset[str],
    skill_ids: tuple[str, ...] = (),
    permission: PermissionProfile | None = None,
    execution_id: str | None = None,
) -> AgentProfile:
    """Resolve plan defaults and milestone overrides without widening policy."""
    resolved_role = _role(role)
    manifest = _profile_manifest()
    role_policy = manifest["roles"][resolved_role.value]
    if not isinstance(milestone_id, str) or not re.fullmatch(
        MILESTONE_ID_PATTERN, milestone_id
    ):
        raise AgentConfigurationError("Milestone id is invalid")
    if execution_id is not None and (
        not isinstance(execution_id, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", execution_id)
    ):
        raise AgentConfigurationError("Execution id is invalid")
    if not isinstance(supported_reasoning_efforts, (set, frozenset)) or any(
        not isinstance(item, str) for item in supported_reasoning_efforts
    ):
        raise AgentConfigurationError("Codex reasoning effort catalog is invalid")
    if not isinstance(plan, dict):
        raise AgentConfigurationError("Plan must be an object")
    defaults_section = plan.get("defaults")
    milestones = plan.get("milestones")
    if not isinstance(defaults_section, dict) or not isinstance(milestones, list):
        raise AgentConfigurationError("Plan reasoning or milestones are invalid")
    if defaults_section.get("model") != CODEX_MODEL:
        raise AgentConfigurationError("Plan model must be explicitly fixed to GPT-6 Luna")
    defaults = defaults_section.get("reasoning", {})
    if not isinstance(defaults, dict) or any(not isinstance(item, dict) for item in milestones):
        raise AgentConfigurationError("Plan reasoning or milestones are invalid")
    milestone = next(
        (item for item in milestones if item.get("id") == milestone_id), None
    )
    if milestone is None:
        raise AgentConfigurationError("Milestone is not present in the authorized plan")
    override_reasoning = milestone.get("reasoning", {})
    if not isinstance(override_reasoning, dict):
        raise AgentConfigurationError("Milestone reasoning overrides are invalid")
    override = override_reasoning.get(resolved_role.value, {})
    base = defaults.get(resolved_role.value, {})
    if not isinstance(override, dict) or not isinstance(base, dict):
        raise AgentConfigurationError("Role reasoning profile is invalid")
    if resolved_role.value in override_reasoning and not {"initial", "max"}.issubset(override):
        raise AgentConfigurationError("Milestone reasoning overrides must specify initial and max")
    initial = override.get("initial", base.get("initial"))
    maximum = override.get("max", base.get("max"))
    if (
        not isinstance(initial, str)
        or not isinstance(maximum, str)
        or initial not in ALLOWED_EFFORTS
        or maximum not in ALLOWED_EFFORTS
    ):
        raise AgentConfigurationError("Plan reasoning effort is not authorized by MVP policy")
    if initial not in supported_reasoning_efforts or maximum not in supported_reasoning_efforts:
        raise AgentConfigurationError("Plan reasoning effort is unavailable in the Codex catalog")
    if EFFORT_RANK[initial] > EFFORT_RANK[maximum]:
        raise AgentConfigurationError("Initial reasoning effort exceeds the maximum")
    permitted = frozenset(ALLOWED_EFFORTS & set(supported_reasoning_efforts))
    if any(
        effort not in permitted
        for effort in ALLOWED_EFFORTS
        if EFFORT_RANK[initial] <= EFFORT_RANK[effort] <= EFFORT_RANK[maximum]
    ):
        raise AgentConfigurationError("Plan reasoning range contains an unavailable effort")

    if not isinstance(skill_ids, tuple) or any(not isinstance(skill, str) for skill in skill_ids):
        raise AgentConfigurationError("Skill selection must be a tuple of identifiers")
    selected = skill_ids
    if len(selected) > MAX_SELECTED_SKILLS or len(set(selected)) != len(selected):
        raise AgentConfigurationError(
            "Skill selection is duplicated or exceeds the supported limit"
        )
    if any(skill not in role_policy["allowed_skills"] for skill in selected):
        raise AgentConfigurationError("Role is not authorized to use a requested skill")
    catalog = _load_skill_catalog()
    if not EXPECTED_SKILLS.issubset(catalog):
        raise AgentConfigurationError("The versioned skill catalog is incomplete")
    chosen = [catalog[skill] for skill in selected]
    if any(resolved_role not in skill.recipients for skill in chosen):
        raise AgentConfigurationError("Skill catalog does not authorize this role")
    bundle = "\n\n".join(skill.content for skill in chosen)
    bundle_hash = hashlib.sha256(bundle.encode("utf-8")).hexdigest()
    developer_instructions = _role_instructions(resolved_role)
    if bundle:
        developer_instructions += "\n\nSelected Agent Studio procedures:\n\n" + bundle
    if len(developer_instructions.encode("utf-8")) > 48 * 1024:
        raise AgentConfigurationError("Resolved role instructions exceed the supported size")

    if permission is not None and not isinstance(permission, PermissionProfile):
        raise AgentConfigurationError("Permission profile is invalid")
    effective_permission = permission or PermissionProfile(
        approval_policy=role_policy["approval_policy"],
        sandbox=role_policy["sandbox"],
    )
    _validate_permission(effective_permission)
    sandbox_rank = {"read-only": 0, "workspace-write": 1, "danger-full-access": 2}
    if (
        effective_permission.sandbox == "danger-full-access"
        and not effective_permission.explicit_full_access_authorization
    ):
        raise AgentConfigurationError("Full access requires explicit authorization")
    if (
        effective_permission.sandbox != "danger-full-access"
        and sandbox_rank.get(effective_permission.sandbox, 3)
        > sandbox_rank[role_policy["sandbox"]]
    ):
        raise AgentConfigurationError("Requested role permission widens its configured profile")
    return AgentProfile(
        role=resolved_role,
        milestone_id=milestone_id,
        execution_id=execution_id,
        model=manifest["model"],
        service_tier=manifest["service_tier"],
        initial_effort=initial,
        max_effort=maximum,
        allowed_efforts=frozenset(
            effort
            for effort in permitted
            if EFFORT_RANK[initial] <= EFFORT_RANK[effort] <= EFFORT_RANK[maximum]
        ),
        permission=effective_permission,
        skill_ids=selected,
        skill_bundle=bundle,
        skill_bundle_sha256=bundle_hash,
        developer_instructions=developer_instructions,
    )


def profile_audit(profile: AgentProfile) -> dict[str, Any]:
    """Sanitized requested profile fields suitable for events and diagnostics."""
    return {
        "profile_id": profile.profile_id,
        "role": profile.role.value,
        "milestone_id": profile.milestone_id,
        "execution_id": profile.execution_id,
        "requested_model": profile.model,
        "requested_service_tier": profile.service_tier,
        "initial_effort": profile.initial_effort,
        "maximum_effort": profile.max_effort,
        "allowed_efforts": sorted(profile.allowed_efforts, key=EFFORT_RANK.__getitem__),
        "skill_ids": list(profile.skill_ids),
        "skill_bundle_sha256": profile.skill_bundle_sha256,
        "requested_approval_policy": profile.permission.approval_policy,
        "requested_sandbox": profile.permission.sandbox,
        "requested_network_access": profile.permission.network_access,
        "explicit_network_authorization": profile.permission.explicit_network_authorization,
        "requested_additional_roots": list(profile.permission.additional_roots),
        "explicit_roots_authorization": profile.permission.explicit_roots_authorization,
        "explicit_full_access_authorization": (
            profile.permission.explicit_full_access_authorization
        ),
        "network_access_confirmation_available": (
            profile.permission.sandbox != "danger-full-access"
        ),
        "workspace_scope_confirmed": profile.permission.sandbox != "danger-full-access",
    }


def validate_resolved_profile(profile: AgentProfile) -> None:
    """Verify a profile's identity, content, and permissions before session creation."""
    if not isinstance(profile, AgentProfile) or not isinstance(profile.role, AgentRole):
        raise AgentConfigurationError("Resolved agent profile has an unknown role")
    manifest = _profile_manifest()
    role_policy = manifest["roles"][profile.role.value]
    if (
        not isinstance(profile.milestone_id, str)
        or not re.fullmatch(MILESTONE_ID_PATTERN, profile.milestone_id)
        or not isinstance(profile.execution_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", profile.execution_id
        )
    ):
        raise AgentConfigurationError("Resolved profile identity is invalid")
    if profile.model != CODEX_MODEL or profile.service_tier != STANDARD_SERVICE_TIER:
        raise AgentConfigurationError("Resolved profile model or service tier is unauthorized")
    if (
        not isinstance(profile.initial_effort, str)
        or not isinstance(profile.max_effort, str)
        or profile.initial_effort not in ALLOWED_EFFORTS
        or profile.max_effort not in ALLOWED_EFFORTS
        or EFFORT_RANK[profile.initial_effort] > EFFORT_RANK[profile.max_effort]
        or not isinstance(profile.allowed_efforts, frozenset)
        or profile.initial_effort not in profile.allowed_efforts
        or profile.max_effort not in profile.allowed_efforts
        or any(
            effort not in ALLOWED_EFFORTS
            or not EFFORT_RANK[profile.initial_effort]
            <= EFFORT_RANK[effort]
            <= EFFORT_RANK[profile.max_effort]
            for effort in profile.allowed_efforts
        )
    ):
        raise AgentConfigurationError("Resolved profile reasoning policy is invalid")
    if not isinstance(profile.permission, PermissionProfile):
        raise AgentConfigurationError("Resolved profile permission is invalid")
    validate_permission_profile(profile.permission)
    sandbox_rank = {"read-only": 0, "workspace-write": 1, "danger-full-access": 2}
    if (
        profile.permission.sandbox == "danger-full-access"
        and not profile.permission.explicit_full_access_authorization
    ):
        raise AgentConfigurationError("Resolved full-access profile lacks explicit authorization")
    if (
        profile.permission.sandbox != "danger-full-access"
        and sandbox_rank.get(profile.permission.sandbox, 3)
        > sandbox_rank[role_policy["sandbox"]]
    ):
        raise AgentConfigurationError("Resolved profile widens the role permission")
    if (
        not isinstance(profile.skill_ids, tuple)
        or len(profile.skill_ids) > MAX_SELECTED_SKILLS
        or any(not isinstance(skill, str) for skill in profile.skill_ids)
        or len(set(profile.skill_ids)) != len(profile.skill_ids)
        or any(skill not in role_policy["allowed_skills"] for skill in profile.skill_ids)
    ):
        raise AgentConfigurationError("Resolved profile skill selection is invalid")
    catalog = _load_skill_catalog()
    chosen = [catalog[skill] for skill in profile.skill_ids]
    if any(profile.role not in skill.recipients for skill in chosen):
        raise AgentConfigurationError("Resolved profile skill role is unauthorized")
    bundle = "\n\n".join(skill.content for skill in chosen)
    bundle_hash = hashlib.sha256(bundle.encode("utf-8")).hexdigest()
    instructions = _role_instructions(profile.role)
    if bundle:
        instructions += "\n\nSelected Agent Studio procedures:\n\n" + bundle
    if (
        profile.skill_bundle != bundle
        or profile.skill_bundle_sha256 != bundle_hash
        or profile.developer_instructions != instructions
    ):
        raise AgentConfigurationError("Resolved profile instructions or skills were modified")


def _role(role: AgentRole | str) -> AgentRole:
    try:
        return role if isinstance(role, AgentRole) else AgentRole(role)
    except ValueError as exc:
        raise AgentConfigurationError("Unknown agent role") from exc


def _validate_permission(permission: PermissionProfile) -> None:
    if permission.approval_policy != "never":
        raise AgentConfigurationError("Managed role sessions require approvalPolicy=never")
    if not isinstance(permission.network_access, bool):
        raise AgentConfigurationError("Network permission must be an explicit boolean")
    if (
        not isinstance(permission.additional_roots, tuple)
        or len(permission.additional_roots) > 4
        or any(not isinstance(root, str) for root in permission.additional_roots)
    ):
        raise AgentConfigurationError("Additional writable roots exceed the supported limit")
    if len(set(permission.additional_roots)) != len(permission.additional_roots):
        raise AgentConfigurationError("Additional writable roots must be unique")
    for root in permission.additional_roots:
        try:
            candidate = Path(root)
            canonical = str(candidate.resolve(strict=True))
        except (OSError, RuntimeError, TypeError) as exc:
            raise AgentConfigurationError("Additional writable root is unavailable") from exc
        if not candidate.is_dir() or canonical != root:
            raise AgentConfigurationError("Additional writable roots must be canonical directories")
    if permission.additional_roots and not permission.explicit_roots_authorization:
        raise AgentConfigurationError("Additional writable roots require explicit authorization")
    if permission.network_access and not permission.explicit_network_authorization:
        raise AgentConfigurationError("Network access requires explicit authorization")
    if permission.sandbox == "workspace-write":
        return
    if permission.sandbox == "read-only":
        if permission.network_access:
            raise AgentConfigurationError(
                "Codex 0.175.0 cannot configure read-only network access per thread"
            )
        if permission.additional_roots:
            raise AgentConfigurationError("Read-only profile cannot add writable roots")
        return
    if permission.sandbox == "danger-full-access":
        if not permission.explicit_full_access_authorization:
            raise AgentConfigurationError("Full access requires explicit authorization")
        if permission.network_access or permission.additional_roots:
            raise AgentConfigurationError(
                "Full access does not expose separately verifiable network/root overrides"
            )
        return
    raise AgentConfigurationError("Unsupported sandbox profile")


def validate_permission_profile(permission: PermissionProfile) -> None:
    """Validate a permission request before sending it to the local App Server."""
    if not isinstance(permission, PermissionProfile):
        raise AgentConfigurationError("Permission profile is invalid")
    _validate_permission(permission)


def _role_instructions(role: AgentRole) -> str:
    instruction_path = _profile_manifest()["roles"][role.value]["instructions"]
    if not re.fullmatch(r"roles/[a-z-]+\.md", instruction_path):
        raise AgentConfigurationError("Role instruction reference is invalid")
    return files("agent_studio.agents").joinpath("data", instruction_path).read_text()


@lru_cache(maxsize=1)
def _profile_manifest() -> dict[str, Any]:
    try:
        manifest = json.loads(
            files("agent_studio.agents")
            .joinpath("data", "profiles-v1.json")
            .read_text()
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise AgentConfigurationError("Versioned role profile manifest is unavailable") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != "1.0"
        or manifest.get("model") != CODEX_MODEL
        or manifest.get("service_tier") != STANDARD_SERVICE_TIER
        or manifest.get("max_selected_skills") != MAX_SELECTED_SKILLS
        or manifest.get("allow_full_access") is not True
        or not isinstance(manifest.get("roles"), dict)
    ):
        raise AgentConfigurationError("Versioned role profile manifest violates MVP policy")
    roles = manifest["roles"]
    if set(roles) != {role.value for role in AgentRole}:
        raise AgentConfigurationError("Versioned role profile manifest is incomplete")
    for role in AgentRole:
        value = roles[role.value]
        if (
            not isinstance(value, dict)
            or value.get("approval_policy") != "never"
            or value.get("sandbox") not in {"read-only", "workspace-write"}
            or not isinstance(value.get("allowed_skills"), list)
            or any(not isinstance(skill, str) for skill in value["allowed_skills"])
            or len(value["allowed_skills"]) != len(set(value["allowed_skills"]))
            or not set(value["allowed_skills"]).issubset(EXPECTED_SKILLS)
        ):
            raise AgentConfigurationError("Versioned role policy is invalid")
    return manifest


def _load_skill_catalog() -> dict[str, Skill]:
    root = files("agent_studio.agents").joinpath("data", "skills")
    actual = {item.name for item in root.iterdir() if item.is_dir()}
    if actual != EXPECTED_SKILLS:
        raise AgentConfigurationError("Skill catalog must contain exactly the approved skills")
    catalog: dict[str, Skill] = {}
    for skill_id in sorted(EXPECTED_SKILLS):
        try:
            content = root.joinpath(skill_id, "SKILL.md").read_text()
        except (FileNotFoundError, OSError) as exc:
            raise AgentConfigurationError("A required skill is missing") from exc
        match = re.match(
            r"\A---\nname: ([a-z0-9-]+)\ndescription: ([^\n]{1,200})\n---\n",
            content,
        )
        if match is None or match.group(1) != skill_id:
            raise AgentConfigurationError("Skill frontmatter is invalid")
        body = content[match.end() :]
        sections = _frontmatter_list(body, "Recipients")
        recipients = tuple(_role(item) for item in sections)
        for heading in ("Triggers", "Procedure", "Restrictions", "Expected output"):
            if f"## {heading}" not in body:
                raise AgentConfigurationError("Skill procedure is incomplete")
        catalog[skill_id] = Skill(
            skill_id=skill_id,
            description=match.group(2),
            recipients=recipients,
            content=f"# Skill: {skill_id}\n{body}",
            sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )
    if len(catalog) != 13:
        raise AgentConfigurationError("Skill catalog must contain exactly thirteen entries")
    return catalog


def _frontmatter_list(body: str, heading: str) -> list[str]:
    match = re.search(rf"## {re.escape(heading)}\n([^\n]+)", body)
    if match is None:
        raise AgentConfigurationError("Skill recipients are missing")
    roles = [item.strip() for item in match.group(1).split(",")]
    if (
        not roles
        or len(roles) != len(set(roles))
        or any(item not in {role.value for role in AgentRole} for item in roles)
    ):
        raise AgentConfigurationError("Skill recipient role is invalid")
    return roles


def canonical_profile_json(profile: AgentProfile) -> str:
    """Stable JSON form useful for profile audit records and fixtures."""
    return json.dumps(profile_audit(profile), sort_keys=True, separators=(",", ":"))
