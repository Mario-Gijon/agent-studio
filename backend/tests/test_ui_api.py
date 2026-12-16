from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent_studio.api import create_app
from agent_studio.local_security import LocalApiToken

ORIGIN = "http://127.0.0.1:5173"


class QuietServer:
    connected = False
    last_error = None
    cli_version = "not-started"
    server_version = None

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None


def test_ui_read_contracts_and_websocket_origin_token_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    app = create_app(
        lambda: QuietServer(),  # type: ignore[arg-type]
        quota_data_dir=tmp_path / "quota",
        execution_data_dir=tmp_path / "executions",
    )
    with TestClient(app) as client:
        preflight = client.options(
            "/api/v1/projects/project/plans/archive",
            headers={
                "Origin": "http://127.0.0.1:5174",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": (
                    "content-type,x-plan-source-name,x-agent-studio-token"
                ),
            },
        )
        assert preflight.status_code == 200
        assert "x-plan-source-name" in preflight.headers["access-control-allow-headers"].lower()

        execution_list = client.get("/api/v1/executions")
        assert execution_list.status_code == 200
        assert execution_list.json() == {"executions": []}

        catalog = client.get("/api/v1/agents/catalog")
        assert catalog.status_code == 200
        assert len(catalog.json()["skills"]) == 13
        assert set(catalog.json()["roles"]) == {"orchestrator", "implementer", "validator"}
        instructions = client.get(
            "/api/v1/agents/catalog/roles/implementer/instructions"
        )
        assert instructions.status_code == 200
        assert "Implementer" in instructions.json()["content"]
        skill = client.get("/api/v1/agents/catalog/skills/browser-testing")
        assert skill.status_code == 200
        assert skill.json()["sha256"]
        assert "Playwright" in skill.json()["content"]
        assert client.get("/api/v1/agents/catalog/skills/../../README.md").status_code == 404

        settings = client.get("/api/v1/settings").json()
        assert settings["config_directory"].endswith("agent-studio")
        assert settings["data_directory"].endswith("agent-studio")
        assert "main" in settings["protected_branches"]

        with pytest.raises(WebSocketDisconnect) as denied:
            with client.websocket_connect(
                "/api/v1/executions/EX.01/stream",
                subprotocols=["agent-studio.v1"],
                headers={"Origin": ORIGIN},
            ):
                pass
        assert denied.value.code == 1008

        token = client.get(
            "/api/v1/local-token", headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-site"}
        ).json()["token"]
        with client.websocket_connect(
            "/api/v1/executions/EX.01/stream",
            subprotocols=["agent-studio.v1", f"agent-studio-token.{token}"],
            headers={"Origin": ORIGIN},
        ) as websocket:
            assert websocket.accepted_subprotocol == "agent-studio.v1"
            message = websocket.receive_json()
            assert message == {
                "type": "reconcile_required",
                "reason": "execution_snapshot_unavailable",
            }

    token_file = tmp_path / "config-home" / "agent-studio" / "local-api-token"
    assert LocalApiToken(token_file).verify(token)
