from __future__ import annotations

import io
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from agent_studio.api import create_app

ROOT = Path(__file__).resolve().parents[2]
MINIMAL_PLAN = ROOT / "examples" / "plan-v1-minimal"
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


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise AssertionError(result.stderr.decode(errors="replace"))
    return result.stdout.decode().strip()


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    _git(path, "config", "user.name", "API Test")
    _git(path, "config", "user.email", "api@example.invalid")
    (path / "README.md").write_text("private test repo\n", encoding="utf-8")
    _git(path, "add", "--", "README.md")
    _git(path, "commit", "--no-verify", "-m", "initial")
    return path


def _zip_plan(sentinel: Path) -> bytes:
    files = {
        item.relative_to(MINIMAL_PLAN).as_posix(): item.read_bytes()
        for item in MINIMAL_PLAN.rglob("*")
        if item.is_file()
    }
    manifest: dict[str, Any] = yaml.safe_load(files["plan.yaml"])
    manifest["git"]["auto_push"] = True
    manifest["milestones"][0]["validation"] = {
        "commands": [
            {
                "id": "never-run",
                "cwd": ".",
                "command": f"touch {sentinel}",
                "required": True,
                "timeout_seconds": 30,
            }
        ]
    }
    files["plan.yaml"] = yaml.safe_dump(manifest, sort_keys=False).encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return output.getvalue()


@pytest.mark.asyncio
async def test_mutating_api_requires_allowed_origin_and_private_local_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    repo = _repo(tmp_path / "repo")
    app = create_app(lambda: QuietServer())  # type: ignore[arg-type]
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            denied = await client.post("/api/v1/projects", json={"path": str(repo)})
            assert denied.status_code == 403
            wrong_origin = await client.post(
                "/api/v1/projects",
                headers={"Origin": "https://attacker.example", "X-Agent-Studio-Token": "x"},
                json={"path": str(repo)},
            )
            assert wrong_origin.status_code == 403
            token_response = await client.get(
                "/api/v1/local-token",
                headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-site"},
            )
            assert token_response.status_code == 200
            token = token_response.json()["token"]
            assert len(token) >= 40
            headers = {
                "Origin": ORIGIN,
                "Sec-Fetch-Site": "same-site",
                "X-Agent-Studio-Token": token,
            }
            registered = await client.post(
                "/api/v1/projects",
                headers=headers,
                json={"path": str(repo), "name": "Private test"},
            )
            assert registered.status_code == 201
            project_id = registered.json()["id"]
            (repo / "README.md").write_text("changed locally\n", encoding="utf-8")
            review = await client.get(f"/api/v1/projects/{project_id}")
            assert review.status_code == 200
            assert "changed locally" in review.json()["diff"]["unstaged"]["text"]
            assert review.json()["git"]["working_tree"]["clean"] is False
            assert (await client.get("/api/v1/projects")).json()["projects"][0]["id"] == project_id
            retired = await client.delete(f"/api/v1/projects/{project_id}", headers=headers)
            assert retired.status_code == 204
            assert repo.is_dir()
            token_path = tmp_path / "config-home" / "agent-studio" / "local-api-token"
            assert token_path.stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
async def test_plan_upload_is_inert_and_cannot_authorize_push_or_create_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    repo = _repo(tmp_path / "repo")
    sentinel = tmp_path / "plan-command-was-executed"
    app = create_app(lambda: QuietServer())  # type: ignore[arg-type]
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            token_response = await client.get(
                "/api/v1/local-token",
                headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-site"},
            )
            token = token_response.json()["token"]
            headers = {
                "Origin": ORIGIN,
                "Sec-Fetch-Site": "same-site",
                "X-Agent-Studio-Token": token,
            }
            project = await client.post(
                "/api/v1/projects", headers=headers, json={"path": str(repo)}
            )
            project_id = project.json()["id"]
            imported = await client.post(
                f"/api/v1/projects/{project_id}/plans/archive",
                headers={**headers, "Content-Type": "application/zip"},
                content=_zip_plan(sentinel),
            )
            assert imported.status_code == 201, imported.text
            snapshot = imported.json()
            assert snapshot["summary"]["implementation_id"] == "example-mvp"
            assert not sentinel.exists()
            proposal = await client.post(
                f"/api/v1/projects/{project_id}/preparations",
                headers=headers,
                json={
                    "snapshot_id": snapshot["id"],
                    "base_ref": "main",
                    "target_branch": "feat/api-test",
                    "branch_mode": "new",
                    "remote": None,
                },
            )
            assert proposal.status_code == 201, proposal.text
            data = proposal.json()
            assert data["state"] == "awaiting_authorization"
            assert data["auto_push_proposed"] is True
            assert data["effective_auto_push"] is False
            assert data["effective_auto_merge"] is False
            assert data["validation_commands"][0]["command"].startswith("touch ")
            assert not Path(data["worktree_path"]).exists()
            assert not sentinel.exists()
            unauthorized = await client.post(
                f"/api/v1/preparations/{data['preparation_id']}/worktree",
                headers=headers,
            )
            assert unauthorized.status_code == 409
            assert not Path(data["worktree_path"]).exists()

            authorized = await client.post(
                f"/api/v1/preparations/{data['preparation_id']}/authorize",
                headers=headers,
                json={"authorization_digest": data["authorization_digest"]},
            )
            assert authorized.status_code == 200
            created = await client.post(
                f"/api/v1/preparations/{data['preparation_id']}/worktree",
                headers=headers,
            )
            assert created.status_code == 200, created.text
            assert created.json()["state"] == "worktree_ready"
            assert Path(created.json()["worktree_path"]).is_dir()
            assert not sentinel.exists()


@pytest.mark.asyncio
async def test_local_token_route_rejects_missing_or_cross_site_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    app = create_app(lambda: QuietServer())  # type: ignore[arg-type]
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            assert (await client.get("/api/v1/local-token")).status_code == 403
            assert (
                await client.get(
                    "/api/v1/local-token",
                    headers={"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"},
                )
            ).status_code == 403
