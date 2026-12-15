from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_studio.plans.importer import PlanSnapshotStore, validate_directory
from agent_studio.projects.git import GitOperationError, GitService
from agent_studio.projects.registry import (
    DuplicateProjectError,
    ProjectError,
    ProjectRegistry,
    SettingsService,
)
from agent_studio.projects.service import PreparationError, PreparationService
from agent_studio.projects.state import OperationStore

ROOT = Path(__file__).resolve().parents[2]
MINIMAL_PLAN = ROOT / "examples" / "plan-v1-minimal"


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    environment = os.environ.copy()
    environment["GIT_CONFIG_GLOBAL"] = os.devnull
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=environment,
        check=False,
    )
    if check and result.returncode:
        raise AssertionError(result.stderr.decode(errors="replace"))
    return result


def _repository(tmp_path: Path) -> tuple[Path, Path, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    root = tmp_path / "checkout"
    bare = tmp_path / "remote.git"
    root.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    _git(root, "config", "user.name", "Agent Studio Test")
    _git(root, "config", "user.email", "agent-studio@example.invalid")
    (root / "README.md").write_text("initial\n", encoding="utf-8")
    _git(root, "add", "--", "README.md")
    _git(root, "commit", "--no-verify", "-m", "initial")
    sha = _git(root, "rev-parse", "HEAD").stdout.decode().strip()
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    _git(root, "remote", "add", "origin", str(bare))
    _git(root, "push", "origin", "main")
    _git(root, "fetch", "origin")
    return root, bare, sha


def _services(tmp_path: Path, repo: Path) -> tuple[PreparationService, ProjectRegistry, str]:
    data = tmp_path / "data"
    project_registry = ProjectRegistry(path=data / "projects.json")
    settings = SettingsService(path=tmp_path / "config" / "settings.json")
    worktree_root = tmp_path / "managed-worktrees"
    settings.update(worktree_root=str(worktree_root))
    project = project_registry.register(repo)
    plan_store = PlanSnapshotStore(data)
    plan_record = plan_store.import_plan(
        project.project_id,
        validate_directory(MINIMAL_PLAN),
        "minimal-plan",
    )
    operations = OperationStore(data / "operations.json")
    service = PreparationService(
        project_registry,
        settings,
        plan_store,
        operations,
    )
    return service, project_registry, plan_record["id"]


def _prepare(
    service: PreparationService,
    projects: ProjectRegistry,
    plan_id: str,
    *,
    branch: str = "feat/managed-test",
    mode: str = "new",
    base: str = "main",
    remote: str | None = None,
) -> dict[str, Any]:
    project_id = projects.list()[0].project_id
    proposal = service.propose(
        project_id,
        plan_id,
        base_ref=base,
        target_branch=branch,
        branch_mode=mode,
        remote=remote,
    )
    service.authorize(proposal["preparation_id"], proposal["authorization_digest"])
    return service.create_worktree(proposal["preparation_id"])


def test_registers_multiple_repositories_and_persists_without_modifying_them(
    tmp_path: Path,
) -> None:
    repo_a, _bare_a, sha_a = _repository(tmp_path / "a")
    repo_b, _bare_b, sha_b = _repository(tmp_path / "b")
    registry = ProjectRegistry(path=tmp_path / "data" / "projects.json")
    dirty = repo_a / "user-local.txt"
    dirty.write_text("keep me\n", encoding="utf-8")
    before_a = _git(repo_a, "status", "--porcelain=v1", "-z").stdout
    before_b = _git(repo_b, "status", "--porcelain=v1", "-z").stdout

    first = registry.register(repo_a)
    second = registry.register(repo_b)
    reopened = ProjectRegistry(path=tmp_path / "data" / "projects.json")

    assert first.project_id != second.project_id
    assert len(reopened.list()) == 2
    assert _git(repo_a, "rev-parse", "HEAD").stdout.decode().strip() == sha_a
    assert _git(repo_b, "rev-parse", "HEAD").stdout.decode().strip() == sha_b
    assert _git(repo_a, "status", "--porcelain=v1", "-z").stdout == before_a
    assert _git(repo_b, "status", "--porcelain=v1", "-z").stdout == before_b


def test_register_rejects_non_repository_and_deduplicates_symlink_alias(tmp_path: Path) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    registry = ProjectRegistry(path=tmp_path / "registry.json")
    registered = registry.register(repo)
    alias = tmp_path / "repo-alias"
    alias.symlink_to(repo, target_is_directory=True)
    with pytest.raises(DuplicateProjectError):
        registry.register(alias)
    with pytest.raises((ProjectError, GitOperationError)):
        registry.register(tmp_path)
    with pytest.raises((ProjectError, GitOperationError)):
        registry.register(tmp_path / "missing")
    assert registry.get(registered.project_id).checkout_root == repo.resolve()


def test_registered_linked_worktree_is_distinguished_from_checkout(tmp_path: Path) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    linked = tmp_path / "linked-worktree"
    GitService().runner.run(repo, "worktree", "add", "-b", "feat/linked", str(linked), "main")
    registered = ProjectRegistry(path=tmp_path / "registry.json").register(linked)
    assert registered.linked_worktree is True
    assert registered.checkout_root == linked.resolve()
    assert registered.common_git_dir == GitService().inspect_repository(repo).common_git_dir


def test_project_retirement_keeps_checkout_and_can_be_reactivated(tmp_path: Path) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    registry = ProjectRegistry(path=tmp_path / "registry.json")
    registered = registry.register(repo)
    retired = registry.retire(registered.project_id)
    assert retired.retired_at is not None
    assert (repo / "README.md").read_text(encoding="utf-8") == "initial\n"
    assert registry.list() == []
    again = registry.register(repo, name="Renamed")
    assert again.project_id == registered.project_id
    assert again.name == "Renamed"
    assert again.retired_at is None


def test_git_queries_include_remote_tracking_refs_and_do_not_fetch(tmp_path: Path) -> None:
    repo, _bare, sha = _repository(tmp_path / "repo")
    service = GitService()
    identity = service.inspect_repository(repo)
    before = _git(repo, "for-each-ref", "--format=%(refname)").stdout
    state = service.inspect(identity)
    ref, resolved = service.resolve_base(repo, "refs/remotes/origin/main")
    assert ref == "refs/remotes/origin/main"
    assert resolved == sha
    assert "origin/main" in state["remote_tracking_branches"]
    assert state["current_branch"] == "main"
    assert state["head_sha"] == sha
    assert state["working_tree"]["clean"] is True
    assert state["remotes"][0]["name"] == "origin"
    assert _git(repo, "for-each-ref", "--format=%(refname)").stdout == before
    with pytest.raises(GitOperationError):
        service.resolve_base(repo, "@{-1}")
    with pytest.raises(GitOperationError):
        service.resolve_base(repo, "main;touch-pwned")


def test_remote_urls_are_sanitized_and_external_helpers_are_never_invoked(
    tmp_path: Path,
) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service = GitService()
    _git(repo, "remote", "set-url", "origin", "https://user:private@example.invalid/repo.git")
    urls = service.inspect(service.inspect_repository(repo))["remotes"][0]["urls"]
    assert urls == ["https://example.invalid/repo.git"]
    with pytest.raises(GitOperationError, match="password"):
        service.remote_state(repo, "origin", "main")

    marker = tmp_path / "external-helper-ran"
    _git(repo, "remote", "set-url", "origin", f"ext::sh -c touch {marker}")
    urls = service.inspect(service.inspect_repository(repo))["remotes"][0]["urls"]
    assert urls == ["unsupported remote URL"]
    with pytest.raises(GitOperationError, match="helpers"):
        service.remote_state(repo, "origin", "main")
    assert not marker.exists()


def test_worktree_proposal_requires_authorization_and_preserves_dirty_checkout(
    tmp_path: Path,
) -> None:
    repo, _bare, sha = _repository(tmp_path / "repo")
    dirty = repo / "uncommitted-user-file.txt"
    dirty.write_text("untouched", encoding="utf-8")
    status_before = _git(repo, "status", "--porcelain=v1", "-z").stdout
    service, projects, plan_id = _services(tmp_path, repo)
    project_id = projects.list()[0].project_id
    proposal = service.propose(
        project_id,
        plan_id,
        base_ref="main",
        target_branch="feat/supervised",
        branch_mode="new",
        remote=None,
    )
    assert proposal["state"] == "awaiting_authorization"
    assert proposal["effective_auto_push"] is False
    assert proposal["effective_auto_merge"] is False
    assert proposal["base_sha"] == sha
    assert not Path(proposal["worktree_path"]).exists()
    with pytest.raises(PreparationError, match="authorized"):
        service.create_worktree(proposal["preparation_id"])

    with pytest.raises(PreparationError, match="does not match"):
        service.authorize(proposal["preparation_id"], "0" * 64)
    service.authorize(proposal["preparation_id"], proposal["authorization_digest"])
    created = service.create_worktree(proposal["preparation_id"])
    assert created["state"] == "worktree_ready"
    assert created["worktree_sha"] == sha
    assert Path(created["worktree_path"]).is_dir()
    assert _git(repo, "status", "--porcelain=v1", "-z").stdout == status_before
    assert dirty.read_text(encoding="utf-8") == "untouched"
    assert (
        _git(Path(created["worktree_path"]), "branch", "--show-current").stdout.decode().strip()
        == "feat/supervised"
    )


def test_continuation_is_allowed_only_for_unoccupied_existing_branch(tmp_path: Path) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    _git(repo, "branch", "feat/continue", "main")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(
        service,
        projects,
        plan_id,
        branch="feat/continue",
        mode="continue",
        base="feat/continue",
    )
    assert prepared["state"] == "worktree_ready"
    with pytest.raises(PreparationError, match="checked out"):
        service.propose(
            projects.list()[0].project_id,
            plan_id,
            base_ref="feat/continue",
            target_branch="feat/continue",
            branch_mode="continue",
            remote=None,
        )


def test_protected_branch_is_rejected_before_authorization(tmp_path: Path) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    with pytest.raises(PreparationError, match="Protected"):
        service.propose(
            projects.list()[0].project_id,
            plan_id,
            base_ref="main",
            target_branch="main",
            branch_mode="continue",
            remote=None,
        )


def test_authorized_proposal_becomes_stale_if_base_changes_before_worktree_creation(
    tmp_path: Path,
) -> None:
    repo, _bare, old_sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    project_id = projects.list()[0].project_id
    proposal = service.propose(
        project_id,
        plan_id,
        base_ref="main",
        target_branch="feat/stale-base",
        branch_mode="new",
        remote=None,
    )
    service.authorize(proposal["preparation_id"], proposal["authorization_digest"])
    (repo / "followup.txt").write_text("base changed\n", encoding="utf-8")
    _git(repo, "add", "--", "followup.txt")
    _git(repo, "commit", "--no-verify", "-m", "move authorized base")
    with pytest.raises(PreparationError, match="base reference changed"):
        service.create_worktree(proposal["preparation_id"])
    assert service.get_preparation(proposal["preparation_id"])["state"] == "stale"
    assert service.get_preparation(proposal["preparation_id"])["worktree_path"] is None
    assert _git(repo, "branch", "--list", "feat/stale-base").stdout == b""
    assert _git(repo, "rev-parse", "HEAD").stdout.decode().strip() != old_sha


def test_managed_worktree_parent_symlink_is_rejected_without_writing_outside(
    tmp_path: Path,
) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    project_id = projects.list()[0].project_id
    worktree_root = tmp_path / "managed-worktrees"
    outside = tmp_path / "outside"
    outside.mkdir()
    worktree_root.mkdir()
    (worktree_root / project_id).symlink_to(outside, target_is_directory=True)
    with pytest.raises(PreparationError, match="parent"):
        service.propose(
            project_id,
            plan_id,
            base_ref="main",
            target_branch="feat/symlink-root",
            branch_mode="new",
            remote=None,
        )
    assert list(outside.iterdir()) == []


def test_checkpoint_push_divergence_and_recovery_use_only_owned_resources(tmp_path: Path) -> None:
    repo, bare, _base_sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id, remote="origin")
    preparation_id = prepared["id"]
    worktree = Path(prepared["worktree_path"])
    (worktree / "README.md").write_text("checkpoint contents\n", encoding="utf-8")
    (worktree / ".env").write_text("SECRET=not-for-commit\n", encoding="utf-8")
    with pytest.raises(PreparationError, match="sensitive"):
        service.checkpoint_preview(preparation_id, [".env"], "unsafe")
    (worktree / "credentials.txt").write_text(
        "api_key=abcdefghijklmnopqrstuvwxyz123456\n", encoding="utf-8"
    )
    with pytest.raises(PreparationError, match="credential pattern"):
        service.checkpoint_preview(preparation_id, ["credentials.txt"], "unsafe")
    (worktree / "credentials.txt").unlink()

    hook_marker = tmp_path / "pre-commit-hook-ran"
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch '{hook_marker}'\n", encoding="utf-8")
    hook.chmod(0o700)

    preview = service.checkpoint_preview(preparation_id, ["README.md"], "save README")
    (worktree / "README.md").write_text("changed after preview\n", encoding="utf-8")
    with pytest.raises(PreparationError, match="changed"):
        service.create_checkpoint(
            preparation_id,
            files=["README.md"],
            message="save README",
            authorization_digest=preview["authorization_digest"],
        )
    (worktree / "README.md").write_text("checkpoint contents\n", encoding="utf-8")
    (worktree / ".env").unlink()
    preview = service.checkpoint_preview(preparation_id, ["README.md"], "save README")
    checkpoint = service.create_checkpoint(
        preparation_id,
        files=["README.md"],
        message="save README",
        authorization_digest=preview["authorization_digest"],
    )
    assert checkpoint["files"] == ["README.md"]
    assert _git(worktree, "status", "--porcelain=v1", "-z").stdout == b""
    assert not hook_marker.exists()

    push_preview = service.push_preview(preparation_id)
    pushed = service.push(preparation_id, push_preview["authorization_digest"])
    remote_sha = _git(bare, "rev-parse", "refs/heads/feat/managed-test").stdout.decode().strip()
    assert pushed["sha"] == checkpoint["commit_sha"] == remote_sha

    recovery = service.recover_new_branch(
        preparation_id,
        branch="recovery/checkpoint",
        source_sha=checkpoint["commit_sha"],
    )
    assert recovery["result_sha"] == checkpoint["commit_sha"]
    assert Path(recovery["worktree_path"]).is_dir()
    with pytest.raises(PreparationError, match="not recorded"):
        service.recover_new_branch(
            preparation_id,
            branch="recovery/unknown-sha",
            source_sha="0" * 40,
        )
    reverted = service.recover_revert(preparation_id, checkpoint["commit_sha"])
    assert reverted["state"] == "completed"
    assert (worktree / "README.md").read_text(encoding="utf-8") == "initial\n"

    clone = tmp_path / "remote-clone"
    subprocess.run(["git", "clone", str(bare), str(clone)], check=True, capture_output=True)
    _git(clone, "config", "user.name", "Remote Test")
    _git(clone, "config", "user.email", "remote@example.invalid")
    _git(clone, "checkout", "feat/managed-test")
    (clone / "README.md").write_text("remote divergence\n", encoding="utf-8")
    _git(clone, "add", "--", "README.md")
    _git(clone, "commit", "--no-verify", "-m", "remote update")
    _git(clone, "push", "origin", "feat/managed-test")
    remote_after_divergence = (
        _git(bare, "rev-parse", "refs/heads/feat/managed-test").stdout.decode().strip()
    )
    with pytest.raises(PreparationError, match="unknown locally"):
        service.push_preview(preparation_id)
    assert (
        _git(bare, "rev-parse", "refs/heads/feat/managed-test").stdout.decode().strip()
        == remote_after_divergence
    )


def test_revert_conflict_is_aborted_and_keeps_worktree_for_recovery(tmp_path: Path) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id)
    preparation_id = prepared["id"]
    worktree = Path(prepared["worktree_path"])
    (worktree / "README.md").write_text("checkpoint line\n", encoding="utf-8")
    preview = service.checkpoint_preview(preparation_id, ["README.md"], "checkpoint line")
    checkpoint = service.create_checkpoint(
        preparation_id,
        files=["README.md"],
        message="checkpoint line",
        authorization_digest=preview["authorization_digest"],
    )
    (worktree / "README.md").write_text("later conflicting line\n", encoding="utf-8")
    _git(worktree, "add", "--", "README.md")
    _git(worktree, "commit", "--no-verify", "-m", "later conflicting change")
    head_before = _git(worktree, "rev-parse", "HEAD").stdout.decode().strip()

    with pytest.raises(PreparationError, match="aborted"):
        service.recover_revert(preparation_id, checkpoint["commit_sha"])
    assert _git(worktree, "rev-parse", "HEAD").stdout.decode().strip() == head_before
    assert _git(worktree, "status", "--porcelain=v1", "-z").stdout == b""


def test_checkpoint_uses_literal_pathspec_and_does_not_run_repository_hooks(
    tmp_path: Path,
) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id)
    worktree = Path(prepared["worktree_path"])
    filename = ":(glob)*"
    (worktree / filename).write_text("literal path\n", encoding="utf-8")
    preview = service.checkpoint_preview(prepared["id"], [filename], "literal filename")
    checkpoint = service.create_checkpoint(
        prepared["id"],
        files=[filename],
        message="literal filename",
        authorization_digest=preview["authorization_digest"],
    )
    assert checkpoint["files"] == [filename]
    committed = (
        _git(worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD")
        .stdout.decode()
        .splitlines()
    )
    assert committed == [filename]


def test_worktree_identity_and_registered_operations_survive_service_restart(
    tmp_path: Path,
) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id)
    reopened = OperationStore(tmp_path / "data" / "operations.json")
    records = reopened.read()
    assert records["preparations"][0]["id"] == prepared["id"]
    assert records["events"][-1]["action"] == "worktree.created"
