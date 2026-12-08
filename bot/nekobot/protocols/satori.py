"""Satori v1 adapter (Koishi ecosystem): WS events + HTTP API."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .. import __version__, cq
from ..actions import ActionContext, ActionError
from ..events import EventBus
from ..onebot_ws import decode_frames, encode_frame


def content_to_satori(segments: list[dict[str, Any]]) -> str:
    out = []
    for seg in segments:
        kind = seg.get("type")
        data = seg.get("data") or {}
        if kind == "text":
            out.append(f"<text>{_esc(str(data.get('text', '')))}</text>")
        elif kind == "at":
            out.append(f"<at id=\"{_esc(str(data.get('qq', '')))}\"/>")
        elif kind == "image":
            out.append(f"<img src=\"{_esc(str(data.get('file') or data.get('url') or ''))}\"/>")
        elif kind == "face":
            out.append(f"<face id=\"{_esc(str(data.get('id', '')))}\"/>")
        elif kind == "quote":
            out.append(f"<quote id=\"{_esc(str(data.get('id', '')))}\"/>")
        else:
            out.append(f"<text>{_esc(str(cq.plain_text([seg])))}</text>")
    return "".join(out)


def content_from_satori(content: str) -> list[dict[str, Any]]:
    """Parse a small subset of Satori XML message content."""
    import re
    import html

    segs: list[dict[str, Any]] = []
    pattern = re.compile(r"<(\w+)([^>]*?)(?:/>|>(.*?)</\1>)", re.S)
    pos = 0
    for m in pattern.finditer(content):
        if m.start() > pos:
            text = html.unescape(re.sub(r"<[^>]+>", "", content[pos : m.start()]))
            if text:
                segs.append({"type": "text", "data": {"text": text}})
        tag, attrs, inner = m.group(1), m.group(2), m.group(3) or ""
        attr = dict(re.findall(r'(\w+)="([^"]*)"', attrs))
        if tag == "text":
            segs.append({"type": "text", "data": {"text": html.unescape(inner)}})
        elif tag == "at":
            segs.append({"type": "at", "data": {"qq": attr.get("id", "")}})
        elif tag == "img":
            segs.append({"type": "image", "data": {"file": attr.get("src", "")}})
        elif tag == "face":
            segs.append({"type": "face", "data": {"id": attr.get("id", "")}})
        elif tag == "quote":
            segs.append({"type": "reply", "data": {"id": attr.get("id", "")}})
        else:
            text = html.unescape(re.sub(r"<[^>]+>", "", inner))
            if text:
                segs.append({"type": "text", "data": {"text": text}})
        pos = m.end()
    if pos < len(content):
        rest = html.unescape(re.sub(r"<[^>]+>", "", content[pos:]))
        if rest:
            segs.append({"type": "text", "data": {"text": rest}})
    return segs


def _esc(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _event(event: dict[str, Any], self_id: int) -> dict[str, Any] | None:
    post = event.get("post_type")
    ts = int(event.get("time") or 0) * 1000
    if post not in ("message", "message_sent"):
        return None
    is_group = event.get("message_type") == "group"
    sender = event.get("sender") or {}
    msg = event.get("message") or []
    content = content_to_satori(msg if isinstance(msg, list) else cq.to_segments(msg))
    channel_id = str(event.get("group_id") if is_group else sender.get("user_id") or event.get("user_id") or "")
    return {
        "id": int(event.get("message_id") or 0) & 0x7FFFFFFF,
        "type": "message-created",
        "platform": "qq",
        "self_id": str(self_id),
        "timestamp": ts,
        "argv": {
            "user": {"id": str(sender.get("user_id") or 0), "name": sender.get("nickname") or ""},
            "channel": {
                "id": channel_id,
                "type": 0 if is_group else 1,
                "name": "" if is_group else (sender.get("nickname") or ""),
            },
            "message": {
                "id": str(event.get("message_id") or 0),
                "content": content,
            },
        },
        "message": {"id": str(event.get("message_id") or 0), "content": content},
    }


class SatoriServer:
    def __init__(self, ctx: ActionContext, bus: EventBus, config: dict[str, Any]) -> None:
        self.ctx = ctx
        self.bus = bus
        self.config = config
        self.token = str(config.get("token") or config.get("access_token") or "")
        self.host = str(config.get("host") or "127.0.0.1")
        _ws = config.get("ws_port", config.get("port"))
        self.ws_port = 0 if _ws is None else int(_ws)
        _hp = config.get("http_port")
        self.http_port = 0 if _hp is None else int(_hp)
        self.sock: socket.socket | None = None
        self.httpd: ThreadingHTTPServer | None = None
        self.clients: set[socket.socket] = set()
        self.lock = threading.Lock()
        self._alive = True
        self.bus.subscribe(self._on_event)

    # ------------------------------------------------------------- lifecycle
    def start(self) -> "SatoriServer":
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((self.host, self.ws_port))
        self.ws_port = int(self.sock.getsockname()[1])
        self.sock.listen(8)
        threading.Thread(target=self._accept, daemon=True, name="satori-ws").start()
        owner = self
        self.httpd = ThreadingHTTPServer((self.host, self.http_port), _HttpHandler)
        self.httpd.owner = owner  # type: ignore[attr-defined]
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="satori-http").start()
        return self

    @property
    def port(self) -> int:
        return self.ws_port

    @property
    def http_api_port(self) -> int:
        return int(self.httpd.server_address[1]) if self.httpd else 0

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
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.sock = None
        self.httpd = None

    # ------------------------------------------------------------------ ws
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
            parsed = urlparse(path)
            qs = parse_qs(parsed.query)
            if self.token:
                given = ""
                if qs.get("token"):
                    given = qs["token"][0]
                elif headers.get("authorization", "").startswith("Bearer "):
                    given = headers["authorization"][7:].strip()
                if given != self.token:
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                    return
            key = headers.get("sec-websocket-key", "")
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            ).decode()
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode()
            )
            ready = {
                "op": 3,
                "body": {
                    "logins": [{"user": {"id": str(self.ctx.store.self_id), "name": self.ctx.store.nickname, "avatar": None}}],
                    "proxy_urls": [],
                },
            }
            conn.settimeout(1.0)
            buf = bytearray(rest)
            with self.lock:
                self.clients.add(conn)
            conn.sendall(encode_frame(0x1, json.dumps(ready, ensure_ascii=False).encode()))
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
                for opcode, payload in frames:
                    if opcode == 8:
                        raise ConnectionError
                    if opcode == 9:
                        conn.sendall(encode_frame(0xA, payload))
                    elif opcode == 1:
                        try:
                            msg = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        if msg.get("op") == 1:  # ping
                            conn.sendall(encode_frame(0x1, json.dumps({"op": 2, "body": None}).encode()))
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
        body = _event(event, self.ctx.store.self_id)
        if not body or not self.clients:
            return
        frame = encode_frame(0x1, json.dumps({"op": 0, "body": body}, ensure_ascii=False).encode())
        with self.lock:
            dead = []
            for conn in list(self.clients):
                try:
                    conn.sendall(frame)
                except OSError:
                    dead.append(conn)
            for conn in dead:
                self.clients.discard(conn)

    # ---------------------------------------------------------------- http
    def call(self, method: str, body: dict[str, Any]) -> Any:
        ctx = self.ctx
        if method in ("message.create", "message.create"):
            channel_id = str(body.get("channel_id") or "")
            content = str(body.get("content") or "")
            segments = content_from_satori(content)
            if not channel_id:
                raise ActionError("missing channel_id")
            if channel_id.startswith("private:"):
                msg = ctx.act.send("private", int(channel_id.split(":")[1]), segments)
            elif body.get("guild_id") is None and body.get("channel_id", "").isdigit():
                msg = ctx.act.send("group", int(channel_id), segments)
            else:
                msg = ctx.act.send("private", int(body.get("user_id") or channel_id), segments)
            return {"id": str(msg.message_id), "content": content}
        if method == "message.get":
            msg = ctx.store.get_message(int(body.get("message_id") or 0))
            if not msg:
                raise ActionError("message not found", 1404)
            return {"id": str(msg.message_id), "content": content_to_satori(msg.segments)}
        if method in ("user.get", "friend.get"):
            uid = int(body.get("user_id") or 0)
            for u in ctx.store.friends_list():
                if u.user_id == uid:
                    return {"id": str(u.user_id), "name": u.nickname, "avatar": None}
            return {"id": str(uid), "name": "", "avatar": None}
        if method == "channel.get":
            return {"id": str(body.get("channel_id") or ""), "type": 0, "name": ""}
        if method in ("guild.list", "channel.list"):
            return [g.to_dict() for g in ctx.store.groups_list()]
        if method == "friend.list":
            return [{"id": str(u.user_id), "name": u.nickname} for u in ctx.store.friends_list()]
        if method == "guild.member.list":
            gid = int(body.get("guild_id") or 0)
            return [{"id": str(m.user_id), "name": m.card or m.nickname, "roles": [m.role]} for m in ctx.store.members_list(gid)]
        if method == "message.delete":
            ctx.act.recall(int(body.get("message_id") or 0))
            return None
        if method in ("bot", "get_self_info"):
            return {"id": str(ctx.store.self_id), "name": ctx.store.nickname, "avatar": None}
        if method == "meta":
            return {"version": __version__}
        raise ActionError(f"unsupported method: {method}", 1401)


class _HttpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *a: Any) -> None:
        pass

    def _owner(self) -> SatoriServer:
        return self.server.owner  # type: ignore[attr-defined]

    def _send(self, obj: Any, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        owner = self._owner()
        if owner.token:
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {owner.token}":
                self._send({"success": False, "data": None, "message": "unauthorized"}, 403)
                return
        path = urlparse(self.path).path.strip("/")
        method = path.split("/")[-1] if path else ""
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError as exc:
            self._send({"success": False, "data": None, "message": f"invalid json: {exc}"}, 400)
            return
        if not isinstance(body, dict):
            self._send({"success": False, "data": None, "message": "body must be object"}, 400)
            return
        try:
            data = owner.call(method, body)
            self._send({"success": True, "data": data})
        except ActionError as exc:
            self._send({"success": False, "data": None, "message": str(exc)}, 400 if exc.retcode < 1500 else 500)
        except Exception as exc:  # pragma: no cover
            self._send({"success": False, "data": None, "message": str(exc)}, 500)
