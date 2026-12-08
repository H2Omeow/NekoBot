"""Multi-protocol adapters: OneBot v12, Satori v1, Webhook."""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))

from nekobot.bot import NekoBot  # noqa: E402


class WsConn:
    def __init__(self, sock: socket.socket, rest: bytes) -> None:
        self.sock = sock
        self.rest = rest

    def recv(self, n: int) -> bytes:
        return self.sock.recv(n)

    def settimeout(self, t: float) -> None:
        self.sock.settimeout(t)

    def close(self) -> None:
        self.sock.close()


def ws_connect(port: int, path: str, token: str = "") -> WsConn:
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    url = path + (f"?token={token}" if token else "")
    req = (
        f"GET {url} HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    sock.sendall(req.encode())
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("handshake failed")
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    assert b"101" in head.split(b"\r\n")[0], head
    return WsConn(sock, rest)


def ws_read(sock: WsConn, timeout: float = 5.0) -> dict:
    sock.settimeout(timeout)
    buf = sock.rest
    while True:
        if len(buf) >= 2:
            b1, b2 = buf[0], buf[1]
            ln = b2 & 0x7F
            off = 2
            if ln == 126:
                ln = struct.unpack("!H", buf[2:4])[0]
                off = 4
            elif ln == 127:
                ln = struct.unpack("!Q", buf[2:10])[0]
                off = 10
            if len(buf) >= off + ln:
                payload = buf[off : off + ln]
                sock.rest = buf[off + ln :]
                if (b1 & 0x0F) == 1:
                    return json.loads(payload)
                buf = sock.rest
                continue
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("closed")
        buf += chunk


def ws_read_until(sock, predicate, timeout: float = 6.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            frame = ws_read(sock, timeout=0.4)
        except Exception:
            frame = None
        if frame is not None:
            last = frame
            if predicate(frame):
                return frame
        time.sleep(0.02)
    raise AssertionError(f"no matching frame (last={last!r})")


def wait_until(fn, timeout: float = 5.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        last = value
        time.sleep(0.05)
    raise AssertionError(f"condition not met (last={last!r})")


class ProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bot = NekoBot(
            demo=True,
            overrides={
                "protocols": {
                    "onebot12": {"enabled": True, "host": "127.0.0.1", "port": 0, "http_port": 0, "access_token": ""},
                    "satori": {"enabled": True, "host": "127.0.0.1", "ws_port": 0, "http_port": 0, "token": ""},
                },
                "admin": {"enabled": False},
            },
        )
        cls.bot.start()
        time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.bot.stop()

    # ------------------------------------------------------------ onebot v12
    def test_v12_http_send_message(self):
        import urllib.request

        port = self.bot.ob12_http.port
        body = json.dumps(
            {"detail_type": "group", "group_id": 741234567, "message": [{"type": "text", "data": {"text": "hi v12"}}], "echo": 7}
        ).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/send_message", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["retcode"], 0)
        self.assertEqual(data["echo"], 7)
        self.assertIn("message_id", data["data"])

    def test_v12_ws_event(self):
        port = self.bot.ob12_ws.port
        sock = ws_connect(port, "/")
        try:
            self.bot.act.send("group", 741234567, [{"type": "text", "data": {"text": "ws v12"}}])
            event = ws_read_until(sock, lambda e: e.get("type") == "message")
            self.assertEqual(event["type"], "message")
            self.assertEqual(event["detail_type"], "group")
            self.assertEqual(event["group_id"], 741234567)
        finally:
            sock.close()

    def _try_read(self, sock):
        try:
            return ws_read(sock, timeout=0.5)
        except Exception:
            return None

    # ---------------------------------------------------------------- satori
    def test_satori_ws_ready_and_event(self):
        port = self.bot.satori.port
        sock = ws_connect(port, "/v1/ws")
        try:
            ready = ws_read(sock)
            self.assertEqual(ready["op"], 3)
            self.assertIn("logins", ready["body"])
            self.bot.act.send("group", 741234567, [{"type": "text", "data": {"text": "hi satori"}}])
            event = ws_read_until(
                sock, lambda e: e.get("op") == 0 and e.get("body", {}).get("type") == "message-created"
            )
            self.assertEqual(event["op"], 0)
            self.assertEqual(event["body"]["type"], "message-created")
            self.assertIn("<text>hi satori</text>", event["body"]["argv"]["message"]["content"])
        finally:
            sock.close()

    def test_satori_http_message_create(self):
        import urllib.request

        port = self.bot.satori.http_api_port
        body = json.dumps({"channel_id": "741234567", "content": "<text>satori http</text>"}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/message.create", data=body, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        self.assertTrue(data["success"])
        self.assertIn("id", data["data"])

    def test_protocol_status(self):
        names = [p["name"] for p in self.bot.protocol_status()]
        self.assertEqual(names, ["onebot11", "onebot12", "satori", "webhook"])


class WebhookTests(unittest.TestCase):
    def test_webhook_delivers_with_signature(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                received.append((dict(self.headers), body))
                self.send_response(204)
                self.end_headers()

        receiver = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=receiver.serve_forever, daemon=True).start()
        port = receiver.server_address[1]
        bot = NekoBot(
            demo=True,
            overrides={
                "protocols": {
                    "webhook": {
                        "enabled": True,
                        "urls": [f"http://127.0.0.1:{port}/hook"],
                        "secret": "s3cret",
                        "event_types": ["message"],
                        "timeout": 3.0,
                        "retries": 1,
                    }
                },
                "admin": {"enabled": False},
            },
        )
        try:
            bot.start()
            bot.act.send("group", 741234567, [{"type": "text", "data": {"text": "hook"}}])
            wait_until(lambda: received, timeout=5)
            headers, body = received[0]
            self.assertEqual(headers.get("X-Nekobot-Event"), "message")
            self.assertTrue(str(headers.get("X-Nekobot-Signature", "")).startswith("sha256="))
            payload = json.loads(body)
            self.assertEqual(payload["event"]["post_type"], "message")
        finally:
            bot.stop()
            receiver.shutdown()
            receiver.server_close()


if __name__ == "__main__":
    unittest.main()
