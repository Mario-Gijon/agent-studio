"""Bounded event streams that invalidate visibly instead of dropping events."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable

from agent_studio.codex.rpc import JsonRpcNotification


class EventStreamInvalidatedError(RuntimeError):
    """The stream lost continuity and needs a state reconciliation."""


class BoundedEventStream:
    def __init__(
        self,
        *,
        maxsize: int = 256,
        name: str = "event stream",
        on_overflow: Callable[[], None] | None = None,
    ) -> None:
        if maxsize < 1:
            raise ValueError("event stream maxsize must be positive")
        self.maxsize = maxsize
        self.name = name
        self._on_overflow = on_overflow
        self._events: deque[JsonRpcNotification] = deque()
        self._ready = asyncio.Event()
        self.invalid_reason: str | None = None
        self.closed = False

    @property
    def continuity_valid(self) -> bool:
        return self.invalid_reason is None and not self.closed

    @property
    def queued_count(self) -> int:
        return len(self._events)

    def publish(self, event: JsonRpcNotification) -> bool:
        if not self.continuity_valid:
            return False
        if len(self._events) >= self.maxsize:
            self.invalidate(f"{self.name} overflowed; reconcile state before continuing")
            if self._on_overflow is not None:
                self._on_overflow()
            return False
        self._events.append(event)
        self._ready.set()
        return True

    def invalidate(self, reason: str) -> None:
        if self.invalid_reason is None:
            self.invalid_reason = reason
            self._events.clear()
        self._ready.set()

    def close(self, reason: str = "event stream closed") -> None:
        self.closed = True
        self._events.clear()
        self.invalid_reason = self.invalid_reason or reason
        self._ready.set()

    def reset_after_reconciliation(self) -> None:
        self._events.clear()
        self.invalid_reason = None
        self.closed = False
        self._ready.clear()

    async def next_event(self, *, timeout: float | None = None) -> JsonRpcNotification:
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            if self.invalid_reason is not None:
                raise EventStreamInvalidatedError(self.invalid_reason)
            if self.closed:
                raise EventStreamInvalidatedError(f"{self.name} is closed")
            if self._events:
                event = self._events.popleft()
                if not self._events:
                    self._ready.clear()
                return event

            self._ready.clear()
            if self._events:
                continue
            wait_timeout = None if deadline is None else deadline - loop.time()
            if wait_timeout is not None and wait_timeout <= 0:
                raise TimeoutError(f"Timed out waiting for {self.name}")
            try:
                await asyncio.wait_for(self._ready.wait(), wait_timeout)
            except TimeoutError as exc:
                raise TimeoutError(f"Timed out waiting for {self.name}") from exc
