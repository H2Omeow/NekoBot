"""NekoBot runtime: wire store, event bus, OneBot servers and admin console."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from . import __version__
from .act import MockAct
from .actions import ActionContext
from .admin import AdminServer, LogRing
from .config import Config
from .demo import seed
from .events import EventBus
from .onebot_http import OneBotHttpServer
from .onebot_ws import ReverseWsClient, OneBotWsServer
from .store import Store
from .protocols.onebot12 import Ob12WsServer, OneBot12Http
from .protocols.satori import SatoriServer
from .protocols.webhook import WebhookNotifier
from .watcher_ingest import WatcherIngest

log = logging.getLogger("nekobot")


class NekoBot:
    def __init__(self, config_path: str | None = None, demo: bool = False, overrides: dict[str, Any] | None = None) -> None:
        self.config = Config.load(config_path)
        self.demo = demo
        if overrides:
            for section, values in overrides.items():
                self.config.data.setdefault(section, {}).update(values)
        level = str(self.config.logging.get("level") or "info").upper()
        self.log_ring = LogRing(int(self.config.logging.get("buffer") or 800))
        self.log_ring.setLevel(logging.DEBUG)
        root = logging.getLogger()
        root.setLevel(getattr(logging, level, logging.INFO))
        if not any(isinstance(h, LogRing) for h in root.handlers):
            root.addHandler(self.log_ring)
        if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, LogRing) for h in root.handlers):
            stream = logging.StreamHandler()
            stream.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))
            root.addHandler(stream)

        self.store = Store(int(self.config.bot.get("user_id") or 0), str(self.config.bot.get("nickname") or "NekoBot"))
        self.bus = EventBus(int(self.config.logging.get("buffer") or 500))
        mode = str(self.config.bot.get("mode") or "mock")
        if mode == "ui":
            try:
                from .act_real import AtSpiAct

                self.act = AtSpiAct(self.store, dict(self.config.bot.get("ui") or {}))
                log.info("action backend: AT-SPI UI (real QQ client)")
            except Exception as exc:  # pragma: no cover - depends on desktop
                log.warning("UI backend unavailable (%s); falling back to mock", exc)
                self.act = MockAct(self.store, post_format=str(self.config.onebot.get("post_format") or "array"), report_self=bool(self.config.onebot.get("report_self_message")))
        else:
            self.act = MockAct(self.store, post_format=str(self.config.onebot.get("post_format") or "array"), report_self=bool(self.config.onebot.get("report_self_message")))
        self.ctx = ActionContext(self.store, self.act, self.bus, dict(self.config.onebot))

        # store emits message events -> bus -> WS clients / admin SSE
        self.store.subscribe(self.bus.emit)

        self.reverse_clients: list[ReverseWsClient] = []
        self.ob12_ws: Ob12WsServer | None = None
        self.ob12_http: OneBot12Http | None = None
        self.satori: SatoriServer | None = None
        self.webhook: WebhookNotifier | None = None
        static_dir = Path(__file__).parent / "admin" / "static"
        self.http_server = OneBotHttpServer(
            self.ctx,
            {
                "host": str(self.config.onebot.get("http_host") or "127.0.0.1"),
                "port": 0 if self.config.onebot.get("http_port") is None else int(self.config.onebot.get("http_port")),
                "access_token": str(self.config.onebot.get("access_token") or ""),
            },
        )
        self.ws_server = OneBotWsServer(
            self.ctx,
            self.bus,
            {
                "host": str(self.config.onebot.get("ws_host") or "127.0.0.1"),
                "port": 0 if self.config.onebot.get("ws_port") is None else int(self.config.onebot.get("ws_port")),
                "access_token": str(self.config.onebot.get("access_token") or ""),
            },
        )
        self.admin_server = AdminServer(
            self.ctx,
            self.bus,
            {
                "host": str(self.config.admin.get("host") or "127.0.0.1"),
                "port": 0 if self.config.admin.get("port") is None else int(self.config.admin.get("port")),
                "password": str(self.config.admin.get("password") or ""),
            },
            static_dir,
            self.log_ring,
            extra={
                "version": __version__,
                "config_path": str(self.config.path) if self.config.path else "",
                "app_config": self.config,
                "backend": lambda: None,
            },
        )
        # admin builds status from extra; wire live parts lazily
        self.admin_server.extra = {
            "version": __version__,
            "config_path": str(self.config.path) if self.config.path else "",
            "backend": self.backend_status(),
            "onebot": self.onebot_status(),
            "protocols": self.protocol_status(),
        }
        self.ingest: WatcherIngest | None = None
        self.heartbeat_thread: threading.Thread | None = None
        self.stop_event = threading.Event()

    # ------------------------------------------------------------------ status
    def backend_status(self) -> dict[str, Any]:
        health = self.act.health()
        health.update({"mode": self.config.bot.get("mode", "mock")})
        return health

    def onebot_status(self) -> dict[str, Any]:
        return {
            "http_port": self.http_server.port,
            "ws_port": self.ws_server.port,
            "http_requests": self.http_server.request_count,
            "ws_connections": self.ws_server.connections(),
            "access_token": bool(self.config.onebot.get("access_token")),
        }

    def protocol_status(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = [
            {
                "name": "onebot11",
                "enabled": True,
                "http_port": self.http_server.port,
                "ws_port": self.ws_server.port,
                "connections": self.ws_server.connections(),
            }
        ]
        proto = self.config.protocols
        ob12 = proto.get("onebot12") or {}
        items.append(
            {
                "name": "onebot12",
                "enabled": bool(ob12.get("enabled")),
                "ws_port": self.ob12_ws.port if self.ob12_ws else 0,
                "http_port": self.ob12_http.port if self.ob12_http else 0,
                "connections": self.ob12_ws.connections() if self.ob12_ws else 0,
            }
        )
        sat = proto.get("satori") or {}
        items.append(
            {
                "name": "satori",
                "enabled": bool(sat.get("enabled")),
                "ws_port": self.satori.port if self.satori else 0,
                "http_port": self.satori.http_api_port if self.satori else 0,
                "connections": self.satori.connections() if self.satori else 0,
            }
        )
        hook = proto.get("webhook") or {}
        items.append(
            {
                "name": "webhook",
                "enabled": bool(hook.get("enabled")),
                "urls": len(hook.get("urls") or []),
                "stats": self.webhook.stats() if self.webhook else {},
            }
        )
        return items

    def _refresh_admin(self) -> None:
        self.admin_server.extra["backend"] = self.backend_status()
        self.admin_server.extra["onebot"] = self.onebot_status()
        self.admin_server.extra["protocols"] = self.protocol_status()

    # ------------------------------------------------------------------- start
    def start(self) -> "NekoBot":
        if self.demo or self.config.bot.get("mode") == "mock":
            if not self.store.groups_list() and not self.store.friends_list():
                seed(self.store)
                log.info("demo data seeded (%d groups, %d friends)", len(self.store.groups_list()), len(self.store.friends_list()))
        self.http_server.start()
        self.ws_server.start()
        if bool(self.config.admin.get("enabled", True)):
            self.admin_server.start()
        proto = self.config.protocols
        ob12 = proto.get("onebot12") or {}
        if ob12.get("enabled"):
            self.ob12_ws = Ob12WsServer(self.ctx, self.bus, dict(ob12)).start()
            self.ob12_http = OneBot12Http(self.ctx, dict(ob12)).start()
            log.info("onebot v12 listening ws=%s http=%s", self.ob12_ws.port, self.ob12_http.port)
        sat = proto.get("satori") or {}
        if sat.get("enabled"):
            self.satori = SatoriServer(self.ctx, self.bus, dict(sat)).start()
            log.info("satori listening ws=%s http=%s", self.satori.port, self.satori.http_api_port)
        hook = proto.get("webhook") or {}
        if hook.get("enabled"):
            self.webhook = WebhookNotifier(self.ctx, self.bus, dict(hook)).start()
            log.info("webhook enabled: %d url(s)", len(hook.get("urls") or []))
        for url in self.config.onebot.get("reverse_ws_urls") or []:
            client = ReverseWsClient(
                str(url),
                str(self.config.onebot.get("access_token") or ""),
                self.bus,
                self.ctx,
                list(self.config.onebot.get("private_whitelist") or []),
            ).start()
            self.reverse_clients.append(client)
            log.info("reverse ws client -> %s", url)
        watcher = str(self.config.watcher.get("jsonl") or "")
        if watcher:
            self.ingest = WatcherIngest(watcher, self.store, float(self.config.watcher.get("poll_seconds") or 1.0)).start()
            log.info("watching for events: %s", watcher)
        self.heartbeat_thread = threading.Thread(target=self._heartbeat_loop, name="heartbeat", daemon=True)
        self.heartbeat_thread.start()
        self._refresh_admin()
        self.bus.emit(
            {
                "post_type": "meta_event",
                "meta_event_type": "lifecycle",
                "sub_type": "connect",
                "self_id": self.store.self_id,
                "time": int(time.time()),
            }
        )
        log.info(
            "NekoBot %s started: onebot http=%s ws=%s admin=%s backend=%s",
            __version__,
            self.http_server.port,
            self.ws_server.port,
            self.admin_server.port if self.admin_server.httpd else "off",
            self.act.name,
        )
        return self

    def run_forever(self) -> None:
        self.start()
        try:
            while not self.stop_event.wait(0.5):
                self._refresh_admin()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self) -> None:
        for client in getattr(self, "reverse_clients", []):
            client.stop()
        self.stop_event.set()
        if self.ingest:
            self.ingest.stop()
        self.http_server.stop()
        self.ws_server.stop()
        if self.ob12_ws:
            self.ob12_ws.stop()
        if self.ob12_http:
            self.ob12_http.stop()
        if self.satori:
            self.satori.stop()
        if self.webhook:
            self.webhook.stop()
        self.admin_server.stop()

    # -------------------------------------------------------------- heartbeat
    def _heartbeat_loop(self) -> None:
        interval = max(1.0, float(self.config.onebot.get("heartbeat_interval") or 5.0))
        while not self.stop_event.wait(interval):
            status = {"online": bool(self.store.self_id), "good": True}
            self.bus.emit(
                {
                    "post_type": "meta_event",
                    "meta_event_type": "heartbeat",
                    "status": status,
                    "interval": int(interval * 1000),
                    "self_id": self.store.self_id,
                    "time": int(time.time()),
                }
            )
