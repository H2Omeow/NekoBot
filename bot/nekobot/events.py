"""Event bus with ring buffer, fan-out to OneBot and admin SSE clients."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable

Listener = Callable[[dict[str, Any]], None]


class EventBus:
    def __init__(self, buffer: int = 500) -> None:
        self.lock = threading.RLock()
        self.listeners: list[Listener] = []
        self.recent: deque[dict[str, Any]] = deque(maxlen=buffer)
        self.drop_count = 0
        self.emit_count = 0

    def subscribe(self, fn: Listener) -> None:
        with self.lock:
            self.listeners.append(fn)

    def unsubscribe(self, fn: Listener) -> None:
        with self.lock:
            if fn in self.listeners:
                self.listeners.remove(fn)

    def emit(self, event: dict[str, Any]) -> None:
        payload = dict(event)
        payload.setdefault("time", int(time.time()))
        with self.lock:
            self.listeners_snapshot = list(self.listeners)
            self.recent.append(payload)
            self.emit_count += 1
        for fn in self.listeners_snapshot:
            try:
                fn(payload)
            except Exception:
                with self.lock:
                    self.drop_count += 1

    def snapshot(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.lock:
            items = list(self.recent)
        return items[-limit:]

    def stats(self) -> dict[str, Any]:
        with self.lock:
            return {
                "listeners": len(self.listeners),
                "buffered": len(self.recent),
                "emitted": self.emit_count,
                "dropped": self.drop_count,
            }
