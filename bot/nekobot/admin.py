"""NekoBot web admin console (stdlib HTTP + SSE)."""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .actions import REGISTRY, ActionContext, ActionError


class LogRing(logging.Handler):
    def __init__(self, capacity: int = 800) -> None:
        super().__init__()
        self.items: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._ring_lock = threading.Lock()
        self.counter = 0
        self.formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.formatter.format(record)
        except Exception:
            line = str(record.msg)
        with self._ring_lock:
            self.counter += 1
            self.items.append(
                {
                    "seq": self.counter,
                    "time": int(record.created),
                    "level": record.levelname,
                    "logger": record.name,
                    "msg": record.getMessage(),
                    "line": line,
                }
            )

    def since(self, seq: int) -> list[dict[str, Any]]:
        with self._ring_lock:
            return [i for i in self.items if i["seq"] > seq]


class AdminServer:
    def __init__(self, ctx: ActionContext, bus, config: dict[str, Any], static_dir: Path, logs: LogRing, extra: dict[str, Any] | None = None) -> None:
        self.ctx = ctx
        self.bus = bus
        self.config = config
        self.static_dir = static_dir
        self.logs = logs
        self.extra = extra or {}
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.sessions: set[str] = set()
        self.password = str(config.get("password") or "")
        self.started = time.time()
        self.app_config = extra.get("app_config") if isinstance(extra, dict) else None

    # ------------------------------------------------------------------ auth
    def _authed(self, handler: BaseHTTPRequestHandler) -> bool:
        if not self.password:
            return True
        cookie = handler.headers.get("Cookie", "")
        token = ""
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "nekobot_admin":
                token = v
        return token in self.sessions

    # -------------------------------------------------------------- lifecycle
    def start(self) -> "AdminServer":
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                pass

            # ------------------------------------------------------- helpers
            def _json(self, obj: Any, code: int = 200, headers: dict[str, str] | None = None) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    obj = json.loads(raw.decode("utf-8") or "{}")
                    return obj if isinstance(obj, dict) else {}
                except json.JSONDecodeError:
                    return {}

            def _sse_start(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()

            def _sse(self, event: str, data: Any) -> bool:
                payload = json.dumps(data, ensure_ascii=False)
                try:
                    self.wfile.write(f"event: {event}\ndata: {payload}\n\n".encode())
                    self.wfile.flush()
                    return True
                except (BrokenPipeError, ConnectionError):
                    return False

            # ---------------------------------------------------------- routes
            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)
                if path.startswith("/static/"):
                    name = path[len("/static/") :]
                    target = (owner.static_dir / name).resolve()
                    if owner.static_dir.resolve() not in target.parents or not target.is_file():
                        self._json({"error": "not found"}, 404)
                        return
                    data = target.read_bytes()
                    self.send_response(200)
                    ctype = "text/html; charset=utf-8" if target.suffix == ".html" else (
                        "text/javascript; charset=utf-8" if target.suffix == ".js" else "text/css; charset=utf-8"
                    )
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if path in ("/", "/index.html"):
                    data = (owner.static_dir / "index.html").read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if path == "/api/login" and not owner.password:
                    self._json({"ok": True, "autologin": True})
                    return
                if not owner._authed(self):
                    self._json({"error": "unauthorized"}, 401)
                    return
                if path == "/api/status":
                    self._json(owner.status())
                    return
                if path == "/api/config":
                    self._json(owner.masked_config())
                    return
                if path == "/api/actions":
                    self._json({"actions": REGISTRY.list()})
                    return
                if path == "/api/events":
                    since = int((query.get("since") or ["0"])[0])
                    self._json({"events": owner.events_since(since), "now": time.time()})
                    return
                if path == "/api/logs":
                    since = int((query.get("since") or ["0"])[0])
                    self._json({"logs": owner.logs.since(since)})
                    return
                if path == "/api/events/stream":
                    self._events_stream()
                    return
                if path == "/api/logs/stream":
                    self._logs_stream()
                    return
                self._json({"error": "not found"}, 404)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                if path == "/api/logout":
                    owner.sessions.clear()
                    self._json({"ok": True}, headers={"Set-Cookie": "nekobot_admin=; Max-Age=0; Path=/; HttpOnly"})
                    return
                if path == "/api/login":
                    password = str(self._body().get("password") or "")
                    if not owner.password:
                        self._json({"ok": True, "autologin": True})
                        return
                    if password != owner.password:
                        self._json({"ok": False, "error": "bad password"}, 403)
                        return
                    token = secrets.token_urlsafe(24)
                    owner.sessions.add(token)
                    self._json({"ok": True}, headers={"Set-Cookie": f"nekobot_admin={token}; HttpOnly; Path=/; SameSite=Strict"})
                    return
                if not owner._authed(self):
                    self._json({"error": "unauthorized"}, 401)
                    return
                if path == "/api/console":
                    body = self._body()
                    action = str(body.get("action") or "")
                    params = body.get("params") or {}
                    self._json(owner.run_console(action, params if isinstance(params, dict) else {}))
                    return
                if path == "/api/demo/send":
                    body = self._body()
                    self._json(owner.demo_send(body))
                    return
                if path == "/api/config":
                    self._json(owner.save_config(self._body()))
                    return
                self._json({"error": "not found"}, 404)

            def do_PUT(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path == "/api/config":
                    if not owner._authed(self):
                        self._json({"error": "unauthorized"}, 401)
                        return
                    self._json(owner.save_config(self._body()))
                    return
                self._json({"error": "not found"}, 404)

            # ----------------------------------------------------------- SSE
            def _events_stream(self) -> None:
                self._sse_start()
                last = 0
                try:
                    while True:
                        events = owner.events_since(last)
                        for ev in events:
                            last = max(last, int(ev.get("_seq") or last))
                            if not self._sse("event", ev):
                                return
                        if not self._sse("ping", {"time": int(time.time())}):
                            return
                        time.sleep(0.8)
                except Exception:
                    return

            def _logs_stream(self) -> None:
                self._sse_start()
                last = 0
                try:
                    while True:
                        for line in owner.logs.since(last):
                            last = line["seq"]
                            if not self._sse("log", line):
                                return
                        time.sleep(0.8)
                except Exception:
                    return

        self.httpd = ThreadingHTTPServer((self.config["host"], int(self.config["port"])), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="admin", daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.httpd = None

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1]) if self.httpd else 0

    # -------------------------------------------------------------- payloads
    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "version": self.extra.get("version", ""),
            "backend": self.extra.get("backend", {}),
            "store": self.ctx.store.stats(),
            "bus": self.bus.stats(),
            "onebot": self.extra.get("onebot", {}),
            "protocols": self.extra.get("protocols", []),
            "admin": {"uptime": int(time.time() - self.started), "authed": True},
        }

    def masked_config(self) -> dict[str, Any]:
        base = self.app_config.data if self.app_config is not None else self.config
        cfg = json.loads(json.dumps(base, ensure_ascii=False))
        if cfg.get("access_token"):
            cfg["access_token"] = "******"
        if cfg.get("password"):
            cfg["password"] = "******"
        protocols = cfg.get("protocols")
        if isinstance(protocols, dict):
            for sub in protocols.values():
                if isinstance(sub, dict):
                    for field in ("access_token", "token", "secret"):
                        if sub.get(field):
                            sub[field] = "******"
        return cfg

    def events_since(self, since: int) -> list[dict[str, Any]]:
        items = self.bus.snapshot(limit=200)
        out = []
        for idx, ev in enumerate(items):
            item = dict(ev)
            item["_seq"] = idx + 1
            if idx + 1 > since:
                out.append(item)
        return out

    def run_console(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            data = REGISTRY.execute(action, params, self.ctx)
            return {"status": "ok", "retcode": 0, "data": data}
        except ActionError as exc:
            return {"status": "failed", "retcode": exc.retcode, "message": str(exc)}
        except Exception as exc:  # pragma: no cover
            return {"status": "failed", "retcode": 1500, "message": str(exc)}

    def demo_send(self, body: dict[str, Any]) -> dict[str, Any]:
        from . import cq
        from .models import Message, User

        text = str(body.get("text") or "hello from admin demo")
        chat_type = str(body.get("chat_type") or "group")
        chat_id = int(body.get("chat_id") or 0)
        sender_id = int(body.get("sender_id") or 10001)
        msg = Message(
            message_id=self.ctx.store.next_id(),
            chat_type=chat_type,
            chat_id=chat_id,
            sender=User(sender_id, str(body.get("nickname") or "测试群友")),
            time=int(time.time()),
            segments=[{"type": "text", "data": {"text": text}}],
            raw_message=cq.to_cq([{"type": "text", "data": {"text": text}}]),
        )
        self.ctx.store.add_message(msg)
        return {"status": "ok", "data": {"message_id": msg.message_id}}

    def save_config(self, body: dict[str, Any]) -> dict[str, Any]:
        allowed = {"onebot", "admin", "bot", "watcher", "logging", "protocols"}
        changed = {}
        for key in allowed:
            if key in body and isinstance(body[key], dict):
                if key == "onebot" and body[key].get("access_token") == "******":
                    continue
                if key == "admin" and body[key].get("password") == "******":
                    continue
                if key == "protocols":
                    for sub in body[key].values():
                        if isinstance(sub, dict):
                            for field in ("access_token", "token", "secret"):
                                if sub.get(field) == "******":
                                    sub.pop(field, None)
                target = self.app_config.data if self.app_config is not None else self.config
                target.setdefault(key, {}).update(body[key])
                changed[key] = True
        target = self.app_config.data if self.app_config is not None else self.config
        path = str(self.app_config.path) if self.app_config is not None and self.app_config.path else self.extra.get("config_path")
        if path:
            Path(path).write_text(json.dumps(target, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return {"ok": True, "changed": sorted(changed), "note": "some changes require restart"}
