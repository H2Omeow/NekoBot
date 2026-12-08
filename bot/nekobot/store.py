"""In-memory state store (messages, chats, members, self info)."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from typing import Any, Callable, Iterable

from .models import Group, Member, Message, User

MAX_MESSAGES = 20000


class Snowflake:
    """Simple monotonic message id generator (millisecond based)."""

    def __init__(self, worker: int = 1) -> None:
        self.worker = worker & 0x3FF
        self.last_ms = 0
        self.seq = 0
        self._lock = threading.Lock()

    def next(self) -> int:
        with self._lock:
            ms = int(time.time() * 1000)
            if ms == self.last_ms:
                self.seq = (self.seq + 1) & 0xFFF
                if self.seq == 0:
                    while int(time.time() * 1000) <= ms:
                        time.sleep(0.001)
                    ms = int(time.time() * 1000)
            else:
                self.seq = 0
            self.last_ms = ms
            return (ms << 22) | (self.worker << 12) | self.seq


class Store:
    """Thread-safe runtime state."""

    def __init__(self, self_id: int = 0, nickname: str = "NekoBot") -> None:
        self.lock = threading.RLock()
        self.self_id = self_id
        self.nickname = nickname
        self.messages: "OrderedDict[int, Message]" = OrderedDict()
        self.by_chat: dict[tuple[str, int], deque[int]] = {}
        self.groups: dict[int, Group] = {}
        self.friends: dict[int, User] = {}
        self.members: dict[int, list[Member]] = {}
        self.snowflake = Snowflake()
        self.started_at = time.time()
        self.listeners: list[Callable[[dict], None]] = []
        self.counters = {
            "messages_in": 0,
            "messages_out": 0,
            "events": 0,
            "actions": 0,
            "errors": 0,
        }

    # ---------------------------------------------------------------- events
    def subscribe(self, fn: Callable[[dict], None]) -> None:
        with self.lock:
            self.listeners.append(fn)

    def _emit(self, event: dict) -> None:
        with self.lock:
            self.counters["events"] += 1
            listeners = list(self.listeners)
        for fn in listeners:
            try:
                fn(event)
            except Exception:
                pass

    # ---------------------------------------------------------------- chats
    def set_self(self, user_id: int, nickname: str = "") -> None:
        with self.lock:
            self.self_id = int(user_id)
            if nickname:
                self.nickname = nickname

    def upsert_group(self, group: Group) -> None:
        with self.lock:
            self.groups[group.group_id] = group

    def upsert_friend(self, user: User) -> None:
        with self.lock:
            self.friends[user.user_id] = user

    def set_members(self, group_id: int, members: Iterable[Member]) -> None:
        with self.lock:
            self.members[group_id] = list(members)

    def groups_list(self) -> list[Group]:
        with self.lock:
            return list(self.groups.values())

    def friends_list(self) -> list[User]:
        with self.lock:
            return list(self.friends.values())

    def members_list(self, group_id: int) -> list[Member]:
        with self.lock:
            return list(self.members.get(group_id, []))

    # -------------------------------------------------------------- messages
    def next_id(self) -> int:
        return self.snowflake.next()

    def add_message(self, msg: Message, emit: bool = True) -> bool:
        """Insert a message; returns False when message_id already known."""
        with self.lock:
            if msg.message_id in self.messages:
                return False
            self.messages[msg.message_id] = msg
            key = (msg.chat_type, msg.chat_id)
            dq = self.by_chat.setdefault(key, deque())
            dq.append(msg.message_id)
            if len(dq) > MAX_MESSAGES:
                old = dq.popleft()
                self.messages.pop(old, None)
            self.counters["messages_in"] += 1
        if emit:
            self._emit(msg.event(self.self_id))
        return True

    def get_message(self, message_id: int) -> Message | None:
        with self.lock:
            return self.messages.get(int(message_id))

    def history(
        self,
        chat_type: str,
        chat_id: int,
        count: int = 20,
        message_seq: int = 0,
        reverse: bool = False,
    ) -> list[Message]:
        with self.lock:
            dq = self.by_chat.get((chat_type, int(chat_id)))
            if not dq:
                return []
            ids = list(dq)
            msgs = [self.messages[i] for i in ids if i in self.messages]
        if message_seq:
            kept = [m for m in msgs if (m.seq < message_seq if reverse else m.seq > message_seq)]
            if reverse:
                kept = [m for m in kept if m.seq < message_seq]
            msgs = [m for m in msgs if m in kept]
        if reverse:
            msgs = msgs[::-1]
        return msgs[-count:] if not reverse else msgs[:count]

    def remove_message(self, message_id: int) -> bool:
        with self.lock:
            msg = self.messages.get(int(message_id))
            if not msg:
                return False
            msg.deleted = True
            return True

    def stats(self) -> dict[str, Any]:
        with self.lock:
            return {
                "self_id": self.self_id,
                "nickname": self.nickname,
                "started_at": int(self.started_at),
                "uptime": int(time.time() - self.started_at),
                "messages": len(self.messages),
                "chats": len(self.by_chat),
                "groups": len(self.groups),
                "friends": len(self.friends),
                "counters": dict(self.counters),
            }
