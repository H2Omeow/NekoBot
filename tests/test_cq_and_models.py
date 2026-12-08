import unittest

from nekobot import cq
from nekobot.models import Message, User


class CqTests(unittest.TestCase):
    def test_roundtrip_escapes(self):
        text = "a,b [x] & y"
        segs = [cq.text_seg(text), cq.at_seg(42)]
        encoded = cq.to_cq(segs)
        self.assertIn("&#44;", encoded)
        parsed = cq.parse_cq(encoded)
        self.assertEqual(parsed[0]["data"]["text"], text)
        self.assertEqual(parsed[1], {"type": "at", "data": {"qq": "42"}})

    def test_array_input(self):
        segs = cq.to_segments([{"type": "text", "data": {"text": "hi"}}, {"type": "face", "data": {"id": 14}}])
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[1]["data"]["id"], 14)

    def test_unknown_segment_rejected(self):
        with self.assertRaises(ValueError):
            cq.to_segments([{"type": 123}])

    def test_message_event_shape(self):
        msg = Message(7, "group", 99, User(5, "alice"), 1700000000, [cq.text_seg("hello")])
        event = msg.event(4242)
        self.assertEqual(event["post_type"], "message")
        self.assertEqual(event["message_type"], "group")
        self.assertEqual(event["group_id"], 99)
        self.assertEqual(event["self_id"], 4242)
        self.assertEqual(event["message"], [{"type": "text", "data": {"text": "hello"}}])


if __name__ == "__main__":
    unittest.main()
