"""OneBot v11 HTTP API server (stdlib only)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .actions import REGISTRY, ActionContext, ActionError


def ok(data: Any, echo: Any = None) -> dict[str, Any]:
    return {"status": "ok", "retcode": 0, "data": data, "echo": echo}


def failed(retcode: int, message: str, echo: Any = None) -> dict[str, Any]:
    return {"status": "failed", "retcode": retcode, "data": None, "echo": echo, "message": message}


class OneBotHttpServer:
    def __init__(self, ctx: ActionContext, config: dict[str, Any]) -> None:
        self.ctx = ctx
        self.config = config
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.request_count = 0

    # ------------------------------------------------------------------ auth
    def _token(self) -> str:
        return str(self.config.get("access_token") or "")

    def _authorized(self, handler: BaseHTTPRequestHandler, query: dict[str, list[str]]) -> bool:
        token = self._token()
        if not token:
            return True
        header = handler.headers.get("Authorization", "")
        if header.startswith("Bearer ") and header[7:].strip() == token:
            return True
        if header.strip() == token:
            return True
        qs = query.get("access_token") or query.get("token") or []
        return bool(qs and qs[0] == token)

    # -------------------------------------------------------------- lifecycle
    def start(self) -> "OneBotHttpServer":
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:  # silence
                pass

            def _write(self, payload: dict[str, Any], code: int = 200) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self) -> None:  # noqa: N802
                self._write(ok(None))

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                if not owner._authorized(self, query):
                    self._write(failed(1403, "access token invalid"), 403)
                    return
                name = parsed.path.strip("/").split("/")[-1] or "get_status"
                params = {k: v[0] for k, v in query.items() if v}
                self._dispatch(name, params, None, query)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                if not owner._authorized(self, query):
                    self._write(failed(1403, "access token invalid"), 403)
                    return
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                except json.JSONDecodeError as exc:
                    self._write(failed(1400, f"invalid json: {exc}"), 400)
                    return
                if not isinstance(payload, dict):
                    self._write(failed(1400, "payload must be a json object"), 400)
                    return
                echo = payload.get("echo")
                path = parsed.path.strip("/")
                if path in ("", "api", "onebot"):
                    name = str(payload.get("action") or "get_status")
                    params = payload.get("params") or {}
                else:
                    name = path.split("/")[-1]
                    params = payload.get("params") if isinstance(payload.get("params"), dict) else payload
                    if isinstance(payload.get("params"), dict):
                        params = payload["params"]
                if not isinstance(params, dict):
                    self._write(failed(1400, "params must be an object", echo), 400)
                    return
                self._dispatch(name, params, echo, query)

            def _dispatch(self, name: str, params: dict[str, Any], echo: Any, query: dict[str, list[str]]) -> None:
                owner.request_count += 1
                try:
                    data = REGISTRY.execute(name, params, owner.ctx)
                    self._write(ok(data, echo))
                except ActionError as exc:
                    self._write(failed(exc.retcode, str(exc), echo))
                except Exception as exc:  # pragma: no cover - defensive
                    self._write(failed(1500, f"internal error: {exc}", echo), 500)

        self.httpd = ThreadingHTTPServer((self.config["host"], int(self.config["port"])), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="onebot-http", daemon=True)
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
