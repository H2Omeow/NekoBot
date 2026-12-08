"""Tail JSONL events emitted by nekobot-watcher and feed the store."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from .models import Group, Member, Message, User
from .store import Store

log = logging.getLogger("nekobot.ingest")


class WatcherIngest:
    def __init__(self, path: str | os.PathLike[str], store: Store, poll: float = 1.0) -> None:
        self.path = Path(path).expanduser()
        self.store = store
        self.poll = max(0.1, float(poll))
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.lines = 0
        self.errors = 0
        self.last_error = ""
        self.offset = 0

    def start(self) -> "WatcherIngest":
        self.thread = threading.Thread(target=self._run, name="watcher-ingest", daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    # ------------------------------------------------------------------ loop
    def _run(self) -> None:
        inode = None
        handle = None
        while not self.stop_event.is_set():
            try:
                if not self.path.exists():
                    self._close(handle)
                    handle, inode = None, None
                    self.stop_event.wait(self.poll)
                    continue
                st = self.path.stat()
                if handle is None or inode != st.st_ino:
                    self._close(handle)
                    if st.st_size < self.offset:
                        self.offset = 0
                    handle = open(self.path, "r", encoding="utf-8", errors="replace")
                    inode = st.st_ino
                    handle.seek(self.offset)
                else:
                    handle.seek(self.offset)
                line = handle.readline()
                if not line:
                    self.stop_event.wait(self.poll)
                    continue
                self.offset = handle.tell()
                self._handle_line(line)
            except OSError as exc:
                self.errors += 1
                self.last_error = str(exc)
                self._close(handle)
                handle = None
                self.stop_event.wait(self.poll)
        self._close(handle)

    @staticmethod
    def _close(handle: Any) -> None:
        if handle:
            try:
                handle.close()
            except OSError:
                pass

    def _handle_line(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            self.errors += 1
            self.last_error = f"bad json: {exc}"
            return
        if not isinstance(obj, dict):
            return
        self.lines += 1
        kind = str(obj.get("kind") or "message")
        try:
            if kind == "message":
                self.store.add_message(Message.from_json(obj))
            elif kind == "self":
                self.store.set_self(int(obj.get("user_id") or 0), str(obj.get("nickname") or ""))
            elif kind == "group":
                self.store.upsert_group(
                    Group(
                        group_id=int(obj.get("group_id") or 0),
                        group_name=str(obj.get("group_name") or ""),
                        member_count=int(obj.get("member_count") or 0),
                        max_member_count=int(obj.get("max_member_count") or 0),
                    )
                )
            elif kind == "friend":
                self.store.upsert_friend(
                    User(user_id=int(obj.get("user_id") or 0), nickname=str(obj.get("nickname") or ""))
                )
            elif kind == "member":
                member = Member(
                    group_id=int(obj.get("group_id") or 0),
                    user_id=int(obj.get("user_id") or 0),
                    nickname=str(obj.get("nickname") or ""),
                    card=str(obj.get("card") or ""),
                    role=str(obj.get("role") or "member"),
                    join_time=int(obj.get("join_time") or 0),
                    last_sent_time=int(obj.get("last_sent_time") or 0),
                )
                members = self.store.members_list(member.group_id)
                members = [m for m in members if m.user_id != member.user_id] + [member]
                self.store.set_members(member.group_id, members)
            elif kind == "recall":
                self.store.remove_message(int(obj.get("message_id") or 0))
            else:
                self.store.add_message(Message.from_json(obj))
        except (ValueError, TypeError) as exc:
            self.errors += 1
            self.last_error = str(exc)
