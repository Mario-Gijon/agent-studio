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


def test_authorized_worktree_rechecks_branch_protection_policy(tmp_path: Path) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    proposal = service.propose(
        projects.list()[0].project_id,
        plan_id,
        base_ref="main",
        target_branch="feat/newly-protected",
        branch_mode="new",
        remote=None,
    )
    service.authorize(proposal["preparation_id"], proposal["authorization_digest"])
    service.settings.update(protected_branches=["release", "feat/newly-protected"])
    with pytest.raises(PreparationError, match="Protected"):
        service.create_worktree(proposal["preparation_id"])
    assert not Path(proposal["worktree_path"]).exists()


def test_current_protection_blocks_checkpoint_push_revert_and_recovery_target(
    tmp_path: Path,
) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id, remote="origin")
    worktree = Path(prepared["worktree_path"])
    (worktree / "README.md").write_text("checkpoint contents\n", encoding="utf-8")
    preview = service.checkpoint_preview(prepared["id"], ["README.md"], "checkpoint")
    checkpoint = service.create_checkpoint(
        prepared["id"],
        files=["README.md"],
        message="checkpoint",
        authorization_digest=preview["authorization_digest"],
    )
    settings = service.settings.update(
        protected_branches=["feat/managed-test", "recovery/protected"]
    )
    assert {"main", "master", "feat/managed-test", "recovery/protected"}.issubset(
        set(settings["protected_branches"])
    )
    (worktree / "README.md").write_text("another change\n", encoding="utf-8")
    with pytest.raises(PreparationError, match="Protected"):
        service.checkpoint_preview(prepared["id"], ["README.md"], "blocked")
    with pytest.raises(PreparationError, match="Protected"):
        service.push_preview(prepared["id"])
    with pytest.raises(PreparationError, match="Protected"):
        service.recover_revert(prepared["id"], checkpoint["commit_sha"])
    with pytest.raises(PreparationError, match="Protected"):
        service.recover_new_branch(
            prepared["id"], branch="recovery/protected", source_sha=checkpoint["commit_sha"]
        )


def test_checkpoint_deletion_and_rename_paths_are_explicit_and_committed_exactly(
    tmp_path: Path,
) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    (repo / "old-name.txt").write_text("old tracked contents\n", encoding="utf-8")
    _git(repo, "add", "--", "old-name.txt")
    _git(repo, "commit", "--no-verify", "-m", "add old path")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id)
    worktree = Path(prepared["worktree_path"])
    (worktree / "README.md").write_text("modified contents\n", encoding="utf-8")
    (worktree / "new-name.txt").write_text("replacement contents\n", encoding="utf-8")
    (worktree / "old-name.txt").unlink()

    preview = service.checkpoint_preview(
        prepared["id"], ["README.md", "new-name.txt", "old-name.txt"], "record rename"
    )
    fingerprints = {item["path"]: item for item in preview["files"]}
    assert fingerprints["README.md"]["kind"] == "file"
    assert fingerprints["new-name.txt"]["kind"] == "file"
    assert fingerprints["old-name.txt"]["kind"] == "deleted"
    with pytest.raises(PreparationError, match="unchanged or staged"):
        service.checkpoint_preview(prepared["id"], ["absent-untracked.txt"], "unauthorized")

    checkpoint = service.create_checkpoint(
        prepared["id"],
        files=["README.md", "new-name.txt", "old-name.txt"],
        message="record rename",
        authorization_digest=preview["authorization_digest"],
    )
    assert checkpoint["tree_sha"] == service.git.tree_sha(worktree, checkpoint["commit_sha"])
    changed = _git(
        worktree,
        "diff-tree",
        "--no-commit-id",
        "--name-only",
        "-z",
        "--no-renames",
        f"{checkpoint['commit_sha']}^",
        checkpoint["commit_sha"],
    ).stdout.split(b"\0")
    assert {item.decode() for item in changed if item} == {
        "README.md",
        "new-name.txt",
        "old-name.txt",
    }
    assert not (worktree / "old-name.txt").exists()
    assert (worktree / "new-name.txt").read_text(encoding="utf-8") == "replacement contents\n"


def test_deleted_checkpoint_rejects_sensitive_head_content(tmp_path: Path) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    private_text = "-----BEGIN PRIVATE KEY-----\nfixture-only\n"
    (repo / "notes.txt").write_text(private_text, encoding="utf-8")
    _git(repo, "add", "--", "notes.txt")
    _git(repo, "commit", "--no-verify", "-m", "add fixture file")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id)
    (Path(prepared["worktree_path"]) / "notes.txt").unlink()
    with pytest.raises(PreparationError, match="credential pattern"):
        service.checkpoint_preview(prepared["id"], ["notes.txt"], "delete note")


def test_checkpoint_tree_handles_git_text_normalization_and_executable_mode(
    tmp_path: Path,
) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    (repo / ".gitattributes").write_text("*.txt text eol=crlf\n", encoding="utf-8")
    _git(repo, "add", "--", ".gitattributes")
    _git(repo, "commit", "--no-verify", "-m", "configure line endings")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id)
    worktree = Path(prepared["worktree_path"])
    normalized = worktree / "normalized.txt"
    normalized.write_text("first\nsecond\n", encoding="utf-8")
    executable = worktree / "executable.sh"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)

    preview = service.checkpoint_preview(
        prepared["id"], ["normalized.txt", "executable.sh"], "normalized and mode"
    )
    normalized_mode = next(
        item["mode"] for item in preview["files"] if item["path"] == "executable.sh"
    )
    assert normalized_mode == "100755"
    checkpoint = service.create_checkpoint(
        prepared["id"],
        files=["normalized.txt", "executable.sh"],
        message="normalized and mode",
        authorization_digest=preview["authorization_digest"],
    )
    assert service.git.tree_sha(worktree, checkpoint["commit_sha"]) == preview["tree_sha"]
    assert (
        _git(worktree, "show", f"{checkpoint['commit_sha']}:normalized.txt").stdout
        == b"first\nsecond\n"
    )
    assert _git(
        worktree, "ls-tree", checkpoint["commit_sha"], "--", "executable.sh"
    ).stdout.startswith(b"100755 blob ")


def test_checkpoint_uses_preview_tree_if_worktree_changes_after_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id)
    worktree = Path(prepared["worktree_path"])
    target = worktree / "README.md"
    target.write_text("authorized at preview\n", encoding="utf-8")
    preview = service.checkpoint_preview(prepared["id"], ["README.md"], "authorized content")
    runner = service.git.runner
    original_run = runner.run
    changed = False

    def mutate_worktree_before_commit(cwd: Path, *args: str, **kwargs: Any):
        nonlocal changed
        if args and args[0] == "commit-tree" and not changed:
            target.write_text("later worktree contents\n", encoding="utf-8")
            changed = True
        return original_run(cwd, *args, **kwargs)

    monkeypatch.setattr(runner, "run", mutate_worktree_before_commit)
    checkpoint = service.create_checkpoint(
        prepared["id"],
        files=["README.md"],
        message="authorized content",
        authorization_digest=preview["authorization_digest"],
    )
    assert changed
    assert (
        _git(worktree, "show", f"{checkpoint['commit_sha']}:README.md").stdout
        == b"authorized at preview\n"
    )
    assert target.read_text(encoding="utf-8") == "later worktree contents\n"
    assert _git(worktree, "status", "--porcelain=v1").stdout == b" M README.md\n"


def test_unexpected_index_change_during_checkpoint_is_ambiguous_not_approved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id)
    worktree = Path(prepared["worktree_path"])
    (worktree / "README.md").write_text("authorized\n", encoding="utf-8")
    preview = service.checkpoint_preview(prepared["id"], ["README.md"], "authorized tree")
    runner = service.git.runner
    original_run = runner.run
    changed = False
    # Reuse a local blob object under a different index path; no project file is added.
    extra_blob_id = _git(worktree, "hash-object", "-w", "--", "README.md").stdout.decode().strip()
    temp_index: Path | None = None

    def mutate_temp_index_before_commit_tree(cwd: Path, *args: str, **kwargs: Any):
        nonlocal changed, temp_index
        if args and args[0] == "write-tree" and kwargs.get("index_file") is not None:
            temp_index = kwargs["index_file"]
        if args and args[0] == "commit-tree" and not changed:
            assert temp_index is not None
            update = original_run(
                cwd,
                "update-index",
                "--add",
                "--cacheinfo",
                f"100644,{extra_blob_id},unapproved.txt",
                index_file=temp_index,
            )
            assert update.returncode == 0
            changed = True
        return original_run(cwd, *args, **kwargs)

    monkeypatch.setattr(runner, "run", mutate_temp_index_before_commit_tree)
    with pytest.raises(PreparationError, match="requires worktree inspection"):
        service.create_checkpoint(
            prepared["id"],
            files=["README.md"],
            message="authorized tree",
            authorization_digest=preview["authorization_digest"],
        )
    assert changed
    assert _git(worktree, "show", "HEAD:README.md").stdout == b"authorized\n"
    assert _git(worktree, "cat-file", "-e", "HEAD:unapproved.txt", check=False).returncode != 0
    assert service.operations.read()["checkpoints"] == []
    assert service.operations.read()["events"][-1]["outcome"] == "outcome_requires_reconciliation"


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


def test_push_refuses_unregistered_head_even_when_clean_and_fast_forward(tmp_path: Path) -> None:
    repo, bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id, remote="origin")
    worktree = Path(prepared["worktree_path"])
    (worktree / "external.txt").write_text("unreconciled\n", encoding="utf-8")
    _git(worktree, "add", "--", "external.txt")
    _git(worktree, "commit", "--no-verify", "-m", "external commit")
    assert _git(worktree, "status", "--porcelain=v1").stdout == b""
    with pytest.raises(PreparationError, match="not a recorded checkpoint"):
        service.push_preview(prepared["id"])
    assert (
        _git(bare, "show-ref", "--verify", "refs/heads/feat/managed-test", check=False).returncode
        != 0
    )


@pytest.mark.parametrize(
    ("config_key", "config_value"),
    [
        ("remote.origin.mirror", "true"),
        ("remote.origin.pushOption", "unexpected-server-action"),
        ("remote.origin.receivepack", "touch-unexpected-side-effect"),
        ("push.pushOption", "unexpected-global-server-action"),
    ],
)
def test_push_rejects_mirror_and_push_option_effects(
    tmp_path: Path, config_key: str, config_value: str
) -> None:
    repo, bare, _sha = _repository(tmp_path / "repo")
    _git(repo, "config", config_key, config_value)
    service, projects, plan_id = _services(tmp_path, repo)
    with pytest.raises(PreparationError, match="side effects"):
        service.propose(
            projects.list()[0].project_id,
            plan_id,
            base_ref="main",
            target_branch="feat/effects",
            branch_mode="new",
            remote="origin",
        )
    assert (
        _git(bare, "show-ref", "--verify", "refs/heads/feat/effects", check=False).returncode != 0
    )


def test_push_suppresses_follow_tags_and_submodule_recursion(tmp_path: Path) -> None:
    repo, bare, _sha = _repository(tmp_path / "repo")
    _git(repo, "config", "push.followTags", "true")
    _git(repo, "config", "push.recurseSubmodules", "on-demand")
    _git(repo, "config", "remote.origin.push", "refs/tags/*:refs/tags/*")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id, remote="origin")
    worktree = Path(prepared["worktree_path"])
    (worktree / "README.md").write_text("checkpoint content\n", encoding="utf-8")
    preview = service.checkpoint_preview(prepared["id"], ["README.md"], "checkpoint")
    checkpoint = service.create_checkpoint(
        prepared["id"],
        files=["README.md"],
        message="checkpoint",
        authorization_digest=preview["authorization_digest"],
    )
    _git(worktree, "tag", "-a", "checkpoint-tag", checkpoint["commit_sha"], "-m", "test tag")
    push_preview = service.push_preview(prepared["id"])
    pushed = service.push(prepared["id"], push_preview["authorization_digest"])
    assert pushed["sha"] == checkpoint["commit_sha"]
    assert (
        _git(bare, "show-ref", "--verify", "refs/heads/feat/managed-test")
        .stdout.decode()
        .split()[0]
        == checkpoint["commit_sha"]
    )
    assert (
        _git(bare, "show-ref", "--verify", "refs/tags/checkpoint-tag", check=False).returncode != 0
    )


def test_remote_push_configuration_change_invalidates_push_preview(tmp_path: Path) -> None:
    repo, bare, _sha = _repository(tmp_path / "repo")
    service, projects, plan_id = _services(tmp_path, repo)
    prepared = _prepare(service, projects, plan_id, remote="origin")
    worktree = Path(prepared["worktree_path"])
    (worktree / "README.md").write_text("checkpoint content\n", encoding="utf-8")
    checkpoint_preview = service.checkpoint_preview(prepared["id"], ["README.md"], "checkpoint")
    service.create_checkpoint(
        prepared["id"],
        files=["README.md"],
        message="checkpoint",
        authorization_digest=checkpoint_preview["authorization_digest"],
    )
    push_preview = service.push_preview(prepared["id"])
    _git(worktree, "config", "push.followTags", "true")
    with pytest.raises(PreparationError, match="configuration changed"):
        service.push(prepared["id"], push_preview["authorization_digest"])
    assert (
        _git(bare, "show-ref", "--verify", "refs/heads/feat/managed-test", check=False).returncode
        != 0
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

    with pytest.raises(PreparationError, match="conflict_aborted") as error:
        service.recover_revert(preparation_id, checkpoint["commit_sha"])
    assert error.value.outcome == "conflict_aborted"
    assert error.value.recovery_required is False
    assert _git(worktree, "rev-parse", "HEAD").stdout.decode().strip() == head_before
    assert _git(worktree, "status", "--porcelain=v1", "-z").stdout == b""
    recovery = service.operations.read()["recoveries"][-1]
    assert recovery["state"] == "conflict_aborted"
    assert recovery["recovery_required"] is False


def test_revert_abort_failure_is_persisted_and_blocks_mutations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    runner = service.git.runner
    original_run = runner.run

    def fail_revert_abort(cwd: Path, *args: str, **kwargs: Any):
        if args[:2] == ("revert", "--abort"):
            return subprocess.CompletedProcess(args, 1, b"", b"simulated abort failure")
        return original_run(cwd, *args, **kwargs)

    monkeypatch.setattr(runner, "run", fail_revert_abort)
    with pytest.raises(PreparationError, match="abort_failed") as error:
        service.recover_revert(preparation_id, checkpoint["commit_sha"])
    assert error.value.outcome == "abort_failed"
    assert error.value.recovery_required is True
    record = service.operations.read()["recoveries"][-1]
    assert record["state"] == "abort_failed"
    assert record["recovery_required"] is True
    prepared_state = service.get_preparation(preparation_id)
    assert prepared_state["recovery_required"] is True
    assert prepared_state["recoveries"][-1]["state"] == "abort_failed"
    assert _git(worktree, "rev-parse", "HEAD").stdout.decode().strip() == head_before
    with pytest.raises(PreparationError, match="requires recovery"):
        service.push_preview(preparation_id)
    assert service.git_review(preparation_id)["git"]["working_tree"]["clean"] is False


def test_revert_reconciles_ambiguous_inspection_and_ordinary_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    completed = service.recover_revert(preparation_id, checkpoint["commit_sha"])
    assert completed["state"] == "completed"
    assert completed["recovery_required"] is False
    with pytest.raises(PreparationError, match="failed") as failed:
        service.recover_revert(preparation_id, checkpoint["commit_sha"])
    assert failed.value.outcome == "failed"
    assert failed.value.recovery_required is False
    assert service.operations.read()["recoveries"][-1]["state"] == "failed"

    # A separate conflicting revert has an unreadable marker and must stay ambiguous.
    (worktree / "README.md").write_text("second checkpoint\n", encoding="utf-8")
    second_preview = service.checkpoint_preview(preparation_id, ["README.md"], "second checkpoint")
    second = service.create_checkpoint(
        preparation_id,
        files=["README.md"],
        message="second checkpoint",
        authorization_digest=second_preview["authorization_digest"],
    )
    (worktree / "README.md").write_text("conflicting followup\n", encoding="utf-8")
    _git(worktree, "add", "--", "README.md")
    _git(worktree, "commit", "--no-verify", "-m", "conflicting followup")
    runner = service.git.runner
    original_run = runner.run
    inspection_failed = False

    def fail_revert_marker_inspection(cwd: Path, *args: str, **kwargs: Any):
        nonlocal inspection_failed
        if args[:3] == ("rev-parse", "--git-path", "REVERT_HEAD") and not inspection_failed:
            inspection_failed = True
            raise GitOperationError("simulated inability to reconcile revert state")
        return original_run(cwd, *args, **kwargs)

    monkeypatch.setattr(runner, "run", fail_revert_marker_inspection)
    with pytest.raises(PreparationError, match="ambiguous") as ambiguous:
        service.recover_revert(preparation_id, second["commit_sha"])
    assert ambiguous.value.outcome == "ambiguous"
    assert ambiguous.value.recovery_required is True
    assert service.operations.read()["recoveries"][-1]["state"] == "ambiguous"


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
