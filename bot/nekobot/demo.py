"""Seed deterministic demo data for development and screenshots."""

from __future__ import annotations

import time

from .models import Group, Member, Message, User
from .store import Store


def seed(store: Store) -> None:
    store.set_self(3057123456, "NekoBot")
    store.upsert_group(Group(741234567, "示例·技术交流群", 5, 200))
    store.upsert_group(Group(745678901, "示例·日常闲聊", 3, 200))
    store.upsert_friend(User(2770000111, "阿狸", age=17))
    store.upsert_friend(User(2880000222, "小满"))
    store.set_members(
        741234567,
        [
            Member(741234567, 3057123456, "NekoBot", role="owner", last_sent_time=int(time.time())),
            Member(741234567, 2770000111, "阿狸", card="群友-阿狸", role="admin"),
            Member(741234567, 2880000222, "小满", role="member"),
            Member(741234567, 2990000333, "路人甲", role="member"),
            Member(741234567, 2000000001, "潜水的猫", role="member"),
        ],
    )
    store.set_members(
        745678901,
        [
            Member(745678901, 3057123456, "NekoBot", role="owner"),
            Member(745678901, 2770000111, "阿狸", role="member"),
            Member(745678901, 2880000222, "小满", role="member"),
        ],
    )
    now = int(time.time())
    history: list[tuple[str, int, int, str, list[dict]]] = [
        ("group", 741234567, 2770000111, "阿狸", [{"type": "text", "data": {"text": "有人试过 NekoBot 的 OneBot 接口吗？"}}]),
        ("group", 741234567, 2880000222, "小满", [{"type": "at", "data": {"qq": "3057123456"}}, {"type": "text", "data": {"text": " 帮我看下今天的构建结果"}}]),
        ("group", 741234567, 3057123456, "NekoBot", [{"type": "text", "data": {"text": "收到，我查一下。"}}]),
        ("group", 741234567, 2770000111, "阿狸", [{"type": "image", "data": {"file": "screenshot.png", "url": ""}}]),
        ("group", 741234567, 2880000222, "小满", [{"type": "reply", "data": {"id": "0"}}, {"type": "text", "data": {"text": "这张图里看起来是配置问题。"}}]),
        ("group", 741234567, 2990000333, "路人甲", [{"type": "text", "data": {"text": "我还以为只有我会遇到这个报错。"}}]),
        ("group", 741234567, 2000000001, "潜水的猫", [{"type": "face", "data": {"id": "14"}}]),
        ("group", 745678901, 2880000222, "小满", [{"type": "text", "data": {"text": "晚上好，今天还加班吗？"}}]),
        ("group", 745678901, 2770000111, "阿狸", [{"type": "text", "data": {"text": "已经下班了，准备吃饭。"}}]),
        ("private", 2770000111, 2770000111, "阿狸", [{"type": "text", "data": {"text": "帮我在群里复述一下刚才的结论。"}}]),
        ("private", 3057123456, 2770000111, "NekoBot", [{"type": "text", "data": {"text": "好，回头我贴出来。"}}]),
    ]
    total = len(history)
    for i, (kind, cid, uid, nick, segs) in enumerate(history):
        is_self = uid == 3057123456
        msg = Message(
            message_id=store.next_id(),
            chat_type=kind,
            chat_id=cid,
            sender=User(uid, nick),
            time=now - (total - i) * 90,
            segments=segs,
            raw_message="",
            seq=i,
            is_self=is_self,
        )
        store.add_message(msg, emit=False)
