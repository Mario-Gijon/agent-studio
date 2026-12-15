"""Origin and local-token checks for mutating browser API operations."""

from __future__ import annotations

import fcntl
import hmac
import os
import secrets
import stat
import tempfile
import threading
from pathlib import Path

ALLOWED_UI_ORIGINS = frozenset(
    {
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:5174",
        "http://localhost:5174",
    }
)


class LocalAuthorizationError(PermissionError):
    """The request did not present local UI origin and authorization."""


def config_home() -> Path:
    return _xdg_directory("XDG_CONFIG_HOME", Path.home() / ".config")


def data_home() -> Path:
    return _xdg_directory("XDG_DATA_HOME", Path.home() / ".local" / "share")


def agent_data_dir() -> Path:
    return data_home() / "agent-studio"


class LocalApiToken:
    """Persist a private, local-only CSRF token separately from Codex credentials."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or config_home() / "agent-studio" / "local-api-token"
        self._thread_lock = threading.Lock()

    def get_or_create(self) -> str:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock_path = self.path.with_name(".local-api-token.lock")
            lock_fd = os.open(
                lock_path,
                os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
        except OSError as exc:
            raise LocalAuthorizationError("Local API authorization is unavailable") from exc

        try:
            with self._thread_lock:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                try:
                    token_fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                except FileNotFoundError:
                    token_fd = -1
                if token_fd >= 0:
                    try:
                        info = os.fstat(token_fd)
                        if (
                            not stat.S_ISREG(info.st_mode)
                            or info.st_mode & 0o077
                            or info.st_uid != os.getuid()
                            or info.st_size > 129
                        ):
                            raise LocalAuthorizationError("Local API token file is invalid")
                        token = os.read(token_fd, 130).decode("ascii").strip()
                    finally:
                        os.close(token_fd)
                    if len(token) < 40 or len(token) > 128:
                        raise LocalAuthorizationError("Local API token file is invalid")
                    return token
                token = secrets.token_urlsafe(48)
                fd, temp_path = tempfile.mkstemp(prefix=".local-api-token.", dir=self.path.parent)
                try:
                    os.fchmod(fd, 0o600)
                    with os.fdopen(fd, "w", encoding="ascii") as stream:
                        stream.write(token + "\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temp_path, self.path)
                    directory_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                except OSError:
                    try:
                        os.unlink(temp_path)
                    except FileNotFoundError:
                        pass
                    raise
                return token
        except OSError as exc:
            raise LocalAuthorizationError("Local API authorization is unavailable") from exc
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)

    def verify(self, candidate: str | None) -> bool:
        if not isinstance(candidate, str):
            return False
        try:
            expected = self.get_or_create()
        except LocalAuthorizationError:
            return False
        return hmac.compare_digest(candidate, expected)


def origin_is_allowed(origin: str | None, fetch_site: str | None = None) -> bool:
    return origin in ALLOWED_UI_ORIGINS and fetch_site not in {"cross-site", "none"}


def _xdg_directory(variable: str, fallback: Path) -> Path:
    configured = os.environ.get(variable)
    if configured:
        path = Path(configured).expanduser()
        if path.is_absolute():
            return path
    return fallback.expanduser()
