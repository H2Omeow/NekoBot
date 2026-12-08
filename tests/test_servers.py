import json
import os
import socket
import struct
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from nekobot.actions import ActionContext
from nekobot.act import MockAct
from nekobot.admin import AdminServer, LogRing
from nekobot.events import EventBus
from nekobot.onebot_http import OneBotHttpServer
from nekobot.onebot_ws import OneBotWsServer
from nekobot.store import Store
from nekobot.watcher_ingest import WatcherIngest


def _ctx(token_port_config=None):
    store = Store(4242, "Neko")
    act = MockAct(store)
    bus = EventBus()
    store.subscribe(bus.emit)
    ctx = ActionContext(store, act, bus, {"post_format": "array"})
    return store, act, bus, ctx


def _get(url, token=None, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or "{}")


class HttpTests(unittest.TestCase):
    def test_http_auth_and_actions(self):
        store, act, bus, ctx = _ctx()
        srv = OneBotHttpServer(ctx, {"host": "127.0.0.1", "port": 0, "access_token": "sekrit"}).start()
        try:
            code, body = _get(f"http://127.0.0.1:{srv.port}/get_login_info")
            self.assertEqual(code, 403)
            code, body = _get(f"http://127.0.0.1:{srv.port}/get_login_info", token="sekrit")
            self.assertEqual(body["data"]["user_id"], 4242)
            payload = json.dumps({"user_id": 7, "message": "hi", "echo": 1}).encode()
            code, body = _get(
                f"http://127.0.0.1:{srv.port}/send_private_msg",
                token="sekrit",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(body["retcode"], 0)
            self.assertEqual(body["echo"], 1)
        finally:
            srv.stop()


def _ws_connect(port, path="/api/ws"):
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    key = "dGhlIHNhbXBsZSBub25jZQ=="
    req = (
        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise AssertionError("handshake closed")
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    assert b"101" in head.split(b"\r\n")[0], head
    return sock, rest


def _send_masked_text(sock, text: str) -> None:
    payload = text.encode()
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    header = b"\x81"
    n = len(payload)
    if n < 126:
        header += bytes([0x80 | n])
    elif n < 65536:
        header += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        header += bytes([0x80 | 127]) + struct.pack(">Q", n)
    sock.sendall(header + mask + masked)


def _read_frame(sock, buffer: bytes) -> tuple[bytes, bytes]:
    while len(buffer) < 2:
        buffer += sock.recv(4096)
    b0, b1 = buffer[0], buffer[1]
    n = b1 & 0x7F
    idx = 2
    if n == 126:
        while len(buffer) < 4:
            buffer += sock.recv(4096)
        n = struct.unpack(">H", buffer[2:4])[0]
        idx = 4
    elif n == 127:
        while len(buffer) < 10:
            buffer += sock.recv(4096)
        n = struct.unpack(">Q", buffer[2:10])[0]
        idx = 10
    while len(buffer) < idx + n:
        buffer += sock.recv(4096)
    payload = buffer[idx : idx + n]
    return payload, buffer[idx + n :]


class WsTests(unittest.TestCase):
    def test_ws_action_roundtrip(self):
        store, act, bus, ctx = _ctx()
        srv = OneBotWsServer(ctx, bus, {"host": "127.0.0.1", "port": 0, "access_token": ""}).start()
        try:
            sock, buf = _ws_connect(srv.port)
            _send_masked_text(sock, json.dumps({"action": "get_login_info", "params": {}, "echo": "w1"}))
            payload, buf = _read_frame(sock, buf)
            body = json.loads(payload)
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["data"]["user_id"], 4242)
            self.assertEqual(body["echo"], "w1")
            sock.close()
        finally:
            srv.stop()


class AdminTests(unittest.TestCase):
    def test_login_status_console(self):
        store, act, bus, ctx = _ctx()
        logs = LogRing(100)
        static = Path(__file__).resolve().parents[1] / "bot" / "nekobot" / "admin" / "static"
        srv = AdminServer(ctx, bus, {"host": "127.0.0.1", "port": 0, "password": "pw"}, static, logs, {"version": "test"}).start()
        base = f"http://127.0.0.1:{srv.port}"
        try:
            code, body = _get(base + "/api/status")
            self.assertEqual(code, 401)
            req = urllib.request.Request(base + "/api/login", data=json.dumps({"password": "pw"}).encode(), headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                cookie = resp.headers.get("Set-Cookie", "")
            self.assertIn("nekobot_admin=", cookie)
            ck = cookie.split(";")[0]
            code, body = _get(base + "/api/status", headers={"Cookie": ck})
            self.assertEqual(body["store"]["self_id"], 4242)
            req = urllib.request.Request(
                base + "/api/console",
                data=json.dumps({"action": "get_login_info", "params": {}}).encode(),
                headers={"Content-Type": "application/json", "Cookie": ck},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read())
            self.assertEqual(body["data"]["nickname"], "Neko")
        finally:
            srv.stop()


class IngestTests(unittest.TestCase):
    def test_jsonl_ingest(self):
        store = Store(1, "x")
        f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        f.write(json.dumps({"kind": "self", "user_id": 3057123456, "nickname": "NekoBot"}) + "\n")
        f.write(
            json.dumps(
                {
                    "kind": "message",
                    "message_id": 123,
                    "chat_type": "group",
                    "chat_id": 10,
                    "time": 1700000000,
                    "sender": {"user_id": 7, "nickname": "alice"},
                    "segments": [{"type": "text", "data": {"text": "hi"}}],
                }
            )
            + "\n"
        )
        f.close()
        ingest = WatcherIngest(f.name, store, 0.05).start()
        try:
            for _ in range(60):
                if store.get_message(123):
                    break
                time.sleep(0.05)
            self.assertIsNotNone(store.get_message(123))
            self.assertEqual(store.self_id, 3057123456)
            self.assertEqual(store.get_message(123).raw_message, "hi")
        finally:
            ingest.stop()
            os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()
