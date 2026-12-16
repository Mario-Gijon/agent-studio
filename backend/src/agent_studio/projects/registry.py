"""Versioned XDG-backed project registry and local settings."""

from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_studio.local_security import agent_data_dir, config_home
from agent_studio.projects.git import GitOperationError, GitService, RepositoryIdentity
from agent_studio.storage import AtomicJsonStore, StorageError


class ProjectError(RuntimeError):
    """Project registry operation failed safely."""


class ProjectNotFoundError(ProjectError):
    pass


class DuplicateProjectError(ProjectError):
    pass


@dataclass(frozen=True)
class ProjectRecord:
    project_id: str
    name: str
    description: str
    checkout_root: Path
    git_dir: Path
    common_git_dir: Path
    linked_worktree: bool
    created_at: str
    updated_at: str
    retired_at: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.project_id,
            "name": self.name,
            "description": self.description,
            "checkout_root": str(self.checkout_root),
            "git_dir": str(self.git_dir),
            "common_git_dir": str(self.common_git_dir),
            "linked_worktree": self.linked_worktree,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "retired_at": self.retired_at,
        }


def default_settings() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "worktree_root": str(agent_data_dir() / "worktrees"),
        "protected_branches": ["main", "master"],
        "notifications_enabled": True,
    }


def validate_settings(value: Any) -> dict[str, Any]:
    required = {"schema_version", "worktree_root", "protected_branches"}
    if not isinstance(value, dict) or frozenset(value) not in {
        frozenset(required),
        frozenset(required | {"notifications_enabled"}),
    }:
        raise ValueError("invalid settings keys")
    root = value.get("worktree_root")
    protected = value.get("protected_branches")
    notifications_enabled = value.get("notifications_enabled", True)
    if value.get("schema_version") != 1 or not isinstance(root, str):
        raise ValueError("invalid settings version or worktree root")
    if not isinstance(notifications_enabled, bool):
        raise ValueError("invalid notification preference")
    path = Path(root).expanduser()
    if not path.is_absolute():
        raise ValueError("worktree root must be absolute")
    if not isinstance(protected, list) or any(
        not isinstance(item, str) or not item or len(item) > 255 for item in protected
    ):
        raise ValueError("invalid protected branch list")
    normalized_protected = ["main", "master"]
    seen = {"main", "master"}
    for branch in protected:
        folded = branch.casefold()
        if folded not in seen:
            normalized_protected.append(branch)
            seen.add(folded)
    return {
        "schema_version": 1,
        "worktree_root": str(path.resolve(strict=False)),
        "protected_branches": normalized_protected,
        "notifications_enabled": notifications_enabled,
    }


def validate_project_registry(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"schema_version", "projects"}:
        raise ValueError("invalid project registry keys")
    projects = value.get("projects")
    if value.get("schema_version") != 1 or not isinstance(projects, list):
        raise ValueError("invalid project registry version")
    result: list[dict[str, Any]] = []
    ids: set[str] = set()
    roots: set[str] = set()
    required = {
        "id",
        "name",
        "description",
        "checkout_root",
        "git_dir",
        "common_git_dir",
        "linked_worktree",
        "created_at",
        "updated_at",
        "retired_at",
    }
    for item in projects:
        if not isinstance(item, dict) or set(item) != required:
            raise ValueError("invalid project record keys")
        project_id = item.get("id")
        name, description = item.get("name"), item.get("description")
        root, git_dir, common_dir = (
            item.get("checkout_root"),
            item.get("git_dir"),
            item.get("common_git_dir"),
        )
        retired = item.get("retired_at")
        if (
            not isinstance(project_id, str)
            or str(uuid.UUID(project_id)) != project_id
            or project_id in ids
            or not isinstance(name, str)
            or not 1 <= len(name) <= 128
            or not isinstance(description, str)
            or len(description) > 2000
            or any(
                not isinstance(path, str) or not Path(path).is_absolute()
                for path in (root, git_dir, common_dir)
            )
            or not isinstance(item.get("linked_worktree"), bool)
            or (retired is not None and not isinstance(retired, str))
        ):
            raise ValueError("invalid project record")
        _validate_timestamp(item.get("created_at"))
        _validate_timestamp(item.get("updated_at"))
        if retired is not None:
            _validate_timestamp(retired)
        canonical_root = str(Path(root).resolve(strict=False))
        if canonical_root in roots:
            raise ValueError("duplicate registered checkout path")
        ids.add(project_id)
        roots.add(canonical_root)
        result.append(dict(item))
    return {"schema_version": 1, "projects": result}


def _validate_timestamp(value: Any) -> None:
    if not isinstance(value, str):
        raise ValueError("timestamp is required")
    datetime.fromisoformat(value)


class ProjectRegistry:
    def __init__(
        self,
        *,
        path: Path | None = None,
        git: GitService | None = None,
    ) -> None:
        self.git = git or GitService()
        self.store = AtomicJsonStore(
            path or agent_data_dir() / "projects.json",
            default_factory=lambda: {"schema_version": 1, "projects": []},
            validator=validate_project_registry,
        )

    def register(
        self,
        path: str | Path,
        *,
        name: str | None = None,
        description: str = "",
    ) -> ProjectRecord:
        identity = self.git.inspect_repository(path)
        now = _now()
        chosen_name = (name or identity.checkout_root.name).strip()
        if not chosen_name or len(chosen_name) > 128 or len(description) > 2000:
            raise ProjectError("Project name or description is invalid")

        def mutate(document: dict[str, Any]) -> dict[str, Any]:
            for item in document["projects"]:
                if Path(item["checkout_root"]).resolve(strict=False) == identity.checkout_root:
                    if item["retired_at"] is None:
                        raise DuplicateProjectError("This checkout is already registered")
                    item["name"] = chosen_name
                    item["description"] = description
                    item["git_dir"] = str(identity.git_dir)
                    item["common_git_dir"] = str(identity.common_git_dir)
                    item["linked_worktree"] = identity.linked_worktree
                    item["updated_at"] = now
                    item["retired_at"] = None
                    return document
            record = {
                "id": str(uuid.uuid4()),
                "name": chosen_name,
                "description": description,
                "checkout_root": str(identity.checkout_root),
                "git_dir": str(identity.git_dir),
                "common_git_dir": str(identity.common_git_dir),
                "linked_worktree": identity.linked_worktree,
                "created_at": now,
                "updated_at": now,
                "retired_at": None,
            }
            document["projects"].append(record)
            return document

        try:
            document = self.store.update(mutate)
        except StorageError:
            raise
        return _record(_find_project(document, identity.checkout_root))

    def list(self, *, include_retired: bool = False) -> list[ProjectRecord]:
        document = self.store.read()
        items = [
            item for item in document["projects"] if include_retired or item["retired_at"] is None
        ]
        return [_record(item) for item in items]

    def get(self, project_id: str, *, include_retired: bool = False) -> ProjectRecord:
        document = self.store.read()
        item = next((entry for entry in document["projects"] if entry["id"] == project_id), None)
        if item is None or (item["retired_at"] is not None and not include_retired):
            raise ProjectNotFoundError("Project is not registered")
        return _record(item)

    def identity(self, project_id: str) -> tuple[ProjectRecord, RepositoryIdentity]:
        record = self.get(project_id)
        try:
            identity = self.git.verify_identity(
                record.checkout_root,
                record.common_git_dir,
                record.git_dir,
            )
        except GitOperationError as exc:
            raise ProjectError("Registered repository is unavailable or changed") from exc
        return record, identity

    def inspect(self, project_id: str) -> dict[str, Any]:
        record, identity = self.identity(project_id)
        return {"project": record.as_dict(), "git": self.git.inspect(identity)}

    def review_git(self, project_id: str) -> dict[str, Any]:
        record, identity = self.identity(project_id)
        return {
            "project": record.as_dict(),
            "git": self.git.inspect(identity),
            "diff": {
                "unstaged": self.git.diff(identity),
                "staged": self.git.diff(identity, staged=True),
            },
        }

    def update_metadata(
        self,
        project_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> ProjectRecord:
        if name is None and description is None:
            raise ProjectError("No project metadata was supplied")
        if name is not None and (not name.strip() or len(name.strip()) > 128):
            raise ProjectError("Project name is invalid")
        if description is not None and len(description) > 2000:
            raise ProjectError("Project description is too long")
        now = _now()

        def mutate(document: dict[str, Any]) -> dict[str, Any]:
            item = next(
                (entry for entry in document["projects"] if entry["id"] == project_id), None
            )
            if item is None or item["retired_at"] is not None:
                raise ProjectNotFoundError("Project is not registered")
            if name is not None:
                item["name"] = name.strip()
            if description is not None:
                item["description"] = description
            item["updated_at"] = now
            return document

        document = self.store.update(mutate)
        return _record(next(item for item in document["projects"] if item["id"] == project_id))

    def retire(self, project_id: str) -> ProjectRecord:
        now = _now()

        def mutate(document: dict[str, Any]) -> dict[str, Any]:
            item = next(
                (entry for entry in document["projects"] if entry["id"] == project_id), None
            )
            if item is None:
                raise ProjectNotFoundError("Project is not registered")
            if item["retired_at"] is None:
                item["retired_at"] = now
                item["updated_at"] = now
            return document

        document = self.store.update(mutate)
        return _record(next(item for item in document["projects"] if item["id"] == project_id))


class SettingsService:
    def __init__(self, path: Path | None = None) -> None:
        self._policy_lock = threading.RLock()
        self.store = AtomicJsonStore(
            path or config_home() / "agent-studio" / "settings.json",
            default_factory=default_settings,
            validator=validate_settings,
        )

    def get(self) -> dict[str, Any]:
        return self.store.read()

    @contextmanager
    def policy_guard(self):
        """Keep API policy updates from racing an authorized Git mutation."""
        with self._policy_lock:
            yield

    def update(
        self,
        *,
        worktree_root: str | None = None,
        protected_branches: list[str] | None = None,
        notifications_enabled: bool | None = None,
    ) -> dict[str, Any]:
        normalized_root: str | None = None
        if worktree_root is not None:
            path = Path(worktree_root).expanduser()
            if not path.is_absolute():
                raise ProjectError("Worktree root must be an absolute path")
            normalized_root = str(path.resolve(strict=False))

        def mutate(current: dict[str, Any]) -> dict[str, Any]:
            updated = dict(current)
            if normalized_root is not None:
                updated["worktree_root"] = normalized_root
            if protected_branches is not None:
                updated["protected_branches"] = protected_branches
            if notifications_enabled is not None:
                updated["notifications_enabled"] = notifications_enabled
            return updated

        with self._policy_lock:
            try:
                return self.store.update(mutate)
            except (ValueError, StorageError, TypeError) as exc:
                raise ProjectError("Project settings are invalid or could not be saved") from exc


def _record(value: dict[str, Any]) -> ProjectRecord:
    return ProjectRecord(
        project_id=value["id"],
        name=value["name"],
        description=value["description"],
        checkout_root=Path(value["checkout_root"]),
        git_dir=Path(value["git_dir"]),
        common_git_dir=Path(value["common_git_dir"]),
        linked_worktree=value["linked_worktree"],
        created_at=value["created_at"],
        updated_at=value["updated_at"],
        retired_at=value["retired_at"],
    )


def _find_project(document: dict[str, Any], root: Path) -> dict[str, Any]:
    return next(
        item
        for item in document["projects"]
        if Path(item["checkout_root"]).resolve(strict=False) == root
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()
