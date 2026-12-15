"""Deterministic, shell-free Git inspection and mutation helpers."""

from __future__ import annotations

import hashlib
import os
import re
import signal
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit


class GitOperationError(RuntimeError):
    """Git operation failed; the original stderr is intentionally not exposed."""


@dataclass(frozen=True)
class RepositoryIdentity:
    checkout_root: Path
    git_dir: Path
    common_git_dir: Path
    linked_worktree: bool


class GitRunner:
    def run(
        self,
        cwd: Path,
        *args: str,
        timeout: float = 15.0,
        check: bool = True,
        disable_hooks: bool = True,
        max_stdout_bytes: int = 32 * 1024 * 1024,
    ) -> subprocess.CompletedProcess[bytes]:
        if timeout <= 0 or timeout > 120:
            raise ValueError("Git timeout must be between 0 and 120 seconds")
        if max_stdout_bytes <= 0 or max_stdout_bytes > 64 * 1024 * 1024:
            raise ValueError("Git output limit must be between 1 byte and 64 MiB")
        command = ["git", "-c", "protocol.ext.allow=never", "-c", "core.fsmonitor=false"]
        if disable_hooks:
            command.extend(("-c", "core.hooksPath=/dev/null"))
        command.extend(("-C", str(cwd), *args))
        environment = os.environ.copy()
        environment["GIT_TERMINAL_PROMPT"] = "0"
        environment["GCM_INTERACTIVE"] = "Never"
        environment["GIT_OPTIONAL_LOCKS"] = "0"
        for key in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_COMMON_DIR",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_PREFIX",
            "GIT_CONFIG_COUNT",
        ):
            environment.pop(key, None)
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=environment,
                start_new_session=True,
            )
        except OSError as exc:
            raise GitOperationError("Git could not be started") from exc

        stdout_buffer = bytearray()
        stderr_buffer = bytearray()
        stdout_overflow = threading.Event()

        def drain(
            stream: Any,
            target: bytearray,
            limit: int,
            overflow: threading.Event | None = None,
        ) -> None:
            while chunk := stream.read(64 * 1024):
                remaining = limit - len(target)
                if remaining > 0:
                    target.extend(chunk[:remaining])
                if overflow is not None and len(chunk) > remaining:
                    overflow.set()

        assert process.stdout is not None and process.stderr is not None
        readers = [
            threading.Thread(
                target=drain,
                args=(process.stdout, stdout_buffer, max_stdout_bytes, stdout_overflow),
                daemon=True,
            ),
            threading.Thread(
                target=drain, args=(process.stderr, stderr_buffer, 512 * 1024), daemon=True
            ),
        ]
        for reader in readers:
            reader.start()
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=2)
            except OSError, subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    pass
                process.wait()
            for reader in readers:
                reader.join(timeout=2)
            raise GitOperationError("Git operation timed out") from exc
        for reader in readers:
            reader.join()
        result = subprocess.CompletedProcess(
            command,
            returncode,
            bytes(stdout_buffer),
            bytes(stderr_buffer),
        )
        if stdout_overflow.is_set():
            raise GitOperationError("Git output exceeded the supported limit")
        if check and result.returncode != 0:
            raise GitOperationError("Git operation was rejected or failed")
        return result


class GitService:
    def __init__(self, runner: GitRunner | None = None) -> None:
        self.runner = runner or GitRunner()

    def inspect_repository(self, value: str | Path) -> RepositoryIdentity:
        try:
            candidate = Path(value).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise GitOperationError("Repository path does not exist") from exc
        if not candidate.is_dir():
            raise GitOperationError("Repository path is not a directory")
        top = self.runner.run(candidate, "rev-parse", "--show-toplevel")
        checkout_root = Path(_decode(top.stdout).strip()).resolve(strict=True)
        git_dir_result = self.runner.run(checkout_root, "rev-parse", "--absolute-git-dir")
        git_dir = Path(_decode(git_dir_result.stdout).strip()).resolve(strict=True)
        common_result = self.runner.run(checkout_root, "rev-parse", "--git-common-dir")
        common_value = Path(_decode(common_result.stdout).strip())
        common_git_dir = (
            common_value if common_value.is_absolute() else checkout_root / common_value
        ).resolve(strict=True)
        marker = checkout_root / ".git"
        return RepositoryIdentity(
            checkout_root=checkout_root,
            git_dir=git_dir,
            common_git_dir=common_git_dir,
            linked_worktree=marker.is_file(),
        )

    def verify_identity(
        self,
        checkout_root: str | Path,
        common_git_dir: str | Path,
        git_dir: str | Path,
    ) -> RepositoryIdentity:
        identity = self.inspect_repository(checkout_root)
        if (
            identity.checkout_root != Path(checkout_root)
            or identity.common_git_dir != Path(common_git_dir)
            or identity.git_dir != Path(git_dir)
        ):
            raise GitOperationError("Registered repository identity changed")
        return identity

    def inspect(self, identity: RepositoryIdentity) -> dict[str, Any]:
        root = identity.checkout_root
        head = _decode(self.runner.run(root, "rev-parse", "--verify", "HEAD^{commit}").stdout)
        branch_result = self.runner.run(
            root, "symbolic-ref", "--quiet", "--short", "HEAD", check=False
        )
        current_branch = (
            _decode(branch_result.stdout).strip() if branch_result.returncode == 0 else None
        )
        local_branches = self._refs(root, "refs/heads")
        remote_branches = [
            value for value in self._refs(root, "refs/remotes") if not value.endswith("/HEAD")
        ]
        remotes = self._remotes(root)
        status_entries = _parse_status(
            self.runner.run(
                root,
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
                "--no-renames",
            ).stdout
        )
        worktrees = self.worktrees(root)
        return {
            "checkout_root": str(root),
            "git_dir": str(identity.git_dir),
            "common_git_dir": str(identity.common_git_dir),
            "linked_worktree": identity.linked_worktree,
            "current_branch": current_branch,
            "head_sha": head.strip(),
            "local_branches": local_branches,
            "remote_tracking_branches": remote_branches,
            "remotes": remotes,
            "working_tree": {
                "clean": not status_entries,
                "changes": status_entries,
            },
            "worktrees": worktrees,
        }

    def diff(self, identity: RepositoryIdentity, *, staged: bool = False) -> dict[str, Any]:
        args = ["diff"]
        if staged:
            args.append("--cached")
        args.extend(("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", "--binary"))
        result = self.runner.run(
            identity.checkout_root,
            *args,
            timeout=30,
            max_stdout_bytes=2 * 1024 * 1024,
        )
        return {"text": _decode(result.stdout), "bytes": len(result.stdout), "truncated": False}

    def resolve_base(self, root: Path, value: str) -> tuple[str, str]:
        normalized = value.strip()
        if not normalized or normalized != value or "\x00" in normalized:
            raise GitOperationError("Base reference is invalid")
        if re.fullmatch(r"[0-9a-fA-F]{40,64}", normalized):
            ref = normalized.lower()
        elif normalized.startswith(("refs/remotes/", "refs/heads/")):
            checked = self.runner.run(root, "check-ref-format", normalized, check=False)
            if checked.returncode != 0 or normalized.endswith("/HEAD"):
                raise GitOperationError("Base reference is invalid")
            if normalized.startswith("refs/remotes/"):
                available = self._refs(root, "refs/remotes")
                if normalized.removeprefix("refs/remotes/") not in available:
                    raise GitOperationError("Base remote-tracking reference is not present locally")
            else:
                available = self._refs(root, "refs/heads")
                if normalized.removeprefix("refs/heads/") not in available:
                    raise GitOperationError("Base local branch is not present")
            ref = normalized
        elif normalized.startswith("refs/"):
            raise GitOperationError(
                "Only local branches, remote-tracking refs, and SHAs are valid bases"
            )
        else:
            checked = self.runner.run(root, "check-ref-format", "--branch", normalized, check=False)
            expanded = _decode(checked.stdout).strip()
            if checked.returncode != 0 or expanded != normalized:
                raise GitOperationError("Base branch name is invalid")
            local_branches = self._refs(root, "refs/heads")
            remote_branches = self._refs(root, "refs/remotes")
            if normalized in local_branches:
                ref = f"refs/heads/{normalized}"
            elif normalized in remote_branches and not normalized.endswith("/HEAD"):
                ref = f"refs/remotes/{normalized}"
            else:
                raise GitOperationError("Base must be a local branch or remote-tracking reference")
        result = self.runner.run(
            root,
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{ref}^{{commit}}",
            check=False,
        )
        if result.returncode != 0:
            raise GitOperationError("Base reference does not resolve to a local commit")
        sha = _decode(result.stdout).strip()
        if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            raise GitOperationError("Git returned an invalid base commit id")
        return ref, sha

    def validate_branch_name(self, root: Path, branch: str) -> str:
        if not isinstance(branch, str) or not branch or branch != branch.strip():
            raise GitOperationError("Target branch name is invalid")
        result = self.runner.run(root, "check-ref-format", "--branch", branch, check=False)
        if result.returncode != 0 or _decode(result.stdout).strip() != branch:
            raise GitOperationError("Target branch name is invalid")
        return branch

    def worktrees(self, root: Path) -> list[dict[str, Any]]:
        output = self.runner.run(root, "worktree", "list", "--porcelain", "-z").stdout
        result: list[dict[str, Any]] = []
        for raw_record in output.split(b"\0\0"):
            fields = raw_record.split(b"\0")
            values: dict[str, str] = {}
            for field in fields:
                if b" " not in field:
                    continue
                key, value = field.split(b" ", 1)
                values[_decode(key)] = _decode(value)
            if "worktree" in values:
                result.append(
                    {
                        "path": values["worktree"],
                        "head_sha": values.get("HEAD"),
                        "branch": values.get("branch", "").removeprefix("refs/heads/") or None,
                        "detached": "detached" in values,
                        "locked": "locked" in values,
                        "prunable": "prunable" in values,
                    }
                )
        return result

    def remote_state(
        self, root: Path, remote: str, branch: str, *, push: bool = False
    ) -> str | None:
        self.validate_branch_name(root, branch)
        remotes = {_decode(line) for line in self.runner.run(root, "remote").stdout.splitlines()}
        if remote not in remotes:
            raise GitOperationError("Selected remote is not configured in this repository")
        urls = self._remote_urls(root, remote, push=push)
        if len(urls) != 1:
            raise GitOperationError("Selected remote has ambiguous URLs")
        remote_url = urls[0]
        _validate_remote_url(remote_url)
        result = self.runner.run(
            root,
            "ls-remote",
            "--heads",
            "--",
            remote_url,
            f"refs/heads/{branch}",
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            raise GitOperationError("Selected remote could not be checked")
        lines = [
            line.split()[0].decode("ascii") for line in result.stdout.splitlines() if line.strip()
        ]
        if len(lines) > 1:
            raise GitOperationError("Remote returned ambiguous branch state")
        if not lines:
            return None
        sha = lines[0]
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", sha):
            raise GitOperationError("Remote returned an invalid commit id")
        return sha.lower()

    def add_worktree(
        self,
        identity: RepositoryIdentity,
        path: Path,
        *,
        branch: str,
        base_sha: str,
        create_branch: bool,
    ) -> None:
        args = ["worktree", "add"]
        if create_branch:
            args.extend(("-b", branch, str(path), base_sha))
        else:
            args.extend((str(path), branch))
        self.runner.run(identity.checkout_root, *args, timeout=60)

    def stage_and_commit(
        self,
        worktree: Path,
        files: list[str],
        message: str,
        *,
        expected_head_sha: str,
    ) -> str:
        if not files:
            raise GitOperationError("Checkpoint requires at least one authorized file")
        if (
            not message.strip()
            or message != message.strip()
            or len(message) > 512
            or "\x00" in message
        ):
            raise GitOperationError("Checkpoint message is invalid")
        current_head = _decode(
            self.runner.run(worktree, "rev-parse", "--verify", "HEAD^{commit}").stdout
        ).strip()
        if current_head != expected_head_sha:
            raise GitOperationError("Checkpoint base changed after its preview")
        existing_index = self.runner.run(worktree, "diff", "--cached", "--quiet", check=False)
        if existing_index.returncode != 0:
            raise GitOperationError("Checkpoint refuses to include previously staged changes")
        self.runner.run(
            worktree,
            "add",
            "--",
            *(f":(literal){path}" for path in files),
            timeout=30,
        )
        staged = self.runner.run(
            worktree,
            "diff",
            "--cached",
            "--name-only",
            "-z",
            "--no-renames",
        ).stdout
        staged_paths = {_decode(item) for item in staged.split(b"\0") if item}
        if not staged_paths or staged_paths != set(files):
            raise GitOperationError("Staged files exceed the authorized checkpoint set")
        current_head_after_stage = _decode(
            self.runner.run(worktree, "rev-parse", "--verify", "HEAD^{commit}").stdout
        ).strip()
        if current_head_after_stage != expected_head_sha:
            raise GitOperationError("Checkpoint base changed before commit")
        commit_error: GitOperationError | None = None
        try:
            result = self.runner.run(
                worktree,
                "commit",
                "--no-verify",
                "--no-gpg-sign",
                "-m",
                message,
                timeout=60,
                check=False,
            )
            if result.returncode != 0:
                commit_error = GitOperationError("Git commit returned a failure status")
        except GitOperationError as exc:
            commit_error = exc
        try:
            head_after = _decode(
                self.runner.run(worktree, "rev-parse", "--verify", "HEAD^{commit}").stdout
            ).strip()
        except GitOperationError as exc:
            raise GitOperationError("Checkpoint outcome could not be reconciled") from exc
        if head_after == expected_head_sha:
            if commit_error is not None:
                raise GitOperationError("Checkpoint commit did not complete") from commit_error
            raise GitOperationError("Git reported success without creating a checkpoint commit")
        if not re.fullmatch(r"[0-9a-f]{40,64}", head_after):
            raise GitOperationError("Git returned an invalid checkpoint commit id")
        parent = self.runner.run(
            worktree,
            "rev-parse",
            "--verify",
            "--end-of-options",
            "HEAD^",
            check=False,
        )
        committed_paths = self.runner.run(
            worktree,
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-z",
            "--no-renames",
            "HEAD^",
            "HEAD",
            check=False,
        )
        committed_message = self.runner.run(
            worktree,
            "log",
            "-1",
            "--format=%B",
            check=False,
        )
        actual_paths = {_decode(item) for item in committed_paths.stdout.split(b"\0") if item}
        actual_message = _decode(committed_message.stdout).rstrip("\n")
        if (
            parent.returncode != 0
            or _decode(parent.stdout).strip() != expected_head_sha
            or committed_paths.returncode != 0
            or actual_paths != set(files)
            or committed_message.returncode != 0
            or actual_message != message
        ):
            raise GitOperationError(
                "Checkpoint commit outcome is ambiguous; worktree was preserved"
            )
        return head_after

    def push_normal(self, worktree: Path, remote: str, branch: str, sha: str) -> str:
        push_error: GitOperationError | None = None
        try:
            result = self.runner.run(
                worktree,
                "push",
                "--",
                remote,
                f"{sha}:refs/heads/{branch}",
                timeout=60,
                check=False,
            )
            if result.returncode != 0:
                push_error = GitOperationError("Git push returned a failure status")
        except GitOperationError as exc:
            push_error = exc
        try:
            actual = self.remote_state(worktree, remote, branch, push=True)
        except GitOperationError as exc:
            raise GitOperationError("Push outcome could not be reconciled with the remote") from exc
        if actual != sha:
            if push_error is not None:
                raise GitOperationError(
                    "Push was rejected and the remote did not reach the target"
                ) from push_error
            raise GitOperationError("Remote branch does not match the pushed commit")
        return actual

    def create_recovery_worktree(
        self,
        identity: RepositoryIdentity,
        path: Path,
        *,
        branch: str,
        sha: str,
    ) -> None:
        self.runner.run(
            identity.checkout_root,
            "worktree",
            "add",
            "-b",
            branch,
            str(path),
            sha,
            timeout=60,
        )

    def revert(self, worktree: Path, sha: str) -> str:
        status = self.runner.run(
            worktree,
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--no-renames",
        ).stdout
        if status:
            raise GitOperationError("Recovery requires a clean managed worktree")
        result = self.runner.run(worktree, "revert", "--no-edit", sha, timeout=60, check=False)
        if result.returncode != 0:
            aborted = self.runner.run(worktree, "revert", "--abort", timeout=30, check=False)
            if aborted.returncode != 0:
                raise GitOperationError("Revert conflicted and could not be safely aborted")
            raise GitOperationError("Revert conflicted; operation was aborted without resolution")
        return _decode(
            self.runner.run(worktree, "rev-parse", "--verify", "HEAD^{commit}").stdout
        ).strip()

    def _refs(self, root: Path, prefix: str) -> list[str]:
        result = self.runner.run(root, "for-each-ref", "--format=%(refname:short)", prefix)
        return sorted(_decode(line) for line in result.stdout.splitlines())

    def _remotes(self, root: Path) -> list[dict[str, Any]]:
        names = [
            _decode(line) for line in self.runner.run(root, "remote").stdout.splitlines() if line
        ]
        result: list[dict[str, Any]] = []
        for name in sorted(names):
            urls = self._remote_urls(root, name)
            push_urls = self._remote_urls(root, name, push=True)
            result.append(
                {
                    "name": name,
                    "urls": [_safe_display_remote_url(url) for url in urls],
                    "push_urls": [_safe_display_remote_url(url) for url in push_urls],
                    "configuration_sha256": hashlib.sha256(
                        ("\0".join(urls) + "\0push\0" + "\0".join(push_urls)).encode("utf-8")
                    ).hexdigest(),
                }
            )
        return result

    def _remote_urls(self, root: Path, remote: str, *, push: bool = False) -> list[str]:
        args = ["remote", "get-url"]
        if push:
            args.append("--push")
        args.extend(("--all", remote))
        result = self.runner.run(root, *args, check=False)
        if result.returncode != 0:
            raise GitOperationError("Selected remote URL is unavailable")
        return [_decode(line) for line in result.stdout.splitlines() if line]


def _parse_status(output: bytes) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    for entry in output.split(b"\0"):
        if not entry:
            continue
        code = _decode(entry[:2])
        path = _decode(entry[3:]) if len(entry) >= 3 else ""
        records.append(
            {
                "index_status": code[0] if code else " ",
                "worktree_status": code[1] if len(code) > 1 else " ",
                "path": path,
            }
        )
    return records


def _sanitize_remote_url(value: str) -> str:
    if "@" in value and ":" in value and not value.startswith(("https://", "http://", "ssh://")):
        return value.split("@", 1)[1]
    parsed = urlsplit(value)
    if not parsed.scheme or not parsed.netloc:
        return value
    host = parsed.hostname or ""
    if parsed.port is not None:
        host = f"{host}:{parsed.port}"
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))


def _safe_display_remote_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme in {"file", "git", "http", "https", "ssh"} and parsed.netloc:
        return _sanitize_remote_url(value)
    try:
        _validate_remote_url(value)
    except GitOperationError:
        return "unsupported remote URL"
    return _sanitize_remote_url(value)


def _validate_remote_url(value: str) -> None:
    if not value or value.startswith("-") or "\x00" in value or "\n" in value:
        raise GitOperationError("Selected remote URL is invalid")
    if "::" in value or value.startswith("ext::"):
        raise GitOperationError("External Git remote helpers are not supported")
    parsed = urlsplit(value)
    if parsed.scheme:
        if parsed.scheme not in {"file", "git", "http", "https", "ssh"} or not parsed.netloc:
            raise GitOperationError("Selected remote URL scheme is not supported")
        if parsed.password is not None:
            raise GitOperationError("Remote URLs may not contain embedded passwords")
        if parsed.scheme in {"http", "https"} and parsed.username is not None:
            raise GitOperationError("HTTP remote URLs may not contain embedded credentials")
        if parsed.query or parsed.fragment:
            raise GitOperationError("Remote URLs may not contain query or fragment data")
        return
    if ":" in value and not value.startswith(("/", "./", "../")):
        if not re.fullmatch(r"(?:[A-Za-z0-9._-]+@)?[A-Za-z0-9.-]+:.+", value):
            raise GitOperationError("Selected remote URL is not a supported path or SSH remote")


def _decode(value: bytes) -> str:
    return value.decode("utf-8", errors="replace")
