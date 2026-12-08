import unittest

from nekobot.actions import REGISTRY, ActionContext, ActionError
from nekobot.act import MockAct
from nekobot.events import EventBus
from nekobot.store import Store


class StoreActionTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(1000, "Neko")
        self.act = MockAct(self.store)
        self.bus = EventBus()
        self.ctx = ActionContext(self.store, self.act, self.bus, {"post_format": "array"})
        self.events = []
        self.bus.subscribe(self.events.append)
        self.store.subscribe(self.bus.emit)

    def test_send_and_get_message(self):
        res = REGISTRY.execute("send_group_msg", {"group_id": 10, "message": "hi [CQ:at,qq=2]"}, self.ctx)
        mid = res["message_id"]
        msg = REGISTRY.execute("get_msg", {"message_id": mid}, self.ctx)
        self.assertEqual(msg["group_id"], 10)
        self.assertEqual(msg["message"][1]["data"]["qq"], "2")
        self.assertEqual(self.events[-1]["post_type"], "message")

    def test_delete_msg(self):
        res = REGISTRY.execute("send_private_msg", {"user_id": 7, "message": "bye"}, self.ctx)
        REGISTRY.execute("delete_msg", {"message_id": res["message_id"]}, self.ctx)
        self.assertTrue(self.store.get_message(res["message_id"]).deleted)

    def test_history_order(self):
        for i in range(3):
            REGISTRY.execute("send_group_msg", {"group_id": 1, "message": f"m{i}"}, self.ctx)
        hist = REGISTRY.execute("get_group_msg_history", {"group_id": 1, "count": 2}, self.ctx)["messages"]
        self.assertEqual([m["raw_message"] for m in hist], ["m1", "m2"])

    def test_reply_segment_dispatch(self):
        target = REGISTRY.execute("send_group_msg", {"group_id": 10, "message": "原消息"}, self.ctx)
        res = REGISTRY.execute(
            "send_group_msg",
            {
                "group_id": 10,
                "message": [
                    {"type": "reply", "data": {"id": str(target["message_id"])}},
                    {"type": "text", "data": {"text": "收到"}},
                ],
            },
            self.ctx,
        )
        msg = REGISTRY.execute("get_msg", {"message_id": res["message_id"]}, self.ctx)
        self.assertEqual(msg["message"][0]["type"], "reply")
        self.assertEqual(msg["message"][0]["data"]["id"], str(target["message_id"]))
        self.assertEqual(self.act.sent[-1]["reply_to"], target["message_id"])

    def test_unknown_action(self):
        with self.assertRaises(ActionError) as ctx:
            REGISTRY.execute("nope", {}, self.ctx)
        self.assertEqual(ctx.exception.retcode, 1401)

    def test_group_list_and_member_actions(self):
        from nekobot.models import Group, Member

        self.store.upsert_group(Group(5, "g", 2))
        self.store.set_members(5, [Member(5, 1, "a", role="owner"), Member(5, 2, "b")])
        self.assertEqual(REGISTRY.execute("get_group_list", {}, self.ctx)[0]["group_id"], 5)
        members = REGISTRY.execute("get_group_member_list", {"group_id": 5}, self.ctx)
        self.assertEqual({m["user_id"] for m in members}, {1, 2})


if __name__ == "__main__":
    unittest.main()
