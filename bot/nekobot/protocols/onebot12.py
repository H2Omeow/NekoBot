"""OneBot v12 adapter: JSON events over WS, HTTP actions."""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .. import cq
from ..actions import REGISTRY, ActionContext, ActionError
from ..events import EventBus
from ..onebot_ws import decode_frames, encode_frame
from ..store import Store


def _v12_event(event: dict[str, Any], self_id: int) -> dict[str, Any] | None:
    """Convert an internal (v11-shaped) event to OneBot v12 shape."""
    post = event.get("post_type")
    ts = int(event.get("time") or 0)
    if post in ("message", "message_sent"):
        out: dict[str, Any] = {
            "id": event.get("message_id"),
            "time": ts,
            "type": "message",
            "detail_type": event.get("message_type", "private"),
            "message_id": event.get("message_id"),
            "message": event.get("message"),
            "user_id": (event.get("sender") or {}).get("user_id"),
            "self_id": self_id,
        }
        if out["detail_type"] == "group":
            out["group_id"] = event.get("group_id")
        else:
            out["user_id"] = event.get("user_id") or (event.get("sender") or {}).get("user_id")
        if post == "message_sent":
            out["original_message_id"] = event.get("message_id")
        return out
    if post == "notice":
        ntype = event.get("notice_type")
        mapping = {"friend_recall": ("private", "recall"), "group_recall": ("group", "recall")}
        if ntype not in mapping:
            return None
        detail, sub = mapping[ntype]
        body: dict[str, Any] = {
            "id": event.get("message_id"),
            "time": ts,
            "type": "notice",
            "detail_type": sub,
            "sub_type": detail,
            "self_id": self_id,
        }
        if detail == "group":
            body["group_id"] = event.get("group_id")
            body["user_id"] = event.get("operator_id") or event.get("user_id")
        else:
            body["user_id"] = event.get("user_id")
        body["message_id"] = event.get("message_id")
        return body
    if post == "meta_event":
        return {
            "id": 0,
            "time": ts,
            "type": "meta",
            "detail_type": event.get("meta_event_type", "heartbeat"),
            "self_id": self_id,
            "status": event.get("status", {"online": True, "good": True}),
            "interval": event.get("interval", 5000),
        }
    return None


class Ob12WsServer:
    """Minimal v12 WS endpoint: server pushes events, ignores inbound text."""

    def __init__(self, ctx: ActionContext, bus: EventBus, config: dict[str, Any]) -> None:
        self.ctx = ctx
        self.bus = bus
        self.config = config
        self.sock: socket.socket | None = None
        self.thread: threading.Thread | None = None
        self.clients: set[socket.socket] = set()
        self.lock = threading.Lock()
        self.token = str(config.get("access_token") or "")
        self._alive = True
        self.bus.subscribe(self._on_event)

    def start(self) -> "Ob12WsServer":
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        port = self.config.get("port")
        port = 0 if port is None else int(port)
        self.sock.bind((str(self.config.get("host") or "127.0.0.1"), port))
        self.sock.listen(8)
        self.thread = threading.Thread(target=self._accept, daemon=True, name="ob12-ws")
        self.thread.start()
        return self

    @property
    def port(self) -> int:
        return int(self.sock.getsockname()[1]) if self.sock else 0

    def _accept(self) -> None:
        while self._alive:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(10)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, rest = data.split(b"\r\n\r\n", 1)
            lines = head.decode("latin-1").split("\r\n")
            path = lines[0].split(" ")[1] if " " in lines[0] else "/"
            headers = {}
            for line in lines[1:]:
                k, _, v = line.partition(":")
                headers[k.strip().lower()] = v.strip()
            query = parse_qs(urlparse(path).query)
            if self.token:
                if query.get("access_token") or query.get("token"):
                    given = (query.get("access_token") or query.get("token"))[0]
                elif headers.get("authorization", "").startswith("Bearer "):
                    given = headers["authorization"][7:].strip()
                else:
                    given = ""
                if given != self.token:
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                    return
            key = headers.get("sec-websocket-key", "")
            accept = __import__("base64").b64encode(
                __import__("hashlib").sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            ).decode()
            conn.settimeout(1.0)
            buf = bytearray(rest)
            with self.lock:
                self.clients.add(conn)
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode()
            )
            while self._alive:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                frames, buf = decode_frames(buf, require_mask=True)
                for opcode, _payload in frames:
                    if opcode == 8:  # close
                        raise ConnectionError
                    if opcode == 9:  # ping -> pong
                        conn.sendall(encode_frame(0xA, _payload))
        except (OSError, ConnectionError):
            pass
        finally:
            with self.lock:
                self.clients.discard(conn)
            try:
                conn.close()
            except OSError:
                pass

    def _on_event(self, event: dict[str, Any]) -> None:
        payload = _v12_event(event, self.ctx.store.self_id)
        if not payload:
            return
        if not self.clients:
            return
        frame = encode_frame(0x1, json.dumps(payload, ensure_ascii=False).encode())
        with self.lock:
            dead = []
            for conn in list(self.clients):
                try:
                    conn.sendall(frame)
                except OSError:
                    dead.append(conn)
            for conn in dead:
                self.clients.discard(conn)

    def connections(self) -> int:
        with self.lock:
            return len(self.clients)

    def stop(self) -> None:
        self._alive = False
        try:
            self.bus.unsubscribe(self._on_event)
        except Exception:
            pass
        with self.lock:
            for c in list(self.clients):
                try:
                    c.close()
                except OSError:
                    pass
            self.clients.clear()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None


class OneBot12Http:
    """OneBot v12 action endpoint (subset with v12 naming)."""

    def __init__(self, ctx: ActionContext, config: dict[str, Any]) -> None:
        self.ctx = ctx
        self.config = config
        self.httpd: ThreadingHTTPServer | None = None
        self.token = str(config.get("access_token") or "")
        self.requests = 0

    def start(self) -> "OneBot12Http":
        owner = self

        def ok(data: Any, echo: Any = None) -> dict[str, Any]:
            return {"status": "ok", "retcode": 0, "data": data, "echo": echo}

        def failed(retcode: int, message: str, echo: Any = None) -> dict[str, Any]:
            return {"status": "failed", "retcode": retcode, "data": None, "message": message, "echo": echo}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *a: Any) -> None:
                pass

            def _send(self, payload: dict[str, Any], code: int = 200) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                path = urlparse(self.path).path.strip("/")
                if owner.token:
                    auth = self.headers.get("Authorization", "")
                    if auth != f"Bearer {owner.token}":
                        self._send(failed(1403, "access token invalid"), 403)
                        return
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError as exc:
                    self._send(failed(1400, f"invalid json: {exc}"), 400)
                    return
                if not isinstance(body, dict):
                    self._send(failed(1400, "body must be object"), 400)
                    return
                echo = body.get("echo")
                owner.requests += 1
                try:
                    data = owner.dispatch(path, body)
                    self._send(ok(data, echo))
                except ActionError as exc:
                    self._send(failed(exc.retcode, str(exc), echo))
                except Exception as exc:  # pragma: no cover
                    self._send(failed(1500, str(exc), echo), 500)

            def do_GET(self) -> None:  # noqa: N802
                self._send(ok({"name": "NekoBot", "protocol": "onebot12", "actions": 1}))

        host = str(self.config.get("host") or "127.0.0.1")
        _p = self.config.get("http_port")
        port = 0 if _p is None else int(_p)
        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="ob12-http").start()
        return self

    def dispatch(self, action: str, body: dict[str, Any]) -> Any:
        ctx = self.ctx
        if action in ("send_message", "message.create"):
            detail = str(body.get("detail_type") or ("group" if body.get("group_id") else "private"))
            segments = cq.to_segments(body.get("message", []))
            if detail == "group":
                msg = ctx.act.send("group", int(body.get("group_id") or 0), segments)
            else:
                msg = ctx.act.send("private", int(body.get("user_id") or 0), segments)
            return {"message_id": msg.message_id, "time": msg.time}
        if action in ("get_self_info", "get_login_info"):
            return {"user_id": str(ctx.store.self_id), "user_id_str": str(ctx.store.self_id), "nickname": ctx.store.nickname}
        if action == "get_group_list":
            return [g.to_dict() for g in ctx.store.groups_list()]
        if action == "get_group_member_list":
            return [m.to_dict() for m in ctx.store.members_list(int(body.get("group_id") or 0))]
        if action == "get_friend_list":
            return [u.to_dict() for u in ctx.store.friends_list()]
        if action == "get_status":
            return {"good": bool(ctx.store.self_id), "bots": []}
        if action == "delete_message":
            ctx.act.recall(int(body.get("message_id") or 0))
            return None
        if action == "get_message":
            msg = ctx.store.get_message(int(body.get("message_id") or 0))
            if not msg:
                raise ActionError("message not found", 1404)
            return msg.message_dict("array")
        if action == "get_version":
            from .. import __version__

            return {"app_name": "NekoBot", "app_version": __version__, "protocol_version": "v12"}
        raise ActionError(f"unsupported action: {action}", 1401)

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1]) if self.httpd else 0

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.httpd = None
