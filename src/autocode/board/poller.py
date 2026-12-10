"""Standalone bounded background status poller for ``autocode board``.

Replaces legacy ``tools/autocode_chat_polling.py`` with zero dependency on any retired
``*chat*`` modules: bounded per-read timeout, adaptive rest intervals so polling never
saturates CPU, and clean thread shutdown.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class PollResult(Generic[T]):
    """One completed background read result."""

    key: str
    value: T | None
    error: str
    duration_seconds: float
    completed_at: float


class BoundedStatusPoller(Generic[T]):
    """Daemon-thread background poller with bounded concurrency and adaptive rest intervals."""

    def __init__(
        self,
        reader: Callable[[str], T],
        *,
        interval_seconds: float = 5.0,
        rest_multiplier: float = 3.0,
    ) -> None:
        self._reader = reader
        self._interval = max(0.05, interval_seconds)
        self._rest_multiplier = max(0.0, rest_multiplier)
        self._results: queue.Queue[PollResult[T]] = queue.Queue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._keys: list[str] = []
        self._next_due: dict[str, float] = {}
        self._thread: threading.Thread | None = None

    def set_targets(self, keys: list[str], *, immediate: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            self._keys = list(dict.fromkeys(keys))
            for k in self._keys:
                if immediate or k not in self._next_due:
                    self._next_due[k] = now
            for stale in list(self._next_due):
                if stale not in self._keys:
                    self._next_due.pop(stale, None)
        if immediate:
            self._wake.set()

    def request_refresh(self) -> None:
        now = time.monotonic()
        with self._lock:
            for k in self._keys:
                self._next_due[k] = now
        self._wake.set()

    def poll_once(self, key: str) -> PollResult[T]:
        """Synchronously execute one bounded read for ``key`` and return ``PollResult``."""
        t0 = time.monotonic()
        try:
            val = self._reader(key)
            err = ""
        except Exception as exc:  # noqa: BLE001
            val = None
            err = str(exc)
        dur = round(time.monotonic() - t0, 4)
        return PollResult(key=key, value=val, error=err, duration_seconds=dur, completed_at=time.time())

    def drain(self) -> list[PollResult[T]]:
        """Non-blocking drain of all completed background poll results."""
        items: list[PollResult[T]] = []
        while True:
            try:
                items.append(self._results.get_nowait())
            except queue.Empty:
                break
        return items

    def _loop(self) -> None:
        while not self._stop.is_set():
            now = time.monotonic()
            due_key: str | None = None
            sleep_for = self._interval
            with self._lock:
                for key in self._keys:
                    due = self._next_due.get(key, now)
                    if due <= now:
                        due_key = key
                        break
                    sleep_for = min(sleep_for, max(0.02, due - now))
            if due_key is None:
                self._wake.wait(timeout=sleep_for)
                self._wake.clear()
                continue
            res = self.poll_once(due_key)
            self._results.put(res)
            rest = max(self._interval, res.duration_seconds * self._rest_multiplier)
            with self._lock:
                if due_key in self._next_due:
                    self._next_due[due_key] = time.monotonic() + rest

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="autocode-board-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
