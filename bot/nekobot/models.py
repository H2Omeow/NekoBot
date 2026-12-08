"""Data models for NekoBot (OneBot v11 shaped)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from . import cq


@dataclass
class User:
    user_id: int
    nickname: str = ""
    sex: str = "unknown"
    age: int = 0
    card: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "nickname": self.nickname,
            "sex": self.sex,
            "age": self.age,
        }

    @classmethod
    def from_json(cls, obj: dict[str, Any]) -> "User":
        return cls(
            user_id=int(obj.get("user_id") or 0),
            nickname=str(obj.get("nickname") or ""),
            sex=str(obj.get("sex") or "unknown"),
            age=int(obj.get("age") or 0),
            card=str(obj.get("card") or ""),
        )


@dataclass
class Group:
    group_id: int
    group_name: str = ""
    member_count: int = 0
    max_member_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "group_name": self.group_name,
            "member_count": self.member_count,
            "max_member_count": self.max_member_count,
        }


@dataclass
class Member:
    group_id: int
    user_id: int
    nickname: str = ""
    card: str = ""
    role: str = "member"  # owner | admin | member
    join_time: int = 0
    last_sent_time: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "user_id": self.user_id,
            "nickname": self.nickname,
            "card": self.card,
            "sex": "unknown",
            "age": 0,
            "area": "",
            "join_time": self.join_time,
            "last_sent_time": self.last_sent_time,
            "level": "1",
            "role": self.role,
            "unfriendly": False,
            "title": "",
            "title_expire_time": 0,
            "card_changeable": False,
        }


@dataclass
class Message:
    message_id: int
    chat_type: str  # private | group
    chat_id: int
    sender: User
    time: int
    segments: list[dict[str, Any]]
    raw_message: str = ""
    seq: int = 0
    is_self: bool = False
    extra: dict[str, Any] = field(default_factory=dict)
    deleted: bool = False

    # ------------------------------------------------------------------
    def message_dict(self, post_format: str = "array") -> dict[str, Any]:
        segments = list(self.segments)
        reply_to = self.extra.get("reply_to")
        if reply_to:
            segments = [{"type": "reply", "data": {"id": str(reply_to)}}] + segments
        if post_format == "array":
            message: Any = segments
        else:
            prefix = f"[CQ:reply,id={reply_to}]" if reply_to else ""
            message = prefix + cq.to_cq(self.segments)
        return {
            "message_id": self.message_id,
            "real_id": self.message_id,
            "time": self.time,
            "message_type": self.chat_type,
            "message": message,
            "raw_message": self.raw_message or cq.to_cq(self.segments),
            "sender": {
                "user_id": self.sender.user_id,
                "nickname": self.sender.nickname,
                "card": self.sender.card,
                "sex": self.sender.sex,
                "age": self.sender.age,
                "role": "member",
            },
            "font": 0,
            "post_type": "message",
            "sub_type": "friend" if self.chat_type == "private" else "normal",
        }

    def event(self, self_id: int, post_format: str = "array", sent: bool = False) -> dict[str, Any]:
        base = self.message_dict(post_format)
        base["self_id"] = self_id
        if self.chat_type == "group":
            base["group_id"] = self.chat_id
            base["anonymous"] = None
        else:
            base["user_id"] = self.sender.user_id if not self.is_self else self.chat_id
        if sent:
            base["post_type"] = "message_sent"
        return base

    @classmethod
    def from_json(cls, obj: dict[str, Any]) -> "Message":
        sender = obj.get("sender") or {}
        return cls(
            message_id=int(obj.get("message_id") or obj.get("id") or 0),
            chat_type=str(obj.get("chat_type") or "private"),
            chat_id=int(obj.get("chat_id") or 0),
            sender=User.from_json(sender if isinstance(sender, dict) else {}),
            time=int(obj.get("time") or int(time.time())),
            segments=list(obj.get("segments") or []),
            raw_message=str(obj.get("raw_message") or "") or cq.to_cq(list(obj.get("segments") or [])),
            seq=int(obj.get("seq") or 0),
            is_self=bool(obj.get("is_self")),
            extra=dict(obj.get("extra") or {}),
        )
