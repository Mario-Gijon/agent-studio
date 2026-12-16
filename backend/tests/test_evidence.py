from __future__ import annotations

import base64
import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

import agent_studio.evidence as evidence_module
from agent_studio.evidence import EvidenceError, EvidenceStore


class FakeExecutionStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.state = {
            "execution_id": "run.sample01",
            "milestone_order": ["AS.07.01"],
            "milestones": {"AS.07.01": {"tree_sha": "a" * 40}},
            "tasks": [{"task_id": "task-one"}],
        }

    def read(self, execution_id: str) -> dict:
        assert execution_id == self.state["execution_id"]
        return self.state


def test_user_evidence_is_metadata_bound_integrity_checked_and_stale_after_tree_change(
    tmp_path: Path,
) -> None:
    store = EvidenceStore(FakeExecutionStore(tmp_path))
    data = b"\x89PNG\r\n\x1a\nfixture"
    item = store.add(
        "run.sample01",
        milestone_id="AS.07.01",
        task_id="task-one",
        attempt=2,
        filename="screenshot.png",
        content_base64=base64.b64encode(data).decode(),
        evidence_type="screenshot",
        tree_sha="a" * 40,
    )
    assert item["sha256"] == hashlib.sha256(data).hexdigest()
    assert item["source"] == "user_submitted"
    assert item["role"] == "user"
    assert store.list("run.sample01")[0]["freshness"] == "historical_context_unknown"
    assert store.list("run.sample01")[0]["tree_matches_current"] is True
    store.execution_store.state["milestones"]["AS.07.01"]["tree_sha"] = "b" * 40
    assert store.list("run.sample01")[0]["freshness"] == "stale"
    path = tmp_path / "run.sample01" / "results" / "evidence" / item["path"]
    path.write_bytes(b"corrupt")
    with pytest.raises(EvidenceError, match="integrity"):
        store.list("run.sample01")


def test_evidence_rejects_unsafe_paths_content_and_unknown_identities(tmp_path: Path) -> None:
    store = EvidenceStore(FakeExecutionStore(tmp_path))
    encoded = base64.b64encode(b"small report").decode()
    with pytest.raises(EvidenceError, match="filename"):
        store.add(
            "run.sample01",
            milestone_id="AS.07.01",
            filename="../escape.txt",
            content_base64=encoded,
            evidence_type="other",
        )
    with pytest.raises(EvidenceError, match="milestone"):
        store.add(
            "run.sample01",
            milestone_id="AS.07.02",
            filename="safe.txt",
            content_base64=encoded,
            evidence_type="other",
        )
    with pytest.raises(EvidenceError, match="type"):
        store.add(
            "run.sample01",
            milestone_id="AS.07.01",
            filename="active.html",
            content_base64=encoded,
            evidence_type="other",
        )


def test_evidence_limits_are_enforced_across_concurrent_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evidence_module, "MAX_EVIDENCE_ITEMS", 1)
    store = EvidenceStore(FakeExecutionStore(tmp_path))
    barrier = Barrier(2)

    def upload(name: str) -> object:
        barrier.wait()
        try:
            return store.add(
                "run.sample01",
                milestone_id="AS.07.01",
                filename=f"{name}.txt",
                content_base64=base64.b64encode(name.encode()).decode(),
                evidence_type="other",
            )
        except EvidenceError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(upload, ("first", "second")))
    assert sum(not isinstance(result, EvidenceError) for result in results) == 1
    assert sum(isinstance(result, EvidenceError) for result in results) == 1
    assert len(store.list("run.sample01")) == 1
