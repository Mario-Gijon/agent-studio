from __future__ import annotations

import csv
import hashlib
import io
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
                "criteria": [{"id": "AS07.1-AC01", "text": "Resultados coherentes"}],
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
        "git_intents": [
            {
                "kind": "checkpoint",
                "operation_id": "operation.checkpoint.01",
                "milestone_id": "AS.07.01",
                "commit_sha": "2" * 40,
                "tree_sha": "tree-a",
                "status": "verified",
                "identity": {
                    "operation_id": "operation.checkpoint.01",
                    "execution_id": "run.sample01",
                    "project_id": "project.sample01",
                    "plan_hash": "a" * 64,
                    "branch": "feat/sample",
                    "parent_sha": "1" * 40,
                },
            },
            {
                "kind": "push",
                "status": "verified",
                "identity": {
                    "operation_id": "operation.push.01",
                    "execution_id": "run.sample01",
                    "milestone_id": "AS.07.01",
                    "project_id": "project.sample01",
                    "plan_hash": "a" * 64,
                    "branch": "feat/sample",
                    "local_sha": "2" * 40,
                    "parent_sha": "1" * 40,
                    "tree_sha": "tree-a",
                },
            },
        ],
        "publication": {
            "state": "VERIFIED",
            "remote_sha": "2" * 40,
            "history": [
                {
                    "milestone_id": "AS.07.01",
                    "operation_id": "operation.push.01",
                    "state": "VERIFIED",
                    "remote_sha": "2" * 40,
                    "intent": {
                        "kind": "push",
                        "status": "pending",
                        "identity": {
                            "parent_sha": "1" * 40,
                            "local_sha": "2" * 40,
                            "tree_sha": "tree-a",
                            "remote_urls": {
                                "fetch": "/tmp/private/mario/project.git",
                                "push": "https://token:ghp_secret_token_value@host.invalid/org/project.git?password=secret-value",
                            },
                        },
                    },
                }
            ],
        },
        "continuity": [],
        "stop_reason": None if state == "COMPLETED" else "quota threshold reached",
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
    files = build_reports(_execution(state), [], generated_at="2026-01-02T00:00:00Z", revision=2)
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
    decoded = json.loads(git_report)
    checkpoint = decoded["checkpoints"][0]
    assert checkpoint["parent_sha"] == "1" * 40
    assert checkpoint["parent_sha_status"] == "checkpoint_record"
    assert decoded["publication"]["history"][0]["reconciled_result"] == "verified"
    assert decoded["publication"]["history"][0]["intent_status_at_record"] == "pending"
    assert decoded["publication"]["history"][0]["reconciled_intent_status"] == "verified"


def test_legacy_checkpoint_parent_uses_only_exact_verified_intent() -> None:
    execution = _execution()
    execution["checkpoints"][0].pop("parent_sha")
    files = build_reports(execution, [], generated_at="2026-01-02T00:00:00Z")
    checkpoint = json.loads(files["git.json"])["checkpoints"][0]
    assert checkpoint["parent_sha"] == "1" * 40
    assert checkpoint["parent_sha_status"] == "verified_intent"

    execution["git_intents"][0]["identity"]["execution_id"] = "other-execution"
    checkpoint = json.loads(build_reports(execution, [])["git.json"])["checkpoints"][0]
    assert checkpoint["parent_sha"] is None
    assert checkpoint["parent_sha_status"] == "unknown_or_ambiguous"

    execution = _execution()
    execution["checkpoints"][0].pop("parent_sha")
    execution["git_intents"] = [
        {
            **execution["git_intents"][0],
            "commit_sha": "3" * 40,
            "identity": {
                **execution["git_intents"][0]["identity"],
                "parent_sha": "4" * 40,
            },
        }
    ]
    checkpoint = json.loads(build_reports(execution, [])["git.json"])["checkpoints"][0]
    assert checkpoint["parent_sha"] is None
    assert checkpoint["parent_sha_status"] == "unknown_or_ambiguous"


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
                "source": "simulated",
                "execution_state": "PAUSED",
            }
        ]
    }
    (folder / "index.json").write_text(json.dumps(index), encoding="utf-8")
    files = build_reports(_execution(), [], evidence_root=root, generated_at="2026-01-02T00:00:00Z")
    evidence = json.loads(files["evidence-index.json"])
    assert evidence["items"][0]["freshness"] == "stale"
    assert evidence["items"][0]["tree_relationship"] == "stale_tree"
    assert evidence["items"][0]["tree_matches_current"] is False
    evidence_path = evidence["items"][0]["path"]
    assert evidence_path in files
    assert files[evidence_path] == screenshot.read_bytes()
    assert evidence["items"][0]["sha256"] == hashlib.sha256(files[evidence_path]).hexdigest()
    with zipfile.ZipFile(__import__("io").BytesIO(create_zip(files))) as archive:
        assert archive.testzip() is None
        assert archive.read(evidence_path) == screenshot.read_bytes()

    screenshot.write_bytes(b"x" * index["items"][0]["size"])
    with pytest.raises(ResultsError, match="integrity"):
        build_reports(_execution(), [], evidence_root=root)


def test_validation_events_associate_legacy_check_rows_once_and_reports_match() -> None:
    execution = _execution()
    execution["milestone_order"] = ["SIM.01", "SIM.02", "SIM.03"]
    execution["completed_milestones"] = execution["milestone_order"]
    execution["milestones"] = {
        milestone_id: {
            "title": milestone_id,
            "state": "COMPLETED",
            "tree_sha": f"tree-{index}",
            "criteria": [{"id": f"{milestone_id}-AC01", "text": "Criterio verificable"}],
        }
        for index, milestone_id in enumerate(execution["milestone_order"], 1)
    }
    execution["checks"] = [
        {
            "command_id": "same-check",
            "exit_code": 0,
            "duration_ms": 10 + index,
            "tree_sha": f"tree-{index}",
        }
        for index in range(1, 4)
    ]
    events = [
        {
            "event": "validation.completed",
            "details": {
                "milestone_id": f"SIM.0{index}",
                "command_id": "same-check",
                "exit_code": 0,
                "tree_sha": f"tree-{index}",
            },
        }
        for index in range(1, 4)
    ]
    files = build_reports(execution, events, generated_at="2026-01-02T00:00:00Z")
    final_report = files["FINAL_REPORT.md"].decode()
    assert final_report.count("`same-check`") == 3
    for index in range(1, 4):
        mid = f"SIM.0{index}"
        tests = json.loads(files[f"milestones/{mid}/tests.json"])
        assert len(tests) == 1
        assert tests[0]["milestone_id"] == mid
        assert tests[0]["duration_ms"] == 10 + index
        assert tests[0]["tree_sha"] == f"tree-{index}"
        assert tests[0]["tree_relation"] == "current"
        validation = files[f"milestones/{mid}/VALIDATION.md"].decode()
        assert "Resultado registrado: sin resultado individual persistido" in validation
        assert f"**{mid}-AC01:** Criterio verificable" in validation
        assert "{'id':" not in validation


def test_historical_test_tree_is_never_reported_as_current_validation() -> None:
    execution = _execution()
    execution["checks"][0]["tree_sha"] = "3" * 40
    files = build_reports(execution, [])
    test = json.loads(files["milestones/AS.07.01/tests.json"])[0]
    assert test["result_status"] == "passed"
    assert test["tree_relation"] == "historical"
    assert "relación historical" in files["FINAL_REPORT.md"].decode()


def test_test_tree_matching_validated_checkpoint_is_not_unbound_or_current() -> None:
    execution = _execution()
    milestone = execution["milestones"]["AS.07.01"]
    milestone.pop("tree_sha")
    milestone["validated_sha"] = "2" * 40
    milestone["validated_tree_sha"] = "tree-a"
    execution["checks"][0]["tree_sha"] = "tree-a"

    result = json.loads(build_reports(execution, [])[
        "milestones/AS.07.01/tests.json"
    ])[0]

    assert result["tree_relation"] == "validated_checkpoint"


def test_historical_checkpoint_test_does_not_claim_current_tree() -> None:
    execution = _execution()
    milestone = execution["milestones"]["AS.07.01"]
    milestone["tree_sha"] = "tree-current"
    milestone["validated_sha"] = "2" * 40
    milestone["validated_tree_sha"] = "tree-a"
    execution["checks"][0]["tree_sha"] = "tree-a"

    result = json.loads(build_reports(execution, [])[
        "milestones/AS.07.01/tests.json"
    ])[0]

    assert result["tree_relation"] == "validated_checkpoint"


def test_failed_validation_event_is_reported_as_failed_for_its_milestone() -> None:
    execution = _execution("BLOCKED")
    execution["checks"] = [
        {
            "command_id": "pytest",
            "exit_code": 1,
            "duration_ms": 19,
            "tree_sha": "tree-a",
        }
    ]
    event = {
        "event": "validation.failed",
        "details": {
            "milestone_id": "AS.07.01",
            "command_id": "pytest",
            "exit_code": 1,
            "duration_ms": 19,
            "tree_sha": "tree-a",
        },
    }
    files = build_reports(execution, [event])
    result = json.loads(files["milestones/AS.07.01/tests.json"])[0]
    assert result["result_status"] == "failed"
    assert result["tree_relation"] == "current"
    assert "failed" in files["FINAL_REPORT.md"].decode()
    assert "exit 1" in files["milestones/AS.07.01/VALIDATION.md"].decode()


def test_unbound_historical_evidence_is_preserved_and_not_validation_proof(tmp_path: Path) -> None:
    root = tmp_path / "executions"
    folder = root / "run.sample01" / "results" / "evidence"
    folder.mkdir(parents=True)
    payload = b"\x89PNG\r\n\x1a\nsynthetic capture"
    (folder / "capture.png").write_bytes(payload)
    metadata = {
        "execution_id": "run.sample01",
        "milestone_id": "AS.07.01",
        "task_id": None,
        "attempt": None,
        "role": "user",
        "type": "screenshot",
        "path": "capture.png",
        "created_at": "2026-01-02T00:00:00Z",
        "tree_sha": None,
        "result": None,
        "source": "simulated",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "execution_state": "PAUSED",
    }
    (folder / "index.json").write_text(json.dumps({"items": [metadata]}), encoding="utf-8")
    files = build_reports(_execution(), [], evidence_root=root)
    item = json.loads(files["evidence-index.json"])["items"][0]
    assert item["freshness"] == "historical"
    assert item["tree_relationship"] == "unbound"
    assert item["captured_execution_state"] == "PAUSED"
    assert item["current_execution_state"] == "COMPLETED"
    assert item["tree_matches_current"] is False
    assert item["provenance"] == "simulated"
    assert files[item["path"]] == payload


def test_usage_csv_preserves_windows_reauthorizations_increments_and_unknowns() -> None:
    old_id = "a" * 36
    new_id = "b" * 36
    windows = {
        window: {"baseline_used_percent": baseline, "baseline_resets_at": "2026-01-02T00:00:00Z"}
        for window, baseline in (("five_hours", 10.0), ("weekly", 20.0))
    }
    auth_old = {
        "authorization_id": old_id,
        "authorized_at": "2026-01-01T00:00:00Z",
        "windows": windows,
        "tracking": {
            "latest_progress": {
                "five_hours": {
                    "cumulative_account_increment_points": 2.0,
                    "last_account_used_percent": 12.0,
                    "resets_at": "2026-01-02T00:00:00Z",
                },
                "weekly": {
                    "cumulative_account_increment_points": 0.0,
                    "last_account_used_percent": 20.0,
                    "resets_at": "2026-01-02T00:00:00Z",
                },
            },
            "stop_progress": None,
            "final_balance_freshness": "fresh",
        },
    }
    auth_new = {
        "authorization_id": new_id,
        "authorized_at": "2026-01-01T01:00:00Z",
        "windows": windows,
        "tracking": {
            "latest_progress": None,
            "stop_progress": None,
            "final_balance_freshness": "unknown",
        },
    }
    budget = {
        "status": "READY",
        "current_authorization_id": new_id,
        "authorizations": [auth_old, auth_new],
        "history": [
            {
                "timestamp": "2026-01-01T00:00:00Z",
                "event": "budget_authorized",
                "authorization_id": old_id,
            },
            {
                "timestamp": "2026-01-01T01:00:00Z",
                "event": "budget_reauthorized",
                "authorization_id": new_id,
            },
        ],
        "window_progress": {},
        "usage_rows": [
            {
                "timestamp": "2026-01-01T00:30:00Z",
                "window": "five_hours",
                "event": "account_consumption",
                "state": "RUNNING",
                "account_increment_observed": "2.0",
                "used_percent": "12.0",
                "reset_at": "2026-01-02T00:00:00Z",
            }
        ],
    }
    files = build_reports(_execution(), [], budget=budget)
    rows = list(csv.DictReader(io.StringIO(files["usage.csv"].decode())))
    assert {row["window"] for row in rows} == {"five_hours", "weekly"}
    observed = next(row for row in rows if row["observation"] == "account_consumption")
    assert observed["authorization_id"] == old_id
    assert observed["observed_increment_points"] == "2.0"
    assert observed["source"] == "synthetic"
    assert {row["authorization_id"] for row in rows} >= {old_id, new_id}

    missing = list(
        csv.DictReader(io.StringIO(build_reports(_execution(), [])["usage.csv"].decode()))
    )
    assert {row["window"] for row in missing} == {"five_hours", "weekly"}
    assert all(row["observation"] == "not_observed" for row in missing)
    assert all(row["observed_increment_points"] == "unknown" for row in missing)

    authorized_without_samples = build_reports(
        _execution(),
        [],
        budget={
            "status": "INCOMPLETE",
            "current_authorization_id": new_id,
            "authorizations": [
                {
                    "authorization_id": new_id,
                    "authorized_at": "2026-01-01T01:00:00Z",
                    "windows": {},
                    "tracking": {},
                }
            ],
            "usage_rows": [],
        },
    )
    authorized_rows = list(
        csv.DictReader(io.StringIO(authorized_without_samples["usage.csv"].decode()))
    )
    assert {
        row["window"] for row in authorized_rows if row["observation"] == "not_observed"
    } == {"five_hours", "weekly"}
    assert all(
        row["observed_increment_points"] == "unknown"
        for row in authorized_rows
        if row["observation"] == "not_observed"
    )


@pytest.mark.parametrize("state", ["COMPLETED", "PAUSED", "BLOCKED", "CANCELLED"])
def test_cross_file_reports_are_consistent_for_terminal_and_partial_states(state: str) -> None:
    execution = _execution(state)
    execution["checks"] = [
        {
            "command_id": "pytest",
            "milestone_id": "AS.07.01",
            "exit_code": 0,
            "duration_ms": 12,
            "tree_sha": "tree-a",
        }
    ]
    files = build_reports(execution, [], generated_at="2026-01-02T00:00:00Z")
    final_report = files["FINAL_REPORT.md"].decode()
    summary = files["SUMMARY.md"].decode()
    validation = files["milestones/AS.07.01/VALIDATION.md"].decode()
    tests = json.loads(files["milestones/AS.07.01/tests.json"])
    git = json.loads(files["git.json"])
    usage = list(csv.DictReader(io.StringIO(files["usage.csv"].decode())))
    evidence = json.loads(files["evidence-index.json"])
    assert len(tests) == 1
    assert tests[0]["command_id"] in final_report and tests[0]["command_id"] in validation
    assert str(tests[0]["exit_code"]) in validation
    assert tests[0]["tree_sha"] in validation
    assert git["sha_initial"] == execution["base_sha"]
    assert git["sha_validated"] == execution["last_validated_sha"]
    assert len(usage) == 2
    assert {row["window"] for row in usage} == {"five_hours", "weekly"}
    assert evidence["execution_id"] == execution["execution_id"]
    assert f"**{state}**" in final_report
    if state == "COMPLETED":
        assert "no queda trabajo pendiente" in summary.lower()
    else:
        assert "Pendientes" in summary
    archive_bytes = create_zip(files)
    with zipfile.ZipFile(__import__("io").BytesIO(archive_bytes)) as archive:
        assert archive.testzip() is None
        archive_names = set(archive.namelist())
        assert "FINAL_REPORT.md" in archive_names
        assert "SUMMARY.md" in archive_names
        assert "git.json" in archive_names
        assert "usage.csv" in archive_names
        assert "evidence-index.json" in archive_names
        assert "milestones/AS.07.01/IMPLEMENTATION.md" in archive_names
        assert "milestones/AS.07.01/VALIDATION.md" in archive_names
        assert "milestones/AS.07.01/tests.json" in archive_names
        assert "milestones/AS.07.01/continuity.json" in archive_names


def test_all_exported_text_is_sanitized_without_mutating_internal_records() -> None:
    execution = _execution()
    secret_remote = execution["publication"]["history"][0]["intent"]["identity"]["remote_urls"]
    secret_remote["fetch"] = "/home/mario/private/remote.git"
    files = build_reports(execution, [])
    assert secret_remote["fetch"] == "/home/mario/private/remote.git"
    for name, content in files.items():
        if name.endswith((".md", ".json", ".csv", ".txt")):
            text = content.decode("utf-8")
            assert "/home/mario" not in text
            assert "/tmp/private" not in text
            assert "ghp_secret_token_value" not in text
            assert "secret-value" not in text
            assert "token:ghp_" not in text
    archive = create_zip(files)
    with zipfile.ZipFile(__import__("io").BytesIO(archive)) as zip_file:
        for name in zip_file.namelist():
            if name.endswith((".md", ".json", ".csv", ".txt")):
                assert b"/home/mario" not in zip_file.read(name)
