"""Small atomic JSON storage for local, non-secret Agent Studio state."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import tempfile
import threading
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")
MAX_STORE_BYTES = 64 * 1024 * 1024


class StorageError(RuntimeError):
    """Local persistence failed without exposing filesystem contents."""


class CorruptStateError(StorageError):
    """A stored document does not match its versioned schema."""


class AtomicJsonStore:
    """Serialize concurrent updates and atomically replace one versioned JSON file."""

    def __init__(
        self,
        path: Path,
        *,
        default_factory: Callable[[], T],
        validator: Callable[[Any], T],
    ) -> None:
        self.path = path
        self.default_factory = default_factory
        self.validator = validator
        self._thread_lock = threading.RLock()

    def read(self) -> T:
        with self._locked():
            if not self.path.exists():
                value = self.validator(self.default_factory())
                self._write_locked(value)
                return value
            return self._read_locked()

    def replace(self, value: T) -> T:
        validated = self.validator(value)
        with self._locked():
            self._write_locked(validated)
        return validated

    def update(self, mutate: Callable[[T], T]) -> T:
        with self._locked():
            if self.path.exists():
                current = self._read_locked()
            else:
                current = self.validator(self.default_factory())
            updated = self.validator(mutate(current))
            self._write_locked(updated)
            return updated

    @contextmanager
    def _locked(self):
        lock_fd: int | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock_path = self.path.with_name(f".{self.path.name}.lock")
            lock_fd = os.open(
                lock_path,
                os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
        except OSError as exc:
            raise StorageError("Unable to lock local Agent Studio storage") from exc
        with self._thread_lock:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            except OSError as exc:
                os.close(lock_fd)
                raise StorageError("Unable to lock local Agent Studio storage") from exc
            try:
                yield
            finally:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                os.close(lock_fd)

    def _read_locked(self) -> T:
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_STORE_BYTES:
                    raise OSError("stored state is not a regular file")
                with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as stream:
                    raw = stream.read(MAX_STORE_BYTES + 1)
                if len(raw.encode("utf-8")) > MAX_STORE_BYTES:
                    raise OSError("stored state exceeds size limit")
            finally:
                os.close(fd)
            value = json.loads(raw, object_pairs_hook=_unique_object)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise CorruptStateError("Stored Agent Studio state is unreadable") from exc
        try:
            return self.validator(value)
        except (TypeError, ValueError, KeyError) as exc:
            raise CorruptStateError("Stored Agent Studio state failed schema validation") from exc

    def _write_locked(self, value: Any) -> None:
        payload = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(payload) > MAX_STORE_BYTES:
            raise StorageError("Local Agent Studio state exceeds the supported size limit")
        fd = -1
        temp_path: str | None = None
        try:
            fd, temp_path = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb", closefd=True) as stream:
                fd = -1
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, self.path)
            temp_path = None
            directory_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError as exc:
            raise StorageError("Unable to write local Agent Studio state") from exc
        finally:
            if fd >= 0:
                os.close(fd)
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except FileNotFoundError:
                    pass


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key in stored JSON")
        result[key] = value
    return result
