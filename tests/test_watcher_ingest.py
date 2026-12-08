import json
import tempfile
import time
import unittest
from pathlib import Path

from nekobot.actions import REGISTRY, ActionContext
from nekobot.act import MockAct
from nekobot.events import EventBus
from nekobot.store import Store
from nekobot.watcher_ingest import WatcherIngest


def wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class IngestTests(unittest.TestCase):
    def test_ingest_messages_and_self(self):
        lines = [
            {"kind": "self", "user_id": 42, "nickname": "Bot"},
            {
                "kind": "message",
                "chat_type": "group",
                "chat_id": 100,
                "message_id": 11,
                "time": 1700000000,
                "direction": 0,
                "sender": {"user_id": 7, "nickname": "Alice"},
                "segments": [{"type": "text", "data": {"text": "hi"}}],
                "raw_message": "hi",
                "seq": 5,
            },
            {
                "kind": "message",
                "chat_type": "private",
                "chat_id": 1002,
                "message_id": 12,
                "time": 1700000001,
                "direction": 1,
                "sender": {"user_id": 1002, "nickname": "Bob"},
                "segments": [{"type": "text", "data": {"text": "yo"}}],
                "raw_message": "yo",
                "seq": 6,
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "events.jsonl"
            path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
            store = Store(1, "Bot")
            bus = EventBus()
            events = []
            bus.subscribe(events.append)
            store.subscribe(bus.emit)
            ingest = WatcherIngest(path, store, poll=0.05).start()
            try:
                self.assertTrue(wait_for(lambda: ingest.lines >= 3), f"lines={ingest.lines}")
                self.assertEqual(store.self_id, 42)
                self.assertEqual(store.nickname, "Bot")
                self.assertIsNotNone(store.get_message(11))
                self.assertIsNotNone(store.get_message(12))
                self.assertEqual(store.get_message(11).sender.nickname, "Alice")
                self.assertGreaterEqual(len([e for e in events if e.get("post_type") == "message"]), 2)
            finally:
                ingest.stop()


class NoticeTests(unittest.TestCase):
    def test_delete_emits_recall_notice(self):
        store = Store(9, "Bot")
        act = MockAct(store)
        bus = EventBus()
        ctx = ActionContext(store, act, bus, {"post_format": "array"})
        events = []
        bus.subscribe(events.append)
        store.subscribe(bus.emit)
        sent = REGISTRY.execute("send_group_msg", {"group_id": 5, "message": "bye"}, ctx)
        REGISTRY.execute("delete_msg", {"message_id": sent["message_id"]}, ctx)
        notices = [e for e in events if e.get("post_type") == "notice"]
        self.assertTrue(notices)
        self.assertEqual(notices[-1]["notice_type"], "group_recall")
        self.assertEqual(notices[-1]["message_id"], sent["message_id"])


if __name__ == "__main__":
    unittest.main()
