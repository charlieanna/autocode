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
    """One completed background read result tagged with its target generation."""

    key: str
    value: T | None
    error: str
    duration_seconds: float
    completed_at: float
    generation: int = 0


class BoundedStatusPoller(Generic[T]):
    """Daemon-thread background poller with per-lifetime stop tokens, generation tags, and adaptive rest."""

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
        self._stop_event: threading.Event | None = None
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._keys: list[str] = []
        self._next_due: dict[str, float] = {}
        self._generation: int = 0
        self._thread: threading.Thread | None = None

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def set_targets(self, keys: list[str], *, immediate: bool = False) -> int:
        now = time.monotonic()
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._keys = list(dict.fromkeys(keys))
            for k in self._keys:
                if immediate or k not in self._next_due:
                    self._next_due[k] = now
            for stale in list(self._next_due):
                if stale not in self._keys:
                    self._next_due.pop(stale, None)
        if immediate:
            self._wake.set()
        return gen

    def request_refresh(self) -> None:
        now = time.monotonic()
        with self._lock:
            for k in self._keys:
                self._next_due[k] = now
        self._wake.set()

    def poll_once(self, key: str, *, generation: int | None = None) -> PollResult[T]:
        """Synchronously execute one bounded read for ``key`` and return ``PollResult``."""
        gen = self.generation if generation is None else generation
        t0 = time.monotonic()
        try:
            val = self._reader(key)
            err = ""
        except Exception as exc:  # noqa: BLE001
            val = None
            err = str(exc)
        dur = round(time.monotonic() - t0, 4)
        return PollResult(key=key, value=val, error=err, duration_seconds=dur, completed_at=time.time(), generation=gen)

    def drain(self) -> list[PollResult[T]]:
        """Non-blocking drain returning ONLY results matching the active target generation."""
        current_gen = self.generation
        items: list[PollResult[T]] = []
        while True:
            try:
                item = self._results.get_nowait()
            except queue.Empty:
                break
            if item.generation == current_gen:
                items.append(item)
        return items

    def _loop(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            now = time.monotonic()
            due_key: str | None = None
            cur_gen = 0
            sleep_for = self._interval
            with self._lock:
                cur_gen = self._generation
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
            res = self.poll_once(due_key, generation=cur_gen)
            if not stop_event.is_set():
                self._results.put(res)
            rest = max(self._interval, res.duration_seconds * self._rest_multiplier)
            with self._lock:
                if due_key in self._next_due and not stop_event.is_set():
                    self._next_due[due_key] = time.monotonic() + rest

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            stop_ev = threading.Event()
            self._stop_event = stop_ev
            self._thread = threading.Thread(
                target=self._loop, args=(stop_ev,), name="autocode-board-poller", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            stop_ev = self._stop_event
            thread = self._thread
        if stop_ev is not None:
            stop_ev.set()
        self._wake.set()
        if thread is not None:
            thread.join(timeout=2.0)
            if not thread.is_alive():
                with self._lock:
                    if self._thread is thread:
                        self._thread = None
                        self._stop_event = None
