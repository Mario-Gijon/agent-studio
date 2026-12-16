from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from agent_studio.results import (
    ResultsError,
    build_reports,
    create_zip,
    preview_bundle,
)


def _execution(state: str = "COMPLETED") -> dict:
    return {
        "execution_id": "run.sample01",
        "state": state,
        "mode": "simulation",
        "project_id": "project.sample01",
        "plan": {
            "implementation_id": "impl-sample",
            "plan_hash": "a" * 64,
            "schema_version": "1.0",
            "title": "Sample implementation",
        },
        "branch": "feat/sample",
        "base_sha": "1" * 40,
        "last_validated_sha": "2" * 40,
        "worktree_path": "/tmp/worktree",
        "remote": "origin",
        "current_milestone": None,
        "milestone_order": ["AS.07.01"],
        "completed_milestones": ["AS.07.01"] if state == "COMPLETED" else [],
        "milestones": {
            "AS.07.01": {
                "title": "Sample milestone",
                "state": state,
                "tree_sha": "tree-a",
                "evidence_requirements": {"screenshots": {"enabled": True}},
            }
        },
        "role_turns": [
            {
                "role": "implementer",
                "task_id": "task-one",
                "requested_model": "gpt-6-luna",
                "requested_effort": "high",
                "status": "completed",
                "source": "codex_protocol_simulation",
            }
        ],
        "tasks": [],
        "checks": [
            {
                "command_id": "pytest",
                "milestone_id": "AS.07.01",
                "exit_code": 0,
                "duration_ms": 4,
                "tree_sha": "tree-a",
                "stdout": "secret payload",
            }
        ],
        "findings": [],
        "checkpoints": [
            {
                "milestone_id": "AS.07.01",
                "commit_sha": "2" * 40,
                "parent_sha": "1" * 40,
                "tree_sha": "tree-a",
            }
        ],
        "publication": {"state": "NOT_REQUIRED"},
        "continuity": [],
        "stop_reason": "quota threshold reached",
    }


def test_reports_are_deterministic_for_same_revision_and_partial_states() -> None:
    events = [
        {
            "sequence": 1,
            "timestamp": "2026-01-01T00:00:00Z",
            "event": "execution.stopped",
            "details": {"reason": "quota"},
        }
    ]
    first = build_reports(
        _execution("BLOCKED"), events, generated_at="2026-01-02T00:00:00Z", revision=1
    )
    second = build_reports(
        _execution("BLOCKED"), events, generated_at="2026-01-02T00:00:00Z", revision=1
    )
    assert first == second
    assert b"BLOCKED" in first["FINAL_REPORT.md"]
    assert b"Pendientes: AS.07.01" in first["FINAL_REPORT.md"]
    assert b"secret payload" not in first["milestones/AS.07.01/tests.json"]
    assert b"codex_protocol_simulation" in first["FINAL_REPORT.md"]
    assert b"Evidencia solicitada por el plan" in first["milestones/AS.07.01/VALIDATION.md"]


@pytest.mark.parametrize("state", ["PAUSED", "BLOCKED", "FAILED", "CANCELLED"])
def test_partial_reports_keep_pending_work_visible(state: str) -> None:
    files = build_reports(
        _execution(state), [], generated_at="2026-01-02T00:00:00Z", revision=2
    )
    assert f"**{state}**".encode() in files["FINAL_REPORT.md"]
    assert b"Pendientes: AS.07.01" in files["FINAL_REPORT.md"]
    assert b"0/1" in files["SUMMARY.md"]


def test_git_report_removes_remote_credentials_queries_and_local_paths() -> None:
    execution = _execution()
    execution["remote"] = "https://ghp_secret@github.com/org/repo.git?token=another-secret"
    files = build_reports(execution, [], generated_at="2026-01-02T00:00:00Z")
    git_report = files["git.json"].decode()
    assert "https://github.com/org/repo.git" in git_report
    assert "ghp_secret" not in git_report
    assert "another-secret" not in git_report

    execution["remote"] = "/tmp/private/project.git"
    git_report = build_reports(execution, [], generated_at="2026-01-02T00:00:00Z")[
        "git.json"
    ].decode()
    assert "/tmp/private/project.git" not in git_report


def test_reports_consolidate_structured_role_results_and_omit_local_paths() -> None:
    execution = _execution()
    execution["role_turns"][0].update(
        {"milestone_id": "AS.07.01", "attempt": 1, "result_ref": "artifact:impl-result"}
    )
    result = build_reports(
        execution,
        [],
        generated_at="2026-01-02T00:00:00Z",
        structured_results={
            "artifact:impl-result": {
                "work_summary": "Added a safe report generator.",
                "changed_files": ["backend/src/agent_studio/results.py"],
                "limitations": ["Real runtime validation remains pending."],
                "pending_problems": [],
                "continuity": "Do not include this unrestricted field.",
            }
        },
    )
    final_report = result["FINAL_REPORT.md"].decode()
    implementation_report = result["milestones/AS.07.01/IMPLEMENTATION.md"].decode()
    assert "Added a safe report generator." in final_report
    assert "backend/src/agent_studio/results.py" in implementation_report
    assert "/tmp/worktree" not in final_report


def test_bundle_zip_contains_portable_reports_and_revision_preview() -> None:
    files = build_reports(_execution(), [], generated_at="2026-01-02T00:00:00Z", revision=7)
    preview = preview_bundle(files, 7, "2026-01-02T00:00:00Z")
    archive_bytes = create_zip(files)
    with zipfile.ZipFile(__import__("io").BytesIO(archive_bytes)) as archive:
        names = archive.namelist()
        assert "FINAL_REPORT.md" in names
        assert "SUMMARY.md" in names
        assert "git.json" in names
        assert "usage.csv" in names
        assert "milestones/AS.07.01/tests.json" in names
        assert all(".." not in Path(name).parts for name in names)
    assert preview["revision"] == 7
    assert preview["manifest_sha256"]


def test_blocked_execution_zip_keeps_pending_work_and_valid_reports() -> None:
    files = build_reports(
        _execution("BLOCKED"), [], generated_at="2026-01-02T00:00:00Z", revision=8
    )
    archive_bytes = create_zip(files)
    with zipfile.ZipFile(__import__("io").BytesIO(archive_bytes)) as archive:
        assert "FINAL_REPORT.md" in archive.namelist()
        assert "milestones/AS.07.01/tests.json" in archive.namelist()
        assert b"BLOCKED" in archive.read("FINAL_REPORT.md")
        assert b"Pendientes: AS.07.01" in archive.read("FINAL_REPORT.md")


def test_evidence_integrity_and_symlinks_are_validated(tmp_path: Path) -> None:
    root = tmp_path / "executions"
    folder = root / "run.sample01" / "results" / "evidence"
    folder.mkdir(parents=True)
    screenshot = folder / "capture.png"
    screenshot.write_bytes(b"\x89PNG\r\n\x1a\nfixture-only")
    index = {
        "items": [
            {
                "execution_id": "run.sample01",
                "milestone_id": "AS.07.01",
                "task_id": None,
                "attempt": None,
                "role": "user",
                "type": "screenshot",
                "path": "capture.png",
                "created_at": "2026-01-02T00:00:00Z",
                "size": screenshot.stat().st_size,
                "sha256": hashlib.sha256(screenshot.read_bytes()).hexdigest(),
                "tree_sha": "b" * 40,
                "result": None,
                "source": "synthetic",
            }
        ]
    }
    (folder / "index.json").write_text(json.dumps(index), encoding="utf-8")
    files = build_reports(_execution(), [], evidence_root=root, generated_at="2026-01-02T00:00:00Z")
    evidence = json.loads(files["evidence-index.json"])
    assert evidence["items"][0]["freshness"] == "stale"
    assert "evidence/capture.png" not in files

    screenshot.write_bytes(b"x" * index["items"][0]["size"])
    with pytest.raises(ResultsError, match="integrity"):
        build_reports(_execution(), [], evidence_root=root)
