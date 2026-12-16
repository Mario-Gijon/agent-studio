"""Bounded local evidence artifact storage; submissions never affect validation gates."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from agent_studio.executions import ExecutionStore
from agent_studio.storage import AtomicJsonStore, StorageError

MAX_EVIDENCE_FILE_BYTES = 12 * 1024 * 1024
MAX_EVIDENCE_TOTAL_BYTES = 48 * 1024 * 1024
MAX_EVIDENCE_ITEMS = 128
ALLOWED_TYPES = {
    "screenshot",
    "browser_report",
    "test_result",
    "implementation_report",
    "validation_report",
    "other",
}
ALLOWED_ROLES = {"orchestrator", "implementer", "validator", "user"}
ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".json", ".txt", ".csv", ".md"}


class EvidenceError(RuntimeError):
    """Evidence could not be stored or verified safely."""


def _default_index() -> dict[str, Any]:
    return {"schema_version": 1, "items": []}


def _validate_index(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"schema_version", "items"}:
        raise ValueError("evidence index keys are invalid")
    items = value.get("items")
    if (
        value.get("schema_version") != 1
        or not isinstance(items, list)
        or len(items) > MAX_EVIDENCE_ITEMS
    ):
        raise ValueError("evidence index is invalid")
    required = {
        "execution_id",
        "milestone_id",
        "task_id",
        "attempt",
        "role",
        "type",
        "path",
        "created_at",
        "tree_sha",
        "result",
        "source",
        "size",
        "sha256",
    }
    seen: set[str] = set()
    cleaned = []
    for item in items:
        if not isinstance(item, dict) or frozenset(item) not in {
            frozenset(required),
            frozenset(required | {"execution_state"}),
        }:
            raise ValueError("evidence item fields are invalid")
        path = item.get("path")
        if not isinstance(path, str) or not _relative(path) or path in seen:
            raise ValueError("evidence path is invalid or duplicated")
        seen.add(path)
        if item.get("type") not in ALLOWED_TYPES or item.get("role") not in ALLOWED_ROLES:
            raise ValueError("evidence classification is invalid")
        if item.get("source") not in {
            "user_submitted",
            "synthetic",
            "simulated",
            "real",
            "incomplete",
        }:
            raise ValueError("evidence provenance is invalid")
        if (
            not isinstance(item.get("size"), int)
            or not 1 <= item["size"] <= MAX_EVIDENCE_FILE_BYTES
        ):
            raise ValueError("evidence size is invalid")
        if not isinstance(item.get("sha256"), str) or not re.fullmatch(
            r"[0-9a-f]{64}", item["sha256"]
        ):
            raise ValueError("evidence checksum is invalid")
        if item.get("attempt") is not None and (
            not isinstance(item["attempt"], int) or not 1 <= item["attempt"] <= 100
        ):
            raise ValueError("evidence attempt is invalid")
        if item.get("tree_sha") is not None and (
            not isinstance(item["tree_sha"], str)
            or not re.fullmatch(r"[0-9a-f]{40,64}", item["tree_sha"])
        ):
            raise ValueError("evidence tree identity is invalid")
        if not all(
            item.get(key) is None or isinstance(item.get(key), str)
            for key in (
                "execution_id",
                "milestone_id",
                "task_id",
                "created_at",
                "tree_sha",
                "result",
                "source",
                "execution_state",
            )
        ):
            raise ValueError("evidence metadata is invalid")
        cleaned.append(dict(item))
    return {"schema_version": 1, "items": cleaned}


class EvidenceStore:
    def __init__(self, execution_store: ExecutionStore) -> None:
        self.execution_store = execution_store

    def list(self, execution_id: str) -> list[dict[str, Any]]:
        state = self.execution_store.read(execution_id)
        folder = self._folder(execution_id)
        if not folder.exists():
            return []
        index = self._index(execution_id).read()
        for item in index["items"]:
            if (
                item["execution_id"] != execution_id
                or item["milestone_id"] not in state["milestone_order"]
            ):
                raise EvidenceError("stored evidence identity does not match execution")
            path = self._artifact_path(execution_id, item["path"])
            if not path.is_file() or path.is_symlink():
                raise EvidenceError("stored evidence file is missing or unsafe")
            data = path.read_bytes()
            if len(data) != item["size"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
                raise EvidenceError("stored evidence integrity verification failed")
            current_tree = state["milestones"].get(item["milestone_id"], {}).get("tree_sha")
            captured = item.get("execution_state", "UNKNOWN")
            if item["tree_sha"] and current_tree and item["tree_sha"] != current_tree:
                freshness = "stale"
            elif captured == "UNKNOWN":
                freshness = "historical_context_unknown"
            elif captured != state.get("state"):
                freshness = "historical"
            elif item["tree_sha"] is None:
                freshness = "unbound"
            else:
                freshness = "current"
            item["freshness"] = freshness
            item["tree_relationship"] = "unbound" if item["tree_sha"] is None else "tree_bound"
            item["tree_matches_current"] = bool(
                item["tree_sha"] and current_tree and item["tree_sha"] == current_tree
            )
        return index["items"]

    def add(
        self,
        execution_id: str,
        *,
        milestone_id: str,
        filename: str,
        content_base64: str,
        evidence_type: str,
        role: str = "user",
        task_id: str | None = None,
        attempt: int | None = None,
        tree_sha: str | None = None,
        result: str | None = None,
        source: str = "user_submitted",
    ) -> dict[str, Any]:
        state = self.execution_store.read(execution_id)
        if milestone_id not in state["milestone_order"]:
            raise EvidenceError("evidence milestone is outside this execution")
        if task_id is not None and task_id not in {
            item.get("task_id") for item in state.get("tasks", [])
        }:
            raise EvidenceError("evidence task is outside this execution")
        if role not in ALLOWED_ROLES or evidence_type not in ALLOWED_TYPES:
            raise EvidenceError("evidence classification is invalid")
        if source not in {"user_submitted", "synthetic", "simulated", "real", "incomplete"}:
            raise EvidenceError("evidence provenance is invalid")
        if attempt is not None and not 1 <= attempt <= 100:
            raise EvidenceError("evidence attempt is invalid")
        if tree_sha is not None and not re.fullmatch(r"[0-9a-f]{40,64}", tree_sha):
            raise EvidenceError("evidence tree identity is invalid")
        if (
            not isinstance(filename, str)
            or len(filename) > 160
            or filename in {".", ".."}
            or Path(filename).name != filename
        ):
            raise EvidenceError("evidence filename is invalid")
        suffix = Path(filename).suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            raise EvidenceError("evidence file type is not allowed")
        try:
            data = base64.b64decode(content_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise EvidenceError("evidence data is invalid") from exc
        if not data or len(data) > MAX_EVIDENCE_FILE_BYTES:
            raise EvidenceError("evidence size exceeds the supported limit")
        _validate_content(suffix, data)
        folder = self._folder(execution_id)
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        if folder.is_symlink() or not folder.is_dir():
            raise EvidenceError("evidence output directory is unsafe")
        index_store = self._index(execution_id)
        index = index_store.read()
        if (
            len(index["items"]) >= MAX_EVIDENCE_ITEMS
            or sum(item["size"] for item in index["items"]) + len(data) > MAX_EVIDENCE_TOTAL_BYTES
        ):
            raise EvidenceError("evidence storage limit is reached")
        safe_filename = re.sub(r"[^A-Za-z0-9._-]", "_", filename)[:120]
        relative = f"{milestone_id}/{uuid.uuid4().hex}-{safe_filename}"
        destination = self._artifact_path(execution_id, relative)
        destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if destination.parent.is_symlink() or destination.exists():
            raise EvidenceError("evidence destination is unsafe")
        _atomic_create(destination, data)
        record = {
            "execution_id": execution_id,
            "milestone_id": milestone_id,
            "task_id": task_id,
            "attempt": attempt,
            "role": role,
            "type": evidence_type,
            "path": relative,
            "created_at": datetime.now(UTC).isoformat(),
            "tree_sha": tree_sha,
            "result": result[:160] if isinstance(result, str) else None,
            "source": source,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "execution_state": state.get("state", "UNKNOWN"),
        }
        try:

            def append_record(current: dict[str, Any]) -> dict[str, Any]:
                current_items = current["items"]
                if (
                    len(current_items) >= MAX_EVIDENCE_ITEMS
                    or sum(item["size"] for item in current_items) + len(data)
                    > MAX_EVIDENCE_TOTAL_BYTES
                    or any(item["path"] == relative for item in current_items)
                ):
                    raise EvidenceError("evidence storage limit or path collision is reached")
                return {**current, "items": [*current_items, record]}

            index_store.update(append_record)
        except EvidenceError:
            destination.unlink(missing_ok=True)
            raise
        except (StorageError, ValueError) as exc:
            destination.unlink(missing_ok=True)
            raise EvidenceError("evidence index could not be updated") from exc
        freshness = "unbound" if tree_sha is None else "current"
        return {
            **record,
            "freshness": freshness,
            "tree_relationship": "unbound" if tree_sha is None else "tree_bound",
        }

    def _folder(self, execution_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", execution_id):
            raise EvidenceError("execution identity is invalid")
        return self.execution_store.root / execution_id / "results" / "evidence"

    def _index(self, execution_id: str) -> AtomicJsonStore:
        return AtomicJsonStore(
            self._folder(execution_id) / "index.json",
            default_factory=_default_index,
            validator=_validate_index,
        )

    def _artifact_path(self, execution_id: str, relative: str) -> Path:
        if not _relative(relative):
            raise EvidenceError("evidence path is invalid")
        folder = self._folder(execution_id).resolve(strict=False)
        path = folder / relative
        current = folder
        for part in PurePosixPath(relative).parts:
            current = current / part
            if current.is_symlink():
                raise EvidenceError("evidence path contains a symlink")
        if not path.resolve(strict=False).is_relative_to(folder):
            raise EvidenceError("evidence path leaves the execution directory")
        return path


def _relative(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        bool(value)
        and "\\" not in value
        and not path.is_absolute()
        and all(part not in {"", ".", ".."} for part in path.parts)
    )


def _validate_content(suffix: str, content: bytes) -> None:
    if suffix == ".png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise EvidenceError("PNG evidence signature is invalid")
    if suffix in {".jpg", ".jpeg"} and not content.startswith(b"\xff\xd8\xff"):
        raise EvidenceError("JPEG evidence signature is invalid")
    if suffix == ".webp" and not (content.startswith(b"RIFF") and content[8:12] == b"WEBP"):
        raise EvidenceError("WebP evidence signature is invalid")
    if suffix in {".json", ".txt", ".csv", ".md"}:
        try:
            text = content.decode("utf-8")
            if "\x00" in text:
                raise ValueError("null byte")
            if suffix == ".json":
                json.loads(text)
        except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
            raise EvidenceError("text evidence is not valid UTF-8 or JSON") from exc


def _atomic_create(path: Path, content: bytes) -> None:
    fd = -1
    temporary: str | None = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=".evidence-", dir=path.parent)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            fd = -1
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path, follow_symlinks=False)
        os.unlink(temporary)
    except OSError as exc:
        raise EvidenceError("evidence artifact could not be stored") from exc
    finally:
        if fd >= 0:
            os.close(fd)
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
