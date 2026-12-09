"""OneBot v11 action implementation registry."""

from __future__ import annotations

import time
from typing import Any, Callable

from . import cq
from .act import ActBackend, ActError
from .events import EventBus
from .models import Message, User
from .store import Store


class ActionError(Exception):
    def __init__(self, message: str, retcode: int = 1400) -> None:
        super().__init__(message)
        self.retcode = retcode


Handler = Callable[["ActionContext", dict[str, Any]], Any]


class ActionContext:
    def __init__(self, store: Store, act: ActBackend, bus: EventBus, config: dict[str, Any]) -> None:
        self.store = store
        self.act = act
        self.bus = bus
        self.config = config
        self.post_format = str(config.get("post_format") or "array")


def _int(params: dict, name: str, required: bool = True, default: int = 0) -> int:
    value = params.get(name, default)
    if value is None or value == "":
        if required:
            raise ActionError(f"missing param: {name}")
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ActionError(f"invalid int param: {name}={value!r}") from exc


def _bool(params: dict, name: str, default: bool = False) -> bool:
    value = params.get(name, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in ("1", "true", "yes", "on")
    return bool(value)


def _message(params: dict, key: str = "message") -> list[dict[str, Any]]:
    if "message" not in params and key in params:
        raw = params[key]
        auto_escape = _bool(params, "auto_escape")
        try:
            return cq.to_segments(raw, auto_escape)
        except ValueError as exc:
            raise ActionError(str(exc)) from exc
    raw = params.get("message")
    if raw is None:
        raise ActionError("missing param: message")
    auto_escape = _bool(params, "auto_escape")
    try:
        return cq.to_segments(raw, auto_escape)
    except ValueError as exc:
        raise ActionError(str(exc)) from exc


def _plain(segments: list[dict]) -> str:
    from . import cq

    return cq.plain_text(segments)


def _send(data: Message, ctx: ActionContext) -> dict[str, Any]:
    return {"message_id": data.message_id, "real_id": data.message_id}


class Registry:
    def __init__(self) -> None:
        self.handlers: dict[str, Handler] = {}
        self.meta: dict[str, str] = {}
        self._register_all()

    def add(self, name: str, fn: Handler, doc: str = "") -> None:
        self.handlers[name] = fn
        self.meta[name] = doc

    def list(self) -> dict[str, str]:
        return dict(sorted(self.meta.items()))

    def execute(self, name: str, params: dict[str, Any], ctx: ActionContext) -> Any:
        fn = self.handlers.get(name)
        if fn is None:
            raise ActionError(f"unsupported action: {name}", 1401)
        ctx.store.counters["actions"] += 1
        return fn(ctx, params or {})

    # ---------------------------------------------------------------- setup
    def _register_all(self) -> None:
        r = self.add
        r("get_login_info", self.get_login_info)
        r("get_status", self.get_status)
        r("get_version_info", self.get_version_info)
        r("get_self_info", self.get_self_info)
        r("get_friend_list", self.get_friend_list)
        r("get_group_list", self.get_group_list)
        r("get_group_info", self.get_group_info)
        r("get_group_member_list", self.get_group_member_list)
        r("get_group_member_info", self.get_group_member_info)
        r("get_stranger_info", self.get_stranger_info)
        r("send_private_msg", self.send_private_msg)
        r("send_group_msg", self.send_group_msg)
        r("send_msg", self.send_msg)
        r("delete_msg", self.delete_msg)
        r("get_msg", self.get_msg)
        r("get_forward_msg", self.get_forward_msg)
        r("send_forward_msg", self.send_forward_msg)
        r("send_group_forward_msg", self.send_group_forward_msg)
        r("send_private_forward_msg", self.send_private_forward_msg)
        r("get_group_msg_history", self.get_group_msg_history)
        r("get_friend_msg_history", self.get_friend_msg_history)
        r("can_send_image", self.can_send_image)
        r("can_send_record", self.can_send_record)
        r("get_image", self.get_image)
        r("get_record", self.get_record)
        r("get_file", self.get_file)
        r("set_friend_add_request", self.set_friend_add_request)
        r("set_group_add_request", self.set_group_add_request)
        r("get_group_system_msg", self.get_group_system_msg)
        r("get_group_honor_info", self.get_group_honor_info)
        r("get_group_at_all_remain", self.get_group_at_all_remain)
        r("set_group_ban", self.unsupported)
        r("set_group_whole_ban", self.unsupported)
        r("set_group_admin", self.unsupported)
        r("set_group_card", self.unsupported)
        r("set_group_name", self.unsupported)
        r("set_group_leave", self.unsupported)
        r("set_group_kick", self.unsupported)
        r("set_group_special_title", self.unsupported)
        r("get_cookies", self.get_cookies)
        r("get_csrf_token", self.get_csrf_token)
        r("get_credentials", self.get_credentials)
        r("get_online_clients", self.get_online_clients)
        r("set_online_clients", self.unsupported)
        r("get_robot_share", self.unsupported)
        r("get_group_file_system_info", self.unsupported)
        r("get_group_root_files", self.unsupported)
        r("get_group_files_by_folder", self.unsupported)
        r("upload_group_file", self.unsupported)
        r("delete_group_file", self.unsupported)
        r("create_group_file_folder", self.unsupported)
        r("delete_group_folder", self.unsupported)
        r("get_private_file_url", self.unsupported)
        r("get_group_file_url", self.unsupported)
        r("download_file", self.unsupported)
        r("get_essence_msg_list", self.unsupported)
        r("set_essence_msg", self.unsupported)
        r("delete_essence_msg", self.unsupported)
        r("get_recent_contact", self.get_recent_contact)
        r(".get_recent_contact", self.get_recent_contact)
        r(".get_group_info", self.get_group_info)
        r(".get_group_member_list", self.get_group_member_list)

    # ------------------------------------------------------------- meta/info
    def get_login_info(self, ctx: ActionContext, p: dict) -> dict:
        return {"user_id": ctx.store.self_id, "nickname": ctx.store.nickname}

    def get_self_info(self, ctx: ActionContext, p: dict) -> dict:
        return {"user_id": ctx.store.self_id, "nickname": ctx.store.nickname}

    def get_status(self, ctx: ActionContext, p: dict) -> dict:
        online = bool(ctx.store.self_id)
        return {"online": online, "good": online}

    def get_version_info(self, ctx: ActionContext, p: dict) -> dict:
        from . import __version__

        return {
            "app_name": "NekoBot",
            "app_version": __version__,
            "protocol_version": "v11",
            "nt_protocol": "qmqq desktop-ui",
        }

    def get_friend_list(self, ctx: ActionContext, p: dict) -> list:
        users = ctx.store.friends_list() or ctx.act.list_friends()
        return [u.to_dict() for u in users]

    def get_group_list(self, ctx: ActionContext, p: dict) -> list:
        groups = ctx.store.groups_list() or ctx.act.list_groups()
        return [g.to_dict() for g in groups]

    def get_group_info(self, ctx: ActionContext, p: dict) -> dict:
        gid = _int(p, "group_id")
        for g in ctx.store.groups_list():
            if g.group_id == gid:
                return g.to_dict()
        raise ActionError("group not found", 1404)

    def get_group_member_list(self, ctx: ActionContext, p: dict) -> list:
        gid = _int(p, "group_id")
        members = ctx.store.members_list(gid) or ctx.act.list_members(gid)
        return [m.to_dict() for m in members]

    def get_group_member_info(self, ctx: ActionContext, p: dict) -> dict:
        gid = _int(p, "group_id")
        uid = _int(p, "user_id")
        for m in ctx.store.members_list(gid):
            if m.user_id == uid:
                return m.to_dict()
        raise ActionError("member not found", 1404)

    def get_stranger_info(self, ctx: ActionContext, p: dict) -> dict:
        uid = _int(p, "user_id")
        for u in ctx.store.friends_list():
            if u.user_id == uid:
                return u.to_dict()
        return User(uid).to_dict()

    def get_recent_contact(self, ctx: ActionContext, p: dict) -> list:
        return []

    # --------------------------------------------------------------- sending
    def _send_common(self, ctx: ActionContext, chat_type: str, chat_id: int, p: dict) -> dict:
        segments = _message(p)
        reply_to = None
        rest = []
        for seg in segments:
            if seg.get("type") == "reply":
                try:
                    reply_to = int(seg.get("data", {}).get("id"))
                except (TypeError, ValueError):
                    raise ActionError("reply segment requires id")
            else:
                rest.append(seg)
        try:
            if reply_to is not None:
                text = _plain(rest)
                replier = getattr(ctx.act, "reply_text", None)
                if replier is None:
                    raise ActionError("current backend does not support reply", 1401)
                try:
                    msg = replier(reply_to, text)
                except Exception as exc:  # quote failed (e.g. synthetic event) -> plain fallback
                    import logging

                    logging.getLogger("nekobot.actions").warning(
                        "reply to %s failed (%s); falling back to plain message", reply_to, exc
                    )
                    msg = ctx.act.send(chat_type, chat_id, rest or segments)
                if rest and _plain(rest) != text:
                    pass
            else:
                msg = ctx.act.send(chat_type, chat_id, segments)
        except ActError as exc:
            raise ActionError(str(exc), exc.retcode) from exc
        return _send(msg, ctx)

    def send_private_msg(self, ctx: ActionContext, p: dict) -> dict:
        return self._send_common(ctx, "private", _int(p, "user_id"), p)

    def send_group_msg(self, ctx: ActionContext, p: dict) -> dict:
        return self._send_common(ctx, "group", _int(p, "group_id"), p)

    def send_msg(self, ctx: ActionContext, p: dict) -> dict:
        mtype = str(p.get("message_type") or "").lower()
        if mtype not in ("private", "group"):
            if "group_id" in p:
                mtype = "group"
            elif "user_id" in p:
                mtype = "private"
            else:
                raise ActionError("message_type or group_id/user_id required")
        if mtype == "group":
            return self._send_common(ctx, "group", _int(p, "group_id"), p)
        return self._send_common(ctx, "private", _int(p, "user_id"), p)

    def delete_msg(self, ctx: ActionContext, p: dict) -> dict:
        mid = _int(p, "message_id")
        msg = ctx.store.get_message(mid)
        try:
            ok = ctx.act.recall(mid)
        except ActError as exc:
            raise ActionError(str(exc), exc.retcode) from exc
        if ok and msg is not None:
            notice = {
                "time": int(__import__("time").time()),
                "self_id": ctx.store.self_id,
                "post_type": "notice",
                "notice_type": "group_recall" if msg.chat_type == "group" else "friend_recall",
                "message_id": mid,
                "operator_id": ctx.store.self_id,
            }
            if msg.chat_type == "group":
                notice["group_id"] = msg.chat_id
            else:
                notice["user_id"] = msg.sender.user_id or msg.chat_id
            notice["target_id"] = msg.sender.user_id
            ctx.bus.emit(notice)
        return {"message_id": mid, "recalled": bool(ok)}

    def get_msg(self, ctx: ActionContext, p: dict) -> dict:
        mid = _int(p, "message_id")
        msg = ctx.store.get_message(mid)
        if msg is None:
            raise ActionError("message not found", 1404)
        data = msg.message_dict(ctx.post_format)
        if msg.chat_type == "group":
            data["group_id"] = msg.chat_id
        return data

    def _forward_message(self, ctx: ActionContext, p: dict) -> dict:
        nodes = p.get("messages") or p.get("nodes") or []
        if not isinstance(nodes, list) or not nodes:
            raise ActionError("messages must be a non-empty array")
        segments: list[dict] = [{"type": "forward", "data": {"content": nodes, "id": str(ctx.store.next_id())}}]
        chat_type = "group" if "group_id" in p else "private"
        chat_id = _int(p, "group_id" if chat_type == "group" else "user_id")
        forwarder = getattr(ctx.act, "send_forward", None)
        try:
            if forwarder is not None:
                import time as _time

                count = forwarder(chat_type, chat_id, nodes)
                me = User(user_id=ctx.store.self_id, nickname=ctx.store.nickname)
                msg = Message(
                    message_id=ctx.store.next_id(),
                    chat_type=chat_type,
                    chat_id=chat_id,
                    sender=me,
                    time=int(_time.time()),
                    segments=segments,
                    raw_message=cq.to_cq(segments),
                    seq=0,
                    is_self=True,
                    extra={"engine": "ui", "forward_nodes": count},
                )
                ctx.store.add_message(msg)
                ctx.store.counters["messages_out"] += 1
            else:
                msg = ctx.act.send(chat_type, chat_id, segments)
        except ActError as exc:
            raise ActionError(str(exc), exc.retcode) from exc
        return _send(msg, ctx)

    def send_forward_msg(self, ctx: ActionContext, p: dict) -> dict:
        return self._forward_message(ctx, p)

    def send_group_forward_msg(self, ctx: ActionContext, p: dict) -> dict:
        return self._forward_message(ctx, p)

    def send_private_forward_msg(self, ctx: ActionContext, p: dict) -> dict:
        return self._forward_message(ctx, p)

    def get_forward_msg(self, ctx: ActionContext, p: dict) -> dict:
        mid = _int(p, "message_id")
        msg = ctx.store.get_message(mid)
        if msg is None:
            raise ActionError("message not found", 1404)
        for seg in msg.segments:
            if seg.get("type") == "forward":
                return {"messages": seg.get("data", {}).get("content", [])}
        raise ActionError("not a forward message", 1404)

    # --------------------------------------------------------------- history
    def _history(self, ctx: ActionContext, chat_type: str, chat_id: int, p: dict) -> dict:
        count = max(1, min(_int(p, "count", required=False, default=20), 200))
        seq = _int(p, "message_seq", required=False, default=0)
        reverse = _bool(p, "reverseOrder", default=False)
        msgs = ctx.store.history(chat_type, chat_id, count=count, message_seq=seq, reverse=reverse)
        return {"messages": [m.message_dict(ctx.post_format) for m in msgs]}

    def get_group_msg_history(self, ctx: ActionContext, p: dict) -> dict:
        return self._history(ctx, "group", _int(p, "group_id"), p)

    def get_friend_msg_history(self, ctx: ActionContext, p: dict) -> dict:
        return self._history(ctx, "private", _int(p, "user_id"), p)

    # ------------------------------------------------------------- media/files
    def can_send_image(self, ctx: ActionContext, p: dict) -> dict:
        return {"yes": True}

    def can_send_record(self, ctx: ActionContext, p: dict) -> dict:
        return {"yes": True}

    def get_image(self, ctx: ActionContext, p: dict) -> dict:
        file = str(p.get("file") or "")
        if not file:
            raise ActionError("missing param: file")
        return {"file": file, "url": file if file.startswith(("http://", "https://")) else "", "base64": ""}

    def get_record(self, ctx: ActionContext, p: dict) -> dict:
        file = str(p.get("file") or "")
        if not file:
            raise ActionError("missing param: file")
        return {"file": file, "base64": ""}

    def get_file(self, ctx: ActionContext, p: dict) -> dict:
        file_id = str(p.get("file_id") or p.get("file") or "")
        if not file_id:
            raise ActionError("missing param: file_id")
        return {"file": file_id, "base64": ""}

    # ------------------------------------------------------------- requests
    def set_friend_add_request(self, ctx: ActionContext, p: dict) -> dict:
        raise ActionError("friend requests are not available in client mode", 1401)

    def set_group_add_request(self, ctx: ActionContext, p: dict) -> dict:
        raise ActionError("group requests are not available in client mode", 1401)

    def get_group_system_msg(self, ctx: ActionContext, p: dict) -> dict:
        return {"invited_requests": [], "add_requests": [], "invited_requests_count": 0, "add_requests_count": 0}

    def get_group_honor_info(self, ctx: ActionContext, p: dict) -> dict:
        return {"group_id": _int(p, "group_id"), "current_talkative": {"user_id": 0, "nickname": "", "avatar": "", "day_count": 0, "description": ""}, "talkative_list": [], "performer_list": [], "legend_list": [], "strong_newbie_list": [], "emotion_list": []}

    def get_group_at_all_remain(self, ctx: ActionContext, p: dict) -> dict:
        return {"can_at_all": True, "remain_at_all_count_for_group": 20, "remain_at_all_count_for_uin": 20}

    # ---------------------------------------------------------------- stubs
    def unsupported(self, ctx: ActionContext, p: dict) -> dict:
        raise ActionError("action not supported by real-client backend", 1401)

    def get_cookies(self, ctx: ActionContext, p: dict) -> dict:
        return {"cookies": ""}

    def get_csrf_token(self, ctx: ActionContext, p: dict) -> dict:
        return {"token": 0}

    def get_credentials(self, ctx: ActionContext, p: dict) -> dict:
        return {"cookies": "", "csrf_token": 0, "token": 0}

    def get_online_clients(self, ctx: ActionContext, p: dict) -> dict:
        return {"clients": []}


REGISTRY = Registry()
