"""Generic webhook adapter: POST every (filtered) event to configured URLs."""

from __future__ import annotations

import hashlib
import hmac
import json
import queue
import threading
import time
import urllib.request
from typing import Any

from ..actions import ActionContext
from ..events import EventBus


class WebhookNotifier:
    def __init__(self, ctx: ActionContext, bus: EventBus, config: dict[str, Any]) -> None:
        self.ctx = ctx
        self.bus = bus
        self.config = config
        self.urls = [str(u) for u in (config.get("urls") or []) if str(u).strip()]
        self.secret = str(config.get("secret") or "")
        self.event_types = [str(t) for t in (config.get("event_types") or ["message", "notice", "meta_event"])]
        self.timeout = float(config.get("timeout") or 5.0)
        self.retries = int(config.get("retries") or 2)
        self.queue: "queue.Queue[tuple[dict[str, Any], int]]" = queue.Queue(maxsize=2000)
        self.thread: threading.Thread | None = None
        self._alive = True
        self.delivered = 0
        self.failed = 0
        self.bus.subscribe(self._on_event)

    def start(self) -> "WebhookNotifier":
        if self.urls:
            self.thread = threading.Thread(target=self._worker, name="webhook", daemon=True)
            self.thread.start()
        return self

    def _on_event(self, event: dict[str, Any]) -> None:
        post = str(event.get("post_type") or "")
        if post not in self.event_types:
            return
        try:
            self.queue.put_nowait((event, 0))
        except queue.Full:
            self.failed += 1

    def _worker(self) -> None:
        while self._alive:
            try:
                event, attempts = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            payload = json.dumps({"event": event}, ensure_ascii=False).encode()
            ok_any = False
            for url in self.urls:
                try:
                    self._post(url, payload, post=post_of(event))
                    ok_any = True
                except Exception:
                    pass
            if ok_any:
                self.delivered += 1
            else:
                if attempts < self.retries:
                    time.sleep(min(2.0, 0.2 * (attempts + 1)))
                    try:
                        self.queue.put_nowait((event, attempts + 1))
                    except queue.Full:
                        self.failed += 1
                else:
                    self.failed += 1

    def _post(self, url: str, payload: bytes, post: str) -> None:
        headers = {"Content-Type": "application/json", "X-NekoBot-Event": post}
        if self.secret:
            sig = hmac.new(self.secret.encode(), payload, hashlib.sha256).hexdigest()
            headers["X-NekoBot-Signature"] = f"sha256={sig}"
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
            resp.read()

    def stats(self) -> dict[str, Any]:
        return {"urls": len(self.urls), "queued": self.queue.qsize(), "delivered": self.delivered, "failed": self.failed}

    def stop(self) -> None:
        self._alive = False
        try:
            self.bus.unsubscribe(self._on_event)
        except Exception:
            pass


def post_of(event: dict[str, Any]) -> str:
    return str(event.get("post_type") or "")
