from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from agent_studio.local_security import LocalApiToken
from agent_studio.projects.registry import ProjectRegistry, SettingsService
from agent_studio.projects.state import OperationStore
from agent_studio.storage import AtomicJsonStore, CorruptStateError


def _validate_counter(value: Any) -> dict[str, int]:
    if not isinstance(value, dict) or set(value) != {"schema_version", "counter"}:
        raise ValueError("bad counter state")
    if value["schema_version"] != 1 or not isinstance(value["counter"], int):
        raise ValueError("bad counter value")
    return {"schema_version": 1, "counter": value["counter"]}


def _store(path: Path) -> AtomicJsonStore[dict[str, int]]:
    return AtomicJsonStore(
        path,
        default_factory=lambda: {"schema_version": 1, "counter": 0},
        validator=_validate_counter,
    )


def test_atomic_store_is_private_and_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "state" / "settings.json"
    store = _store(path)
    assert store.read() == {"schema_version": 1, "counter": 0}
    store.update(lambda current: {**current, "counter": current["counter"] + 5})

    reopened = _store(path)
    assert reopened.read()["counter"] == 5
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.with_name(".settings.json.lock").stat().st_mode & 0o777 == 0o600
    assert not list(path.parent.glob("*.tmp"))


def test_atomic_store_serializes_concurrent_instances(tmp_path: Path) -> None:
    path = tmp_path / "state.json"

    def increment(_: int) -> None:
        store = _store(path)
        store.update(lambda current: {**current, "counter": current["counter"] + 1})

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(increment, range(64)))

    assert _store(path).read()["counter"] == 64


def test_atomic_store_rejects_corrupt_and_duplicate_json_keys(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text('{"schema_version":1,"counter":1,"counter":2}', encoding="utf-8")
    with pytest.raises(CorruptStateError):
        _store(path).read()


def test_atomic_store_rejects_symlinked_state(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text('{"schema_version":1,"counter":2}', encoding="utf-8")
    link = tmp_path / "state.json"
    link.symlink_to(target)
    with pytest.raises(CorruptStateError):
        _store(link).read()


def test_xdg_config_and_operational_data_remain_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "xdg-config"
    data = tmp_path / "xdg-data"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    assert SettingsService().store.path == config / "agent-studio" / "settings.json"
    assert LocalApiToken().path == config / "agent-studio" / "local-api-token"
    assert ProjectRegistry().store.path == data / "agent-studio" / "projects.json"
    assert OperationStore().store.path == data / "agent-studio" / "operations.json"
