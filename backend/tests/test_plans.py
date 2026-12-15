from __future__ import annotations

import stat
import warnings
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

import agent_studio.plans.importer as plan_importer
from agent_studio.plans.importer import (
    PlanImportError,
    PlanSnapshotStore,
    SnapshotIntegrityError,
    calculate_plan_hash,
    validate_directory,
    validate_files,
    validate_uploaded_entries,
    validate_zip,
)

ROOT = Path(__file__).resolve().parents[2]
ORIGINAL_PLAN = ROOT / "docs" / "planning" / "agent-studio-mvp"
MINIMAL_PLAN = ROOT / "examples" / "plan-v1-minimal"
COMPLETE_PLAN = ROOT / "examples" / "plan-v1-complete"


def _files(path: Path = MINIMAL_PLAN) -> dict[str, bytes]:
    return {
        item.relative_to(path).as_posix(): item.read_bytes()
        for item in path.rglob("*")
        if item.is_file()
    }


def _manifest(files: dict[str, bytes]) -> dict[str, Any]:
    return yaml.safe_load(files["plan.yaml"])


def _replace_manifest(files: dict[str, bytes], manifest: dict[str, Any]) -> dict[str, bytes]:
    result = dict(files)
    result["plan.yaml"] = yaml.safe_dump(manifest, sort_keys=False).encode()
    return result


def _zip(files: dict[str, bytes]) -> bytes:
    import io

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return output.getvalue()


def test_minimal_complete_and_original_plans_are_valid_without_migration() -> None:
    minimal = validate_directory(MINIMAL_PLAN)
    complete = validate_directory(COMPLETE_PLAN)
    original = validate_directory(ORIGINAL_PLAN)
    assert minimal.topological_order == ["EX.01"]
    assert complete.topological_order == ["DEMO.01", "DEMO.02"]
    assert original.topological_order == [f"AS.{number:02d}" for number in range(1, 10)]
    assert calculate_plan_hash(original.files) == original.plan_hash


def test_plan_import_supports_zip_and_uploaded_folder_entries() -> None:
    files = _files(COMPLETE_PLAN)
    assert validate_zip(_zip(files)).plan_hash == validate_files(files).plan_hash
    entries = [(path, content) for path, content in files.items()]
    assert validate_uploaded_entries(entries).plan_hash == validate_files(files).plan_hash


def test_yaml_duplicate_keys_aliases_and_unknown_fields_are_rejected() -> None:
    files = _files()
    duplicate = dict(files)
    duplicate["plan.yaml"] = b"schema_version: '1.0'\nschema_version: '1.0'\n"
    with pytest.raises(PlanImportError, match="duplicate key"):
        validate_files(duplicate)

    aliased = dict(files)
    aliased["plan.yaml"] = b"defaults: &x {}\ncopy: *x\n"
    with pytest.raises(PlanImportError):
        validate_files(aliased)

    manifest = _manifest(files)
    manifest["security_override"] = {"allow_push": True}
    with pytest.raises(PlanImportError, match="schema v1"):
        validate_files(_replace_manifest(files, manifest))

    missing_plan_md = dict(files)
    del missing_plan_md["PLAN.md"]
    with pytest.raises(PlanImportError, match="PLAN.md"):
        validate_files(missing_plan_md)


def test_plan_rejects_duplicate_ids_cycles_missing_references_and_effort_errors() -> None:
    base = _files(COMPLETE_PLAN)
    duplicate = _manifest(base)
    duplicate["milestones"][1]["id"] = duplicate["milestones"][0]["id"]
    with pytest.raises(PlanImportError, match="unique"):
        validate_files(_replace_manifest(base, duplicate))

    cyclic = _manifest(base)
    cyclic["milestones"][0]["depends_on"] = ["DEMO.02"]
    with pytest.raises(PlanImportError, match="cycle"):
        validate_files(_replace_manifest(base, cyclic))

    missing = _manifest(base)
    missing["milestones"][0]["references"] = [
        {"path": "references/missing.svg", "purpose": "Missing reference"}
    ]
    with pytest.raises(PlanImportError, match="missing"):
        validate_files(_replace_manifest(base, missing))

    bad_effort = _manifest(base)
    bad_effort["defaults"]["reasoning"]["implementer"] = {"initial": "high", "max": "low"}
    with pytest.raises(PlanImportError, match="Initial effort"):
        validate_files(_replace_manifest(base, bad_effort))


def test_topological_order_is_stable_in_manifest_order() -> None:
    files = _files(COMPLETE_PLAN)
    manifest = _manifest(files)
    manifest["milestones"].append(
        {
            "id": "DEMO.03",
            "title": "Independent milestone",
            "specification": "milestones/DEMO.03.md",
            "depends_on": [],
        }
    )
    files["milestones/DEMO.03.md"] = b"# Independent\n"
    result = validate_files(_replace_manifest(files, manifest))
    assert result.topological_order == ["DEMO.01", "DEMO.03", "DEMO.02"]


def test_plan_paths_reject_traversal_absolute_collisions_and_invalid_utf8() -> None:
    files = _files()
    for path in ("../escape", "/absolute", "C:/drive", "a\\b"):
        bad = dict(files)
        bad[path] = b"invalid"
        with pytest.raises(PlanImportError):
            validate_files(bad)

    colliding = dict(files)
    colliding["PLAN"] = b"file"
    colliding["plan/child.md"] = b"child"
    with pytest.raises(PlanImportError, match="collide"):
        validate_files(colliding)

    invalid_utf8 = dict(files)
    invalid_utf8["notes.md"] = b"\xff"
    with pytest.raises(PlanImportError, match="UTF-8"):
        validate_files(invalid_utf8)


def test_directory_import_rejects_symlink_root_and_symlink_content(tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    for name, content in _files().items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    alias = tmp_path / "alias"
    alias.symlink_to(folder, target_is_directory=True)
    with pytest.raises(PlanImportError, match="symbolic link"):
        validate_directory(alias)

    (folder / "external.md").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(PlanImportError):
        validate_directory(folder)


def test_zip_rejects_traversal_symlink_duplicate_and_corrupt_archives() -> None:
    files = _files()
    with pytest.raises(PlanImportError, match="traversal"):
        validate_zip(_zip({**files, "../escape": b"bad"}))
    with pytest.raises(PlanImportError, match="corrupt"):
        validate_zip(b"not a zip")

    import io

    symlink_archive = io.BytesIO()
    with zipfile.ZipFile(symlink_archive, "w") as archive:
        entry = zipfile.ZipInfo("outside")
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(entry, "../../outside")
    with pytest.raises(PlanImportError, match="symlink"):
        validate_zip(symlink_archive.getvalue())

    duplicate_archive = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(duplicate_archive, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)
            archive.writestr("PLAN.md", b"duplicate")
    with pytest.raises(PlanImportError, match="duplicate"):
        validate_zip(duplicate_archive.getvalue())


def test_zip_rejects_excessive_compression_and_casefold_file_directory_collision() -> None:
    files = _files()
    excessive = dict(files)
    excessive["large.txt"] = b"A" * (2 * 1024 * 1024)
    with pytest.raises(PlanImportError, match="compression ratio"):
        validate_zip(_zip(excessive))

    archive = _zip({**files, "A": b"file", "a/child.md": b"child"})
    with pytest.raises(PlanImportError, match="collid"):
        validate_zip(archive)


def test_snapshot_is_registered_under_managed_storage_and_tampering_is_detected(
    tmp_path: Path,
) -> None:
    validated = validate_directory(MINIMAL_PLAN)
    project_id = "a8f4caba-9bee-4ce8-84cf-2c18483f0b3b"
    store = PlanSnapshotStore(tmp_path / "data")
    record = store.import_plan(project_id, validated, "minimal.zip")
    assert record["plan_hash"] == validated.plan_hash
    assert store.verify(project_id, record["id"])[1].plan_hash == validated.plan_hash
    metadata_record = store.import_plan(project_id, validated, "metadata-copy")
    registry = store._store(project_id)
    registry.update(
        lambda value: {
            **value,
            "plans": [
                {
                    **item,
                    "summary": {**item["summary"], "implementation_title": "altered"},
                }
                if item["id"] == metadata_record["id"]
                else item
                for item in value["plans"]
            ],
        }
    )
    with pytest.raises(SnapshotIntegrityError, match="metadata"):
        store.verify(project_id, metadata_record["id"])
    snapshot = store.data_root / record["snapshot_path"]
    target = snapshot / "PLAN.md"
    target.chmod(0o600)
    target.write_text("tampered", encoding="utf-8")
    with pytest.raises(SnapshotIntegrityError):
        store.verify(project_id, record["id"])


def test_plan_hash_does_not_depend_on_file_insertion_order() -> None:
    files = _files(COMPLETE_PLAN)
    reversed_files = dict(reversed(list(files.items())))
    assert calculate_plan_hash(files) == calculate_plan_hash(reversed_files)


def test_file_count_and_archive_size_limits_are_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan_importer, "MAX_ARCHIVE_BYTES", 8)
    with pytest.raises(PlanImportError, match="compressed size"):
        validate_zip(b"x" * 9)
    monkeypatch.setattr(plan_importer, "MAX_ARCHIVE_BYTES", 1024 * 1024)
    monkeypatch.setattr(plan_importer, "MAX_PLAN_FILES", 2)
    with pytest.raises(PlanImportError, match="number of entries"):
        validate_zip(_zip({"one": b"1", "two": b"2", "three": b"3"}))


def test_folder_import_counts_empty_directories_against_entry_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "plan"
    for path, content in _files().items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    (folder / "empty-a").mkdir()
    (folder / "empty-b").mkdir()
    monkeypatch.setattr(plan_importer, "MAX_PLAN_FILES", 4)
    with pytest.raises(PlanImportError, match="entries"):
        validate_directory(folder)
