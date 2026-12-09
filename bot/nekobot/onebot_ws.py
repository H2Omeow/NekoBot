"""OneBot v11 WebSocket server and reverse-WS client (stdlib only, RFC 6455)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import logging
import socket
import struct
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from .actions import REGISTRY, ActionContext, ActionError

log = logging.getLogger("nekobot.ws")

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# --------------------------------------------------------------------- codec
def encode_frame(opcode: int, payload: bytes, mask: bool = False) -> bytes:
    head = bytearray([0x80 | opcode])
    n = len(payload)
    flag = 0x80 if mask else 0
    if n < 126:
        head.append(flag | n)
    elif n < 65536:
        head.append(flag | 126)
        head += struct.pack("!H", n)
    else:
        head.append(flag | 127)
        head += struct.pack("!Q", n)
    if not mask:
        return bytes(head) + payload
    key = os.urandom(4)
    return bytes(head) + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


def decode_frames(buffer: bytearray, require_mask: bool = False) -> tuple[list[tuple[int, bytes]], bytearray]:
    """Parse complete frames out of buffer, returning frames and the remainder."""
    frames: list[tuple[int, bytes]] = []
    while True:
        if len(buffer) < 2:
            break
        b0, b1 = buffer[0], buffer[1]
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        idx = 2
        if length == 126:
            if len(buffer) < 4:
                break
            length = struct.unpack("!H", bytes(buffer[2:4]))[0]
            idx = 4
        elif length == 127:
            if len(buffer) < 10:
                break
            length = struct.unpack("!Q", bytes(buffer[2:10]))[0]
            idx = 10
        if masked:
            if len(buffer) < idx + 4:
                break
            mask = bytes(buffer[idx : idx + 4])
            idx += 4
        else:
            mask = b""
        if len(buffer) < idx + length:
            break
        payload = bytearray(buffer[idx : idx + length])
        if masked:
            for i in range(len(payload)):
                payload[i] ^= mask[i % 4]
        if require_mask and not masked:
            raise ConnectionError("client frames must be masked")
        frames.append((opcode, bytes(payload)))
        del buffer[: idx + length]
    return frames, buffer


# ------------------------------------------------------------------ sessions
class WsSession:
    def __init__(self, sock: socket.socket, ctx: ActionContext, token: str = "") -> None:
        self.sock = sock
        self.ctx = ctx
        self.token = token
        self.alive = True
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="ws-session", daemon=True)
        self.remote = sock.getpeername() if sock else ("?", 0)

    # ------------------------------------------------------------- handshake
    def handshake(self) -> bool:
        data = b""
        while b"\r\n\r\n" not in data and len(data) < 65536:
            chunk = self.sock.recv(4096)
            if not chunk:
                return False
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        try:
            request = head.decode("latin-1")
            lines = request.split("\r\n")
            method, target, _ = lines[0].split(" ")
        except Exception:
            return False
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        if headers.get("upgrade", "").lower() != "websocket":
            self._plain(400, "bad request")
            return False
        if self.token:
            auth = headers.get("authorization", "")
            q = parse_qs(urlparse(target).query)
            ok = (auth.startswith("Bearer ") and auth[7:] == self.token) or (q.get("access_token", [""])[0] == self.token)
            if not ok:
                self._plain(403, "forbidden")
                return False
        key = headers.get("sec-websocket-key", "")
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        self.sock.sendall(
            (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode()
        )
        if rest:
            self._buffer = bytearray(rest)
        else:
            self._buffer = bytearray()
        return True

    def _plain(self, code: int, text: str) -> None:
        try:
            body = text.encode()
            self.sock.sendall(
                f"HTTP/1.1 {code} {text}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
            )
        except OSError:
            pass

    # ------------------------------------------------------------------ loop
    def send_text(self, text: str) -> bool:
        with self.lock:
            if not self.alive:
                return False
            try:
                self.sock.sendall(encode_frame(0x1, text.encode("utf-8")))
                return True
            except OSError:
                self.alive = False
                return False

    def send_event(self, event: dict) -> bool:
        try:
            return self.send_text(json.dumps(event, ensure_ascii=False))
        except (TypeError, ValueError):
            return False

    def _loop(self) -> None:
        while not self.stop_event.is_set() and self.alive:
            try:
                chunk = self.sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            self._buffer += chunk
            try:
                frames, self._buffer = decode_frames(self._buffer)
            except ConnectionError:
                break
            for opcode, payload in frames:
                if opcode == 0x8:  # close
                    self._reply_close()
                    self.alive = False
                    return
                if opcode == 0x9:  # ping
                    with self.lock:
                        try:
                            self.sock.sendall(encode_frame(0xA, payload))
                        except OSError:
                            pass
                    continue
                if opcode == 0xA:  # pong
                    continue
                if opcode in (0x1, 0x2):
                    self._handle_message(payload)
        self.alive = False
        try:
            self.sock.close()
        except OSError:
            pass

    def _reply_close(self) -> None:
        with self.lock:
            try:
                self.sock.sendall(encode_frame(0x8, b"\x03\xe8"))
            except OSError:
                pass

    def _handle_message(self, payload: bytes) -> None:
        echo = None
        try:
            obj = json.loads(payload.decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("payload must be object")
            echo = obj.get("echo")
            action = str(obj.get("action") or "")
            params = obj.get("params") or {}
            data = REGISTRY.execute(action, params, self.ctx)
            reply = {"status": "ok", "retcode": 0, "data": data, "echo": echo}
        except ActionError as exc:
            reply = {"status": "failed", "retcode": exc.retcode, "data": None, "echo": echo, "message": str(exc)}
        except Exception as exc:  # pragma: no cover - defensive
            reply = {"status": "failed", "retcode": 1400, "data": None, "echo": echo, "message": str(exc)}
        self.send_text(json.dumps(reply, ensure_ascii=False))

    def close(self) -> None:
        self.alive = False
        self.stop_event.set()
        try:
            self.sock.close()
        except OSError:
            pass


# -------------------------------------------------------------------- server
class OneBotWsServer:
    def __init__(self, ctx: ActionContext, bus, config: dict[str, Any]) -> None:
        self.ctx = ctx
        self.bus = bus
        self.config = config
        self.socket: socket.socket | None = None
        self.sessions: set[WsSession] = set()
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.accept_thread: threading.Thread | None = None
        self.joined = 0

    def start(self) -> "OneBotWsServer":
        host, port = self.config["host"], int(self.config["port"])
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind((host, port))
        self.socket.listen(16)
        self.socket.settimeout(0.5)
        self.bus.subscribe(self._on_bus_event)
        self.accept_thread = threading.Thread(target=self._accept, name="ws-accept", daemon=True)
        self.accept_thread.start()
        return self

    @property
    def port(self) -> int:
        return self.socket.getsockname()[1] if self.socket else 0

    def _accept(self) -> None:
        assert self.socket
        while not self.stop_event.is_set():
            try:
                client, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            session = WsSession(client, self.ctx, str(self.config.get("access_token") or ""))
            try:
                ready = session.handshake()
            except Exception:
                ready = False
            if not ready:
                session.close()
                continue
            with self.lock:
                self.sessions.add(session)
                self.joined += 1
            session.thread.start()

    def _on_bus_event(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        with self.lock:
            sessions = list(self.sessions)
        for s in sessions:
            if not s.alive:
                with self.lock:
                    self.sessions.discard(s)
                continue
            s.send_event(event)

    def connections(self) -> int:
        with self.lock:
            self.sessions = {s for s in self.sessions if s.alive}
            return len(self.sessions)

    def stop(self) -> None:
        self.stop_event.set()
        self.bus.unsubscribe(self._on_bus_event)
        with self.lock:
            for s in list(self.sessions):
                s.close()
            self.sessions.clear()
        if self.socket:
            try:
                self.socket.close()
            except OSError:
                pass
        self.socket = None


class ReverseWsClient:
    """Connects out to a OneBot reverse-WS endpoint and pushes events."""

    def __init__(
        self,
        url: str,
        token: str,
        bus,
        ctx: ActionContext,
        private_whitelist: list[int] | None = None,
    ) -> None:
        self.url = url
        self.token = token
        self.bus = bus
        self.ctx = ctx
        self.private_whitelist = {int(x) for x in (private_whitelist or [])}
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.sock: socket.socket | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="ws-reverse", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass

    def _run(self) -> None:
        parsed = urlparse(self.url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        while not self.stop_event.is_set():
            try:
                sock = socket.create_connection((host, port), timeout=5)
                key = base64.b64encode(os.urandom(16)).decode()
                headers = [
                    f"GET {path} HTTP/1.1",
                    f"Host: {host}:{port}",
                    "Upgrade: websocket",
                    "Connection: Upgrade",
                    f"Sec-WebSocket-Key: {key}",
                    "Sec-WebSocket-Version: 13",
                ]
                headers.append(f"X-Self-ID: {self.ctx.store.self_id}")
                headers.append("X-Client-Role: Universal")
                if self.token:
                    headers.append(f"Authorization: Bearer {self.token}")
                sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode())
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = sock.recv(4096)
                    if not chunk:
                        raise ConnectionError("handshake closed")
                    data += chunk
                head, _, rest = data.partition(b"\r\n\r\n")
                if b"101" not in head.split(b"\r\n")[0]:
                    raise ConnectionError("handshake rejected")
                self.sock = sock
                lifecycle = {
                    "post_type": "meta_event",
                    "meta_event_type": "lifecycle",
                    "sub_type": "connect",
                    "self_id": self.ctx.store.self_id,
                    "time": int(time.time()),
                }
                sock.sendall(encode_frame(0x1, json.dumps(lifecycle, ensure_ascii=False).encode(), mask=True))
                buf = bytearray(rest)
                queue_lock = threading.Lock()
                pending: list[dict] = []

                def push(event: dict) -> None:
                    if not self._allowed(event):
                        return
                    with queue_lock:
                        pending.append(event)

                self.bus.subscribe(push)
                sock.settimeout(0.2)
                try:
                    while not self.stop_event.is_set():
                        with queue_lock:
                            events, pending[:] = pending[:50], pending[50:]
                        for ev in events:
                            sock.sendall(encode_frame(0x1, json.dumps(ev, ensure_ascii=False).encode(), mask=True))
                        try:
                            chunk = sock.recv(65536)
                        except socket.timeout:
                            continue
                        if not chunk:
                            raise ConnectionError("closed")
                        buf += chunk
                        frames, buf = decode_frames(buf, require_mask=False)
                        for opcode, payload in frames:
                            if opcode == 0x8:
                                raise ConnectionError("close")
                            if opcode in (0x1, 0x2):
                                self._handle(payload, sock)
                finally:
                    self.bus.unsubscribe(push)
                    try:
                        sock.close()
                    except OSError:
                        pass
                    self.sock = None
            except (OSError, ConnectionError) as exc:
                log.debug("reverse ws %s: %s; retry in 3s", self.url, exc)
                time.sleep(3)
            except Exception:
                log.exception("reverse ws %s: unexpected error", self.url)
                time.sleep(3)

    def _allowed(self, event: dict) -> bool:
        if not self.private_whitelist:
            return True
        if event.get("post_type") == "meta_event":
            return True
        if event.get("post_type") not in ("message", "message_sent"):
            return False
        if event.get("message_type") != "private":
            return False
        try:
            return int(event.get("user_id") or 0) in self.private_whitelist
        except (TypeError, ValueError):
            return False

    def _guard(self, action: str, params: dict) -> None:
        if not self.private_whitelist:
            return
        if action.startswith("set_group") or action in (
            "send_group_msg",
            "send_group_forward_msg",
            "upload_group_file",
            "set_essence_msg",
            "delete_essence_msg",
        ):
            raise ActionError("restricted by private whitelist: group actions disabled", 1403)
        if action == "send_private_msg":
            uid = int(params.get("user_id") or 0)
            if uid not in self.private_whitelist:
                raise ActionError(f"restricted by private whitelist: user {uid}", 1403)
        if action == "send_msg" and str(params.get("message_type") or "") == "group":
            raise ActionError("restricted by private whitelist: group actions disabled", 1403)
        if action in ("send_forward_msg",) and "group_id" in params:
            raise ActionError("restricted by private whitelist: group actions disabled", 1403)

    def _handle(self, payload: bytes, sock: socket.socket) -> None:
        echo = None
        try:
            obj = json.loads(payload.decode())
            echo = obj.get("echo")
            action = str(obj.get("action"))
            params = obj.get("params") or {}
            log.info("reverse ws action %s", action)
            self._guard(action, params)
            data = REGISTRY.execute(action, params, self.ctx)
            reply = {"status": "ok", "retcode": 0, "data": data, "echo": echo}
        except ActionError as exc:
            reply = {"status": "failed", "retcode": exc.retcode, "data": None, "echo": echo, "message": str(exc)}
        except Exception as exc:
            reply = {"status": "failed", "retcode": 1400, "data": None, "echo": echo, "message": str(exc)}
        if reply.get("status") != "ok":
            log.warning("reverse ws reply error: %s (action=%s)", reply.get("message"), locals().get("action"))
        try:
            sock.sendall(encode_frame(0x1, json.dumps(reply, ensure_ascii=False).encode(), mask=True))
        except OSError:
            pass
