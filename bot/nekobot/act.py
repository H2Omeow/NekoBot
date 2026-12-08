"""Action backend abstraction and the built-in mock backend."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Any

from . import cq
from .models import Group, Member, Message, User
from .store import Store


class ActError(Exception):
    def __init__(self, message: str, retcode: int = 1400) -> None:
        super().__init__(message)
        self.retcode = retcode


class ActBackend(ABC):
    """Everything NekoBot needs to do in the real client.

    The mock backend implements it in memory; the UI backend will implement the
    same contract over AT-SPI/XTest once that layer lands.
    """

    name = "base"
    supports_recall = False
    supports_send = False

    @abstractmethod
    def send(self, chat_type: str, chat_id: int, segments: list[dict[str, Any]]) -> Message:
        ...

    @abstractmethod
    def reply_text(self, message_id: int, text: str) -> Message:
        target = self.store.get_message(int(message_id))
        if target is None:
            raise ActError("message not found", 1404)
        msg = Message(
            message_id=self.store.next_id(),
            chat_type=target.chat_type,
            chat_id=target.chat_id,
            sender=User(user_id=self.store.self_id, nickname=self.store.nickname),
            time=int(__import__("time").time()),
            segments=[{"type": "text", "data": {"text": text}}],
            raw_message=text,
            seq=0,
            is_self=True,
            extra={"engine": "mock", "reply_to": int(message_id)},
        )
        self.sent.append({"chat_type": msg.chat_type, "chat_id": msg.chat_id, "text": text, "reply_to": int(message_id)})
        self.store.add_message(msg)
        return msg

    def recall(self, message_id: int) -> bool:
        ...

    def health(self) -> dict[str, Any]:
        return {"backend": self.name, "ok": True}

    def list_groups(self) -> list[Group]:
        return []

    def list_friends(self) -> list[User]:
        return []

    def list_members(self, group_id: int) -> list[Member]:
        return []


class MockAct(ActBackend):
    """Offline backend used for tests, demos and protocol development."""

    name = "mock"
    supports_recall = True
    supports_send = True

    def __init__(self, store: Store, post_format: str = "array", report_self: bool = False) -> None:
        self.store = store
        self.post_format = post_format
        self.report_self = report_self
        self.sent: list[int] = []

    def send(self, chat_type: str, chat_id: int, segments: list[dict[str, Any]]) -> Message:
        if chat_type not in ("private", "group"):
            raise ActError(f"invalid chat_type: {chat_type}")
        me = User(self.store.self_id, self.store.nickname)
        message_id = self.store.next_id()
        msg = Message(
            message_id=message_id,
            chat_type=chat_type,
            chat_id=int(chat_id),
            sender=me,
            time=int(time.time()),
            segments=cq.segments_for_storage(segments),
            raw_message=cq.to_cq(segments),
            seq=0,
            is_self=True,
        )
        self.store.add_message(msg, emit=not self.report_self)
        self.sent.append(message_id)
        self.store.counters["messages_out"] += 1
        if self.report_self:
            msg.event(self.store.self_id, self.post_format, sent=True)
        return msg

    def reply_text(self, message_id: int, text: str) -> Message:
        target = self.store.get_message(int(message_id))
        if target is None:
            raise ActError("message not found", 1404)
        msg = Message(
            message_id=self.store.next_id(),
            chat_type=target.chat_type,
            chat_id=target.chat_id,
            sender=User(user_id=self.store.self_id, nickname=self.store.nickname),
            time=int(__import__("time").time()),
            segments=[{"type": "text", "data": {"text": text}}],
            raw_message=text,
            seq=0,
            is_self=True,
            extra={"engine": "mock", "reply_to": int(message_id)},
        )
        self.sent.append({"chat_type": msg.chat_type, "chat_id": msg.chat_id, "text": text, "reply_to": int(message_id)})
        self.store.add_message(msg)
        return msg

    def recall(self, message_id: int) -> bool:
        ok = self.store.remove_message(int(message_id))
        if not ok:
            raise ActError("message not found", 1404)
        return ok
