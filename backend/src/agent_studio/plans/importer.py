"""Secure import, validation, and integrity tracking for plan format v1."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import tempfile
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from yaml.events import AliasEvent, MappingStartEvent, SequenceStartEvent
from yaml.nodes import MappingNode

from agent_studio.storage import AtomicJsonStore

MAX_ARCHIVE_BYTES = 15 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_SINGLE_FILE_BYTES = 10 * 1024 * 1024
MAX_PLAN_FILES = 512
MAX_DIRECTORY_DEPTH = 64
MAX_COMPRESSION_RATIO = 200
MAX_YAML_BYTES = 2 * 1024 * 1024
MAX_YAML_NODES = 50_000
MAX_YAML_DEPTH = 64
EFFORT_RANK = {"low": 0, "medium": 1, "high": 2, "xhigh": 3}
_PACKAGE_SCHEMA_PATH = Path(__file__).parent / "schemas" / "plan-v1.schema.json"
_REPOSITORY_SCHEMA_PATH = Path(__file__).resolve().parents[4] / "schemas" / "plan-v1.schema.json"
SCHEMA_PATH = _PACKAGE_SCHEMA_PATH if _PACKAGE_SCHEMA_PATH.is_file() else _REPOSITORY_SCHEMA_PATH


class PlanImportError(ValueError):
    """Plan input was rejected before it could be stored or used."""

    def __init__(self, message: str, issues: list[str] | None = None) -> None:
        super().__init__(message)
        self.issues = issues or [message]


class SnapshotIntegrityError(PlanImportError):
    """A managed plan snapshot no longer matches its recorded hashes."""


@dataclass(frozen=True)
class ValidatedPlan:
    manifest: dict[str, Any]
    topological_order: list[str]
    files: dict[str, bytes]
    plan_hash: str

    def summary(self) -> dict[str, Any]:
        return {
            "schema_version": self.manifest["schema_version"],
            "project_name": self.manifest["project"]["name"],
            "implementation_id": self.manifest["implementation"]["id"],
            "implementation_title": self.manifest["implementation"]["title"],
            "milestones": [
                {
                    "id": item["id"],
                    "title": item["title"],
                    "depends_on": item["depends_on"],
                    "specification": item["specification"],
                }
                for item in self.manifest["milestones"]
            ],
            "topological_order": self.topological_order,
            "plan_hash": self.plan_hash,
        }


class _BoundedSafeLoader(yaml.SafeLoader):
    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._node_count = 0
        self._depth = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(AliasEvent):
            raise PlanImportError("YAML aliases are not allowed in plan manifests")
        event = self.peek_event()
        if getattr(event, "anchor", None) is not None:
            raise PlanImportError("YAML anchors are not allowed in plan manifests")
        self._node_count += 1
        if self._node_count > MAX_YAML_NODES:
            raise PlanImportError("YAML manifest contains too many nodes")
        is_container = self.check_event(MappingStartEvent, SequenceStartEvent)
        if is_container:
            self._depth += 1
            if self._depth > MAX_YAML_DEPTH:
                raise PlanImportError("YAML manifest nesting exceeds the supported depth")
        try:
            return super().compose_node(parent, index)
        finally:
            if is_container:
                self._depth -= 1

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[str, Any]:
        if not isinstance(node, MappingNode):
            raise PlanImportError("YAML mappings must be objects")
        result: dict[str, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise PlanImportError("YAML mapping keys must be strings")
            if key in result:
                raise PlanImportError(f"YAML contains a duplicate key: {key}")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def load_manifest(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_YAML_BYTES:
        raise PlanImportError("plan.yaml exceeds the 2 MiB limit")
    try:
        text = data.decode("utf-8", errors="strict")
        loader = _BoundedSafeLoader(text)
        try:
            value = loader.get_single_data()
        finally:
            loader.dispose()
    except PlanImportError:
        raise
    except (UnicodeError, yaml.YAMLError, RecursionError) as exc:
        raise PlanImportError("plan.yaml is invalid or unsafe YAML") from exc
    if not isinstance(value, dict):
        raise PlanImportError("plan.yaml must contain one object")
    return value


def validate_files(files: dict[str, bytes]) -> ValidatedPlan:
    if not files:
        raise PlanImportError("Plan input contains no files")
    normalized_files: dict[str, bytes] = {}
    seen_folded: set[str] = set()
    total = 0
    for raw_path, content in files.items():
        path = _safe_relative_path(raw_path)
        folded = unicodedata.normalize("NFC", path).casefold()
        if folded in seen_folded:
            raise PlanImportError("Plan contains case or Unicode-colliding paths")
        seen_folded.add(folded)
        if not isinstance(content, bytes):
            raise PlanImportError("Plan file contents must be bytes")
        if len(content) > MAX_SINGLE_FILE_BYTES:
            raise PlanImportError(f"Plan file exceeds the 10 MiB limit: {path}")
        total += len(content)
        if total > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise PlanImportError("Plan exceeds the 50 MiB total file limit")
        if Path(path).suffix.lower() in {
            ".md",
            ".markdown",
            ".yaml",
            ".yml",
            ".json",
            ".txt",
            ".toml",
            ".csv",
            ".xml",
        }:
            try:
                content.decode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise PlanImportError(f"Text file is not valid UTF-8: {path}") from exc
        normalized_files[path] = content
    if len(normalized_files) > MAX_PLAN_FILES:
        raise PlanImportError("Plan contains more than 512 files")
    _reject_file_directory_collisions(normalized_files)
    manifest_bytes = normalized_files.get("plan.yaml")
    if manifest_bytes is None:
        raise PlanImportError("plan.yaml must be at the root of the plan")
    if normalized_files.get("PLAN.md") is None:
        raise PlanImportError("PLAN.md must be present at the root of the plan")
    manifest = load_manifest(manifest_bytes)
    _validate_schema(manifest)
    order = _validate_semantics(manifest, normalized_files)
    digest = calculate_plan_hash(normalized_files)
    return ValidatedPlan(manifest, order, normalized_files, digest)


def validate_directory(folder: str | Path) -> ValidatedPlan:
    raw_root = Path(folder).expanduser()
    try:
        if raw_root.is_symlink():
            raise PlanImportError("Plan folder must not be a symbolic link")
    except OSError as exc:
        raise PlanImportError("Plan folder is not available") from exc
    try:
        root = raw_root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise PlanImportError("Plan folder is not available") from exc
    if not root.is_dir():
        raise PlanImportError("Plan folder must be a regular directory")
    files: dict[str, bytes] = {}
    total = 0
    entry_count = 0

    def visit(directory_fd: int, prefix: str, depth: int) -> None:
        nonlocal total, entry_count
        if depth > MAX_DIRECTORY_DEPTH:
            raise PlanImportError("Plan folder nesting exceeds the 64-directory limit")
        try:
            with os.scandir(directory_fd) as iterator:
                for entry in iterator:
                    entry_count += 1
                    if entry_count > MAX_PLAN_FILES:
                        raise PlanImportError("Plan folder contains more than 512 entries")
                    relative = f"{prefix}/{entry.name}" if prefix else entry.name
                    relative = _safe_relative_path(relative)
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        child_fd = os.open(
                            entry.name,
                            os.O_RDONLY
                            | getattr(os, "O_DIRECTORY", 0)
                            | getattr(os, "O_NOFOLLOW", 0),
                            dir_fd=directory_fd,
                        )
                        try:
                            child_info = os.fstat(child_fd)
                            if (child_info.st_dev, child_info.st_ino) != (info.st_dev, info.st_ino):
                                raise PlanImportError("Plan folder changed during validation")
                            visit(child_fd, relative, depth + 1)
                        finally:
                            os.close(child_fd)
                    elif stat.S_ISREG(info.st_mode):
                        file_fd = os.open(
                            entry.name,
                            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                            dir_fd=directory_fd,
                        )
                        try:
                            file_info = os.fstat(file_fd)
                            if not stat.S_ISREG(file_info.st_mode) or (
                                file_info.st_dev,
                                file_info.st_ino,
                            ) != (info.st_dev, info.st_ino):
                                raise PlanImportError("Plan file changed during validation")
                            content = _read_regular_fd(file_fd, MAX_SINGLE_FILE_BYTES)
                        finally:
                            os.close(file_fd)
                        total += len(content)
                        if total > MAX_TOTAL_UNCOMPRESSED_BYTES:
                            raise PlanImportError("Plan folder exceeds the 50 MiB total file limit")
                        files[relative] = content
                    else:
                        raise PlanImportError("Plan folders may contain regular files only")
        except PlanImportError:
            raise
        except OSError as exc:
            raise PlanImportError("Plan folder could not be read safely") from exc

    try:
        root_fd = os.open(
            root,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            if not stat.S_ISDIR(os.fstat(root_fd).st_mode):
                raise PlanImportError("Plan folder must be a regular directory")
            visit(root_fd, "", 0)
        finally:
            os.close(root_fd)
    except PlanImportError:
        raise
    except OSError as exc:
        raise PlanImportError("Plan folder could not be read safely") from exc
    return validate_files(files)


def validate_uploaded_entries(entries: list[tuple[str, bytes]]) -> ValidatedPlan:
    if not entries or len(entries) > MAX_PLAN_FILES:
        raise PlanImportError("Folder upload contains an invalid number of files")
    files: dict[str, bytes] = {}
    total = 0
    for name, content in entries:
        path = _safe_relative_path(name)
        if path in files:
            raise PlanImportError("Folder upload contains duplicate paths")
        total += len(content)
        if len(content) > MAX_SINGLE_FILE_BYTES or total > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise PlanImportError("Folder upload exceeds supported file size limits")
        files[path] = content
    return validate_files(files)


def validate_zip(archive: bytes) -> ValidatedPlan:
    if len(archive) > MAX_ARCHIVE_BYTES:
        raise PlanImportError("ZIP exceeds the 15 MiB compressed size limit")
    try:
        zip_file = zipfile.ZipFile(io.BytesIO(archive))
    except (zipfile.BadZipFile, OSError) as exc:
        raise PlanImportError("ZIP is corrupt or unsupported") from exc
    files: dict[str, bytes] = {}
    seen: set[str] = set()
    declared_total = 0
    try:
        infos = zip_file.infolist()
        if not infos or len(infos) > MAX_PLAN_FILES:
            raise PlanImportError("ZIP contains an invalid number of entries")
        validated: list[tuple[zipfile.ZipInfo, str]] = []
        for info in infos:
            if info.flag_bits & 0x1:
                raise PlanImportError("Encrypted ZIP entries are not supported")
            directory = info.is_dir()
            raw_name = info.filename[:-1] if directory else info.filename
            path = _safe_relative_path(raw_name)
            folded = unicodedata.normalize("NFC", path).casefold()
            if folded in seen:
                raise PlanImportError("ZIP contains duplicate or colliding paths")
            seen.add(folded)
            mode = (info.external_attr >> 16) & 0xFFFF
            file_type = stat.S_IFMT(mode)
            if directory:
                if file_type not in {0, stat.S_IFDIR}:
                    raise PlanImportError("ZIP contains a non-directory special entry")
            elif file_type not in {0, stat.S_IFREG}:
                raise PlanImportError("ZIP symlinks and special files are not allowed")
            if info.file_size < 0 or info.file_size > MAX_SINGLE_FILE_BYTES:
                raise PlanImportError("ZIP entry exceeds the 10 MiB file limit")
            if info.file_size and not info.compress_size:
                raise PlanImportError("ZIP entry has an invalid compression size")
            if info.compress_size and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
                raise PlanImportError("ZIP entry exceeds the compression ratio limit")
            if not directory:
                declared_total += info.file_size
                if declared_total > MAX_TOTAL_UNCOMPRESSED_BYTES:
                    raise PlanImportError("ZIP exceeds the 50 MiB uncompressed size limit")
            validated.append((info, path))
        _reject_zip_file_directory_collisions(validated)
        actual_total = 0
        for info, path in validated:
            if info.is_dir():
                continue
            with zip_file.open(info, "r") as stream:
                content = stream.read(MAX_SINGLE_FILE_BYTES + 1)
            if len(content) != info.file_size or len(content) > MAX_SINGLE_FILE_BYTES:
                raise PlanImportError("ZIP entry content size does not match its directory record")
            actual_total += len(content)
            if actual_total > MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise PlanImportError("ZIP exceeds the uncompressed size limit")
            files[path] = content
    except PlanImportError:
        raise
    except (OSError, RuntimeError, zipfile.BadZipFile, EOFError) as exc:
        raise PlanImportError("ZIP entry could not be read safely") from exc
    finally:
        zip_file.close()
    return validate_files(files)


def calculate_plan_hash(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        path_bytes = path.encode("utf-8")
        content = files[path]
        digest.update(len(path_bytes).to_bytes(4, "big"))
        digest.update(path_bytes)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


class PlanSnapshotStore:
    def __init__(self, data_root: Path) -> None:
        self.data_root = data_root.expanduser().resolve(strict=False)

    def import_plan(
        self, project_id: str, validated: ValidatedPlan, source_name: str
    ) -> dict[str, Any]:
        project_id = _stable_id(project_id)
        snapshot_id = str(uuid.uuid4())
        try:
            self.data_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.data_root.is_symlink():
                raise PlanImportError("Managed plan storage must not be a symbolic link")
        except OSError as exc:
            raise PlanImportError("Managed plan storage is unavailable") from exc
        project_root = self.data_root / "projects" / project_id
        plans_dir = project_root / "plans"
        _ensure_managed_directory(self.data_root, plans_dir)
        destination = plans_dir / snapshot_id
        stage = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=plans_dir))
        records: list[dict[str, Any]] = []
        destination_created = False
        try:
            for relative, content in sorted(validated.files.items()):
                path = _safe_relative_path(relative)
                target = stage.joinpath(*PurePosixPath(path).parts)
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = os.open(
                    target,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(target, 0o400)
                records.append(
                    {
                        "path": path,
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "size": len(content),
                    }
                )
            for current, dirs, _files in os.walk(stage, topdown=False):
                for name in dirs:
                    os.chmod(Path(current) / name, 0o500)
                os.chmod(current, 0o500)
            os.replace(stage, destination)
            destination_created = True
            plans_fd = os.open(plans_dir, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(plans_fd)
            finally:
                os.close(plans_fd)
        except OSError as exc:
            _remove_owned_snapshot(destination if destination_created else stage)
            raise PlanImportError("Validated plan snapshot could not be stored") from exc

        record = {
            "id": snapshot_id,
            "project_id": project_id,
            "schema_version": "1.0",
            "plan_hash": validated.plan_hash,
            "snapshot_path": str(destination.relative_to(self.data_root)),
            "files": records,
            "file_count": len(records),
            "total_bytes": sum(item["size"] for item in records),
            "source_name": Path(source_name).name[:255],
            "created_at": datetime.now(UTC).isoformat(),
            "topological_order": validated.topological_order,
            "summary": validated.summary(),
        }
        try:
            self._store(project_id).update(
                lambda document: {**document, "plans": [*document["plans"], record]}
            )
        except Exception:
            _remove_owned_snapshot(destination)
            raise
        return record

    def list(self, project_id: str) -> list[dict[str, Any]]:
        project_id = _stable_id(project_id)
        records = list(self._store(project_id).read()["plans"])
        verified: list[dict[str, Any]] = []
        for item in records:
            record, plan = self.verify(project_id, item["id"])
            verified.append({**record, "summary": plan.summary()})
        return verified

    def get(self, project_id: str, snapshot_id: str) -> dict[str, Any]:
        project_id = _stable_id(project_id)
        _stable_id(snapshot_id)
        return _find_snapshot(self._store(project_id).read(), snapshot_id)

    def verify(self, project_id: str, snapshot_id: str) -> tuple[dict[str, Any], ValidatedPlan]:
        record = self.get(project_id, snapshot_id)
        relative = _safe_relative_path(record["snapshot_path"])
        if relative != f"projects/{project_id}/plans/{snapshot_id}":
            raise SnapshotIntegrityError("Plan snapshot metadata escaped its managed storage")
        snapshot_raw = self.data_root / relative
        plans_raw = self.data_root / "projects" / project_id / "plans"
        try:
            _reject_symlink_components(self.data_root, snapshot_raw)
            snapshot = snapshot_raw.resolve(strict=True)
            plans_root = plans_raw.resolve(strict=True)
        except OSError as exc:
            raise SnapshotIntegrityError("Plan snapshot is missing or unsafe") from exc
        if not snapshot.is_relative_to(plans_root):
            raise SnapshotIntegrityError("Plan snapshot escaped its managed storage")
        files: dict[str, bytes] = {}
        actual_paths: set[str] = set()
        for current, dirs, names in os.walk(snapshot, topdown=True, followlinks=False):
            for name in dirs:
                path = Path(current) / name
                if path.is_symlink() or not path.is_dir():
                    raise SnapshotIntegrityError("Plan snapshot contains an unsafe directory")
            for name in names:
                path = Path(current) / name
                if not stat.S_ISREG(path.lstat().st_mode):
                    raise SnapshotIntegrityError("Plan snapshot contains an unsafe file")
                relative = path.relative_to(snapshot).as_posix()
                actual_paths.add(relative)
                files[relative] = _read_regular_file_nofollow(path, MAX_SINGLE_FILE_BYTES)
        expected = {item["path"]: item for item in record["files"]}
        if actual_paths != set(expected):
            raise SnapshotIntegrityError("Plan snapshot file set changed")
        for path, content in files.items():
            if (
                hashlib.sha256(content).hexdigest() != expected[path]["sha256"]
                or len(content) != expected[path]["size"]
            ):
                raise SnapshotIntegrityError("Plan snapshot file content changed")
        validated = validate_files(files)
        if validated.plan_hash != record["plan_hash"]:
            raise SnapshotIntegrityError("Plan snapshot hash changed")
        if (
            validated.topological_order != record["topological_order"]
            or len(files) != record["file_count"]
            or sum(len(content) for content in files.values()) != record["total_bytes"]
            or validated.summary() != record["summary"]
        ):
            raise SnapshotIntegrityError("Plan snapshot metadata changed")
        return record, validated

    def _store(self, project_id: str) -> AtomicJsonStore:
        return AtomicJsonStore(
            self.data_root / "projects" / project_id / "plans.json",
            default_factory=lambda: {"schema_version": 1, "plans": []},
            validator=_validate_plan_registry,
        )


def _validate_schema(manifest: dict[str, Any]) -> None:
    try:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)
        errors = sorted(
            validator.iter_errors(manifest), key=lambda error: list(error.absolute_path)
        )
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise PlanImportError("Versioned plan schema is unavailable") from exc
    if errors:
        issues = [f"{_json_path(error.absolute_path)}: {error.message}" for error in errors[:32]]
        raise PlanImportError("plan.yaml does not match schema v1", issues)


def _validate_semantics(manifest: dict[str, Any], files: dict[str, bytes]) -> list[str]:
    if manifest["git"].get("auto_merge") is not False:
        raise PlanImportError("Automatic merge is prohibited")
    if manifest["defaults"].get("model") != "gpt-6-luna":
        raise PlanImportError("Only gpt-6-luna is supported")
    milestones = manifest["milestones"]
    ids = [item["id"] for item in milestones]
    if len({item.casefold() for item in ids}) != len(ids):
        raise PlanImportError("Milestone IDs must be unique, including case variants")
    id_set = set(ids)
    positions = {item: index for index, item in enumerate(ids)}
    graph: dict[str, list[str]] = {}
    for milestone in milestones:
        milestone_id = milestone["id"]
        spec_path = _safe_relative_path(milestone["specification"])
        if not spec_path.endswith(".md") or spec_path not in files:
            raise PlanImportError(
                f"Milestone specification is missing or not Markdown: {milestone_id}"
            )
        dependencies = milestone["depends_on"]
        missing = [dependency for dependency in dependencies if dependency not in id_set]
        if missing:
            raise PlanImportError(f"Milestone {milestone_id} depends on an unknown ID")
        if milestone_id in dependencies:
            raise PlanImportError(f"Milestone {milestone_id} cannot depend on itself")
        graph[milestone_id] = list(dependencies)
        _validate_reasoning(manifest["defaults"]["reasoning"], milestone_id="defaults")
        if "reasoning" in milestone:
            _validate_reasoning(milestone["reasoning"], milestone_id=milestone_id, partial=True)
        refs = milestone.get("references", [])
        ref_paths: set[str] = set()
        for reference in refs:
            reference_path = _safe_relative_path(reference["path"])
            if reference_path in ref_paths:
                raise PlanImportError(f"Milestone {milestone_id} has duplicate references")
            if reference_path not in files:
                raise PlanImportError(f"Milestone reference is missing: {reference_path}")
            ref_paths.add(reference_path)
        commands = milestone.get("validation", {}).get("commands", [])
        command_ids: set[str] = set()
        for command in commands:
            command_id = command["id"].casefold()
            if command_id in command_ids:
                raise PlanImportError(f"Milestone {milestone_id} has duplicate validation IDs")
            command_ids.add(command_id)
            _validate_command_directory(command["cwd"])
            if not command["command"].strip() or "\x00" in command["command"]:
                raise PlanImportError(f"Milestone {milestone_id} has an invalid command proposal")
    return _stable_topological_order(ids, graph, positions)


def _validate_reasoning(
    reasoning: dict[str, Any], *, milestone_id: str, partial: bool = False
) -> None:
    for role, profile in reasoning.items():
        if role not in {"orchestrator", "implementer", "validator"}:
            raise PlanImportError(f"Unknown reasoning role in {milestone_id}")
        initial, maximum = profile["initial"], profile["max"]
        if EFFORT_RANK[initial] > EFFORT_RANK[maximum]:
            raise PlanImportError(f"Initial effort exceeds maximum for {role} in {milestone_id}")


def _validate_command_directory(value: str) -> None:
    if value == ".":
        return
    normalized = _safe_relative_path(value)
    if normalized != value:
        raise PlanImportError("Validation working directories must use normalized relative paths")


def _stable_topological_order(
    ids: list[str], graph: dict[str, list[str]], positions: dict[str, int]
) -> list[str]:
    remaining = {node: set(dependencies) for node, dependencies in graph.items()}
    order: list[str] = []
    while remaining:
        ready = sorted(
            (node for node, dependencies in remaining.items() if not dependencies),
            key=positions.__getitem__,
        )
        if not ready:
            raise PlanImportError("Milestone dependencies contain a cycle")
        for node in ready:
            order.append(node)
            remaining.pop(node)
        for dependencies in remaining.values():
            dependencies.difference_update(ready)
    return order


def _safe_relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise PlanImportError("Plan path is empty or too long")
    if value.startswith(("/", "\\")) or "\\" in value or "\x00" in value:
        raise PlanImportError("Plan paths must be relative POSIX paths")
    if re.match(r"^[A-Za-z]:", value) or value.startswith("//"):
        raise PlanImportError("Absolute and drive-prefixed paths are not allowed")
    pure = PurePosixPath(value)
    if any(part in {"", ".", ".."} for part in value.split("/")):
        raise PlanImportError("Path traversal and non-normalized paths are not allowed")
    if any(len(part) > 255 for part in pure.parts):
        raise PlanImportError("Plan path component exceeds the 255 character limit")
    if pure.is_absolute() or pure.as_posix() != value:
        raise PlanImportError("Plan path is not a normalized relative path")
    return value


def _reject_file_directory_collisions(files: dict[str, bytes]) -> None:
    names = {unicodedata.normalize("NFC", path).casefold() for path in files}
    for path in files:
        parts = PurePosixPath(path).parts
        for index in range(1, len(parts)):
            prefix = unicodedata.normalize(
                "NFC", PurePosixPath(*parts[:index]).as_posix()
            ).casefold()
            if prefix in names:
                raise PlanImportError("Plan paths collide as files and directories")


def _reject_zip_file_directory_collisions(
    entries: list[tuple[zipfile.ZipInfo, str]],
) -> None:
    files = {
        unicodedata.normalize("NFC", path).casefold() for info, path in entries if not info.is_dir()
    }
    for path in files:
        parts = PurePosixPath(path).parts
        for index in range(1, len(parts)):
            prefix = unicodedata.normalize(
                "NFC", PurePosixPath(*parts[:index]).as_posix()
            ).casefold()
            if prefix in files:
                raise PlanImportError("ZIP paths collide as files and directories")


def _read_regular_file_nofollow(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise PlanImportError("Plan path is not a supported regular file")
        chunks: list[bytes] = []
        total = 0
        while chunk := os.read(fd, min(64 * 1024, limit + 1 - total)):
            total += len(chunk)
            if total > limit:
                raise PlanImportError("Plan file exceeds the supported size limit")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _read_regular_fd(fd: int, limit: int) -> bytes:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise PlanImportError("Plan path is not a supported regular file")
    chunks: list[bytes] = []
    total = 0
    while chunk := os.read(fd, min(64 * 1024, limit + 1 - total)):
        total += len(chunk)
        if total > limit:
            raise PlanImportError("Plan file exceeds the supported size limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _validate_plan_registry(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"schema_version", "plans"}:
        raise ValueError("invalid plan registry")
    plans = value.get("plans")
    if value.get("schema_version") != 1 or not isinstance(plans, list):
        raise ValueError("invalid plan registry version")
    ids: set[str] = set()
    for item in plans:
        required = {
            "id",
            "project_id",
            "schema_version",
            "plan_hash",
            "snapshot_path",
            "files",
            "file_count",
            "total_bytes",
            "source_name",
            "created_at",
            "topological_order",
            "summary",
        }
        if not isinstance(item, dict) or set(item) != required:
            raise ValueError("invalid plan record")
        _stable_id(item["id"])
        _stable_id(item["project_id"])
        if item["id"] in ids:
            raise ValueError("duplicate plan snapshot id")
        ids.add(item["id"])
        if (
            item["schema_version"] != "1.0"
            or not isinstance(item["plan_hash"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", item["plan_hash"])
            or item["snapshot_path"] != f"projects/{item['project_id']}/plans/{item['id']}"
            or not isinstance(item["files"], list)
            or not isinstance(item["summary"], dict)
            or not isinstance(item["topological_order"], list)
            or any(not isinstance(value, str) for value in item["topological_order"])
            or not isinstance(item["file_count"], int)
            or item["file_count"] != len(item["files"])
            or not isinstance(item["total_bytes"], int)
            or item["total_bytes"] < 0
            or not isinstance(item["source_name"], str)
        ):
            raise ValueError("invalid plan snapshot metadata")
        paths: set[str] = set()
        total_bytes = 0
        for file in item["files"]:
            if not isinstance(file, dict) or set(file) != {"path", "sha256", "size"}:
                raise ValueError("invalid plan snapshot file")
            path = _safe_relative_path(file["path"])
            if path in paths or not re.fullmatch(r"[0-9a-f]{64}", str(file["sha256"])):
                raise ValueError("duplicate or invalid plan snapshot file")
            if not isinstance(file["size"], int) or file["size"] < 0:
                raise ValueError("invalid plan snapshot file size")
            paths.add(path)
            total_bytes += file["size"]
        if total_bytes != item["total_bytes"]:
            raise ValueError("invalid plan snapshot total size")
        _validate_plan_timestamp(item["created_at"])
    return {"schema_version": 1, "plans": list(plans)}


def _validate_plan_timestamp(value: Any) -> None:
    if not isinstance(value, str):
        raise ValueError("invalid plan timestamp")
    datetime.fromisoformat(value)


def _reject_symlink_components(root: Path, target: Path) -> None:
    root = root.resolve(strict=True)
    relative = target.relative_to(root)
    current = root
    for component in relative.parts:
        current = current / component
        if current.is_symlink():
            raise OSError("managed snapshot path contains a symbolic link")


def _ensure_managed_directory(root: Path, target: Path) -> None:
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = root.resolve(strict=True)
    relative = target.relative_to(root)
    current = root
    for component in relative.parts:
        current = current / component
        try:
            current.mkdir(mode=0o700)
        except FileExistsError:
            pass
        if current.is_symlink() or not current.is_dir():
            raise PlanImportError("Managed plan storage contains an unsafe path")


def _remove_owned_snapshot(path: Path) -> None:
    if not path.exists() or path.is_symlink():
        return
    for current, dirs, files in os.walk(path, topdown=True, followlinks=False):
        os.chmod(current, 0o700)
        for name in dirs:
            candidate = Path(current) / name
            if not candidate.is_symlink():
                os.chmod(candidate, 0o700)
        for name in files:
            candidate = Path(current) / name
            if not candidate.is_symlink():
                os.chmod(candidate, 0o600)
    shutil.rmtree(path, ignore_errors=True)


def _find_snapshot(document: dict[str, Any], snapshot_id: str) -> dict[str, Any]:
    record = next((item for item in document["plans"] if item["id"] == snapshot_id), None)
    if record is None:
        raise PlanImportError("Plan snapshot is not registered")
    return record


def _stable_id(value: str) -> str:
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise PlanImportError("Invalid managed identifier") from exc
    if str(parsed) != value:
        raise PlanImportError("Invalid managed identifier")
    return value


def _json_path(path: Any) -> str:
    parts = [str(part) for part in path]
    return ".".join(parts) if parts else "plan.yaml"
