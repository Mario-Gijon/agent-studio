"""Bounded deterministic helpers reusable by supervised agent workflows."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any


class CheckExecutionError(RuntimeError):
    """A proposed project check is not authorized or exceeded its bounds."""


@dataclass(frozen=True)
class AuthorizedCheck:
    command_id: str
    argv: tuple[str, ...]
    cwd: str
    timeout_seconds: int
    required: bool
    workspace: str
    authorization_token: str


_AUTHORIZATION_KEY = secrets.token_bytes(32)


def authorize_check(
    *,
    workspace: Path,
    command_id: str,
    argv: tuple[str, ...],
    cwd: str,
    timeout_seconds: int,
    approved_commands: frozenset[tuple[str, ...]],
    required: bool = True,
) -> AuthorizedCheck:
    """Create an executable check only after exact external authorization."""
    if (
        not isinstance(argv, tuple)
        or not argv
        or len(argv) > 64
        or any(
            not isinstance(item, str)
            or len(item) > 4096
            or "\x00" in item
            for item in argv
        )
        or sum(len(item.encode("utf-8", errors="surrogatepass")) for item in argv) > 32768
        or not argv[0]
        or argv not in approved_commands
    ):
        raise CheckExecutionError("Command is not explicitly authorized")
    normalized_cwd = PurePosixPath(cwd) if isinstance(cwd, str) else PurePosixPath("/")
    if (
        not isinstance(cwd, str)
        or not cwd
        or len(cwd) > 4096
        or Path(cwd).is_absolute()
        or "\\" in cwd
        or any(part in {"", ".."} for part in cwd.split("/") if cwd != ".")
        or (cwd != "." and str(normalized_cwd) != cwd)
    ):
        raise CheckExecutionError("Command working directory must be workspace-relative")
    if (
        not isinstance(timeout_seconds, int)
        or isinstance(timeout_seconds, bool)
        or timeout_seconds < 1
        or timeout_seconds > 600
    ):
        raise CheckExecutionError("Command timeout is outside the supported bound")
    if not isinstance(required, bool):
        raise CheckExecutionError("Command requirement flag is invalid")
    root = workspace.resolve(strict=True)
    candidate = (root / cwd).resolve(strict=True)
    if not candidate.is_dir():
        raise CheckExecutionError("Command working directory is invalid")
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise CheckExecutionError("Command working directory escapes its workspace") from exc
    if not isinstance(command_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", command_id
    ):
        raise CheckExecutionError("Command id is invalid")
    canonical = {
        "command_id": command_id,
        "argv": list(argv),
        "cwd": str(candidate),
        "timeout_seconds": timeout_seconds,
        "required": required,
        "workspace": str(root),
    }
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    token = hmac.new(_AUTHORIZATION_KEY, payload, hashlib.sha256).hexdigest()
    return AuthorizedCheck(
        command_id,
        argv,
        str(candidate),
        timeout_seconds,
        required,
        str(root),
        token,
    )


def run_authorized_check(
    check: AuthorizedCheck, *, output_limit: int = 64 * 1024
) -> dict[str, Any]:
    """Run exact authorized argv without a shell and return bounded sanitized evidence."""
    if (
        not isinstance(output_limit, int)
        or isinstance(output_limit, bool)
        or output_limit < 1024
        or output_limit > 1024 * 1024
    ):
        raise CheckExecutionError("Output limit is outside the supported bound")
    canonical = {
        "command_id": check.command_id,
        "argv": list(check.argv),
        "cwd": check.cwd,
        "timeout_seconds": check.timeout_seconds,
        "required": check.required,
        "workspace": check.workspace,
    }
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    expected_token = hmac.new(_AUTHORIZATION_KEY, payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(check.authorization_token, expected_token):
        raise CheckExecutionError("Command authorization is invalid")
    workspace = Path(check.workspace).resolve(strict=True)
    cwd = Path(check.cwd).resolve(strict=True)
    if cwd != Path(check.cwd) or workspace != Path(check.workspace):
        raise CheckExecutionError("Command paths changed after authorization")
    try:
        cwd.relative_to(workspace)
    except ValueError as exc:
        raise CheckExecutionError("Command working directory escaped its workspace") from exc
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT"}
    }
    environment["GIT_TERMINAL_PROMPT"] = "0"
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            list(check.argv),
            cwd=check.cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as exc:
        raise CheckExecutionError("Authorized command could not be started") from exc
    stdout_buffer = bytearray()
    stderr_buffer = bytearray()
    stdout_count = [0]
    stderr_count = [0]
    stdout_hash = [hashlib.sha256()]
    stderr_hash = [hashlib.sha256()]
    assert process.stdout is not None and process.stderr is not None
    readers = [
        threading.Thread(
            target=_drain,
            args=(process.stdout, stdout_buffer, stdout_count, stdout_hash, output_limit),
            daemon=True,
        ),
        threading.Thread(
            target=_drain,
            args=(process.stderr, stderr_buffer, stderr_count, stderr_hash, output_limit),
            daemon=True,
        ),
    ]
    for reader in readers:
        reader.start()
    try:
        returncode = process.wait(timeout=check.timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
            process.wait()
        for reader in readers:
            reader.join(timeout=1)
        _close_descendants_if_needed(process, readers)
        raise CheckExecutionError("Authorized command timed out") from exc
    _close_descendants_if_needed(process, readers)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    return {
        "command_id": check.command_id,
        "exit_code": returncode,
        "duration_ms": elapsed_ms,
        "stdout_bytes": stdout_count[0],
        "stderr_bytes": stderr_count[0],
        "stdout_sha256": stdout_hash[0].hexdigest(),
        "stderr_sha256": stderr_hash[0].hexdigest(),
        "truncated": stdout_count[0] > len(stdout_buffer) or stderr_count[0] > len(stderr_buffer),
        "required": check.required,
    }


def check_deliverables(workspace: Path, expected_paths: tuple[str, ...]) -> dict[str, Any]:
    """Check authorized deliverable paths without following symlinks."""
    root = workspace.resolve(strict=True)
    present: list[str] = []
    missing: list[str] = []
    for relative in expected_paths:
        relative_path = PurePosixPath(relative)
        if (
            not relative
            or relative_path.is_absolute()
            or "\\" in relative
            or "\x00" in relative
            or any(part in {"", ".", ".."} for part in relative.split("/"))
            or any(part in {".", ".."} for part in relative_path.parts)
        ):
            missing.append(relative)
            continue
        candidate = root / relative
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
            current = root
            has_symlink = False
            for part in relative_path.parts:
                current = current / part
                has_symlink = has_symlink or current.is_symlink()
            if has_symlink or not resolved.is_file():
                missing.append(relative)
            else:
                present.append(relative)
        except (OSError, ValueError):
            missing.append(relative)
    return {"present": present, "missing": missing, "complete": not missing}


def _drain(
    stream: Any,
    buffer: bytearray,
    total: list[int],
    digest: list[Any],
    limit: int,
) -> None:
    while chunk := stream.read(64 * 1024):
        total[0] += len(chunk)
        digest[0].update(chunk)
        remaining = limit - len(buffer)
        if remaining > 0:
            buffer.extend(chunk[:remaining])


def _close_descendants_if_needed(
    process: subprocess.Popen[bytes], readers: list[threading.Thread]
) -> None:
    for reader in readers:
        reader.join(timeout=1)
    if not any(reader.is_alive() for reader in readers):
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except OSError:
            pass
        for reader in readers:
            reader.join(timeout=1)
        if not any(reader.is_alive() for reader in readers):
            return
    raise CheckExecutionError("Authorized command left a process holding its output stream")
