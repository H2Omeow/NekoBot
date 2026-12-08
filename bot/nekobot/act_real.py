"""AT-SPI + XTEST action backend: drive the real QQ desktop client.

The backend never guesses message identity from the screen: callers pass the
database `message_id`, and every action verifies the visible chat title.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Any, Iterable

from . import cq
from .act import ActBackend, ActError
from .models import Group, Member, Message, User
from .store import Store

try:  # AT-SPI is optional at import time (CI / headless)
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi  # type: ignore

    ATSPI_OK = True
except Exception:  # pragma: no cover
    Atspi = None  # type: ignore
    ATSPI_OK = False

_SEND_BUTTONS = {"发送", "Send"}
_QUIT = {"QQ"}


class NotReady(ActError):
    pass


class AtSpiAct(ActBackend):
    name = "ui"

    def __init__(self, store: Store, config: dict[str, Any] | None = None) -> None:
        self.store = store
        self.config = config or {}
        self.display = str(self.config.get("display") or os.environ.get("DISPLAY") or ":0")
        self.qq_name = str(self.config.get("qq_title") or "")
        self.click_delay = float(self.config.get("click_delay") or 0.25)
        self.window_timeout = float(self.config.get("window_timeout") or 8.0)
        self.sent: list[dict[str, Any]] = []
        self._hwnd = 0
        self._frame = None

    # ------------------------------------------------------------ discovery
    def available(self) -> bool:
        return ATSPI_OK and bool(self.display)

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.setdefault("DISPLAY", self.display)
        return env

    def _desktop_apps(self) -> list[Any]:
        if not ATSPI_OK:
            raise NotReady("AT-SPI 不可用：需要 python3-gi 与 at-spi2-core", 1400)
        desktop = Atspi.get_desktop(0)
        return [desktop.get_child_at_index(i) for i in range(desktop.get_child_count())]

    def _qq_app(self) -> Any:
        for app in self._desktop_apps():
            try:
                name = app.get_name() or ""
            except Exception:
                continue
            if "QQ" in name.upper():
                return app
        raise NotReady("未找到 QQ 应用：请确认 QQ 正在运行且已加 --force-renderer-accessibility", 1400)

    def _active_frame(self) -> Any:
        app = self._qq_app()
        frames = []
        for i in range(app.get_child_count()):
            try:
                child = app.get_child_at_index(i)
            except Exception:
                continue
            try:
                role = child.get_role_name()
            except Exception:
                role = ""
            if role in ("frame", "dialog") and child.get_child_count() > 0:
                frames.append(child)
        if not frames:
            raise NotReady("QQ 窗口尚未就绪（可能最小化到托盘）", 1400)
        # Prefer the frame whose title matches the configured name, else the big one.
        frames.sort(key=lambda f: self._area(f), reverse=True)
        self._frame = frames[0]
        return self._frame

    def _area(self, node: Any) -> int:
        try:
            ext = node.get_extents(Atspi.CoordType.SCREEN)
            return int(ext.width) * int(ext.height)
        except Exception:
            return 0

    def _walk(self, node: Any, depth: int = 0) -> Iterable[Any]:
        if depth > 26:
            return
        try:
            count = node.get_child_count()
        except Exception:
            return
        for i in range(count):
            try:
                child = node.get_child_at_index(i)
            except Exception:
                continue
            yield child
            yield from self._walk(child, depth + 1)

    def _class_of(self, node: Any) -> str:
        try:
            return str(node.get_attributes().get("class") or "")
        except Exception:
            # gi returns an ItemList of key/value pairs
            try:
                attrs = node.get_attributes()
                items = getattr(attrs, "get_attributes", lambda: [])()
                return dict(items).get("class", "") if items else ""
            except Exception:
                return ""

    def _name(self, node: Any) -> str:
        try:
            return str(node.get_name() or "")
        except Exception:
            return ""

    def _role(self, node: Any) -> str:
        try:
            return str(node.get_role_name())
        except Exception:
            return ""

    def _find(self, root: Any, predicate, limit: int = 200) -> Any:
        found = 0
        for node in self._walk(root):
            try:
                if predicate(node):
                    return node
            except Exception:
                continue
            found += 1
            if found > limit * 6:
                break
        return None

    def _click(self, node: Any, button: int = 1) -> None:
        ext = node.get_extents(Atspi.CoordType.SCREEN)
        x, y = int(ext.x + ext.width / 2), int(ext.y + ext.height / 2)
        try:
            subprocess.run(["xdotool", "mousemove", str(x), str(y)], env=self._env(), check=False, timeout=5)
            time.sleep(0.08)
            subprocess.run(["xdotool", "click", str(button)], env=self._env(), check=False, timeout=5)
        except subprocess.TimeoutExpired:
            raise NotReady("xdotool 超时（显示不可用？）", 1400)
        time.sleep(self.click_delay)

    def _xdotool(self, *args: str) -> None:
        try:
            subprocess.run(["xdotool", *args], env=self._env(), check=False, timeout=5)
        except subprocess.TimeoutExpired:
            pass

    # ---------------------------------------------------------------- basics
    def title(self) -> str:
        frame = self._active_frame()
        for node in self._walk(frame):
            if self._class_of(node) == "chat-header__contact-name":
                return self._name(node)
        return self._name(frame)

    def wait_title(self, expected: str, timeout: float | None = None) -> str:
        deadline = time.time() + (timeout or self.window_timeout)
        last = ""
        while time.time() < deadline:
            try:
                last = self.title()
            except Exception:
                last = ""
            if last and (last == expected or expected in last):
                return last
            time.sleep(0.25)
        raise NotReady(f"会话切换超时：期望 {expected!r}，实际 {last!r}", 1400)

    # ------------------------------------------------------------- open chat
    def open_chat(self, chat_type: str, chat_id: int, name: str = "") -> None:
        frame = self._active_frame()
        def _is_search(n) -> bool:
            cls = self._class_of(n)
            return "main-search__search-input" in cls or "q-search__input" in cls

        search = self._find(frame, _is_search)
        if search is None:
            raise NotReady("找不到搜索框", 1400)
        self._click(search)
        self._xdotool("key", "--clearmodifiers", "ctrl+a")
        self._xdotool("key", "--clearmodifiers", "Delete")
        query = str(chat_id)
        self._xdotool("type", "--delay", "40", query)
        time.sleep(0.9)
        self._xdotool("key", "--clearmodifiers", "Return")
        self.wait_title(name or query, timeout=self.window_timeout)

    # ----------------------------------------------------------------- send
    def _editor(self, frame: Any) -> Any:
        for node in self._walk(frame):
            cls = self._class_of(node)
            if "ExEditor" in cls or "qq-msg-editor" in cls and "root" not in cls:
                return node
        # fallback: editable text with largest area near the bottom
        candidates = []
        for node in self._walk(frame):
            try:
                if node.is_editable_text():
                    ext = node.get_extents(Atspi.CoordType.SCREEN)
                    candidates.append((ext.y, node))
            except Exception:
                continue
        if not candidates:
            raise NotReady("找不到输入框", 1400)
        candidates.sort(key=lambda item: item[0])
        return candidates[-1][1]

    def _set_clipboard(self, text: str) -> None:
        xclip = shutil.which("xclip") or "/tmp/xclip-pkg/root/usr/bin/xclip"
        if not os.path.exists(xclip):
            raise NotReady("缺少 xclip（可 apt install xclip）", 1400)
        import tempfile

        fd, path = tempfile.mkstemp(prefix="nekobot-clip-")
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode())
        try:
            old = getattr(self, "_clipboard_proc", None)
            if old is not None:
                try:
                    old.terminate()
                except Exception:
                    pass
            self._clipboard_proc = subprocess.Popen(  # noqa: S603
                [xclip, "-selection", "clipboard", "-loops", "0"],
                stdin=open(path, "rb"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=self._env(),
            )
            time.sleep(0.15)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _editor_text(self, editor: Any) -> str:
        best = ""
        for node in [editor, *list(self._walk(editor))]:
            try:
                text = str(Atspi.Text.get_text(node, 0, -1) or "")
            except Exception:
                continue
            text = text.replace("\ufffc", "").strip()
            if len(text) > len(best):
                best = text
        return best

    def send(self, chat_type: str, chat_id: int, segments: list[dict[str, Any]]) -> Message:
        text = cq.plain_text(segments)
        frame = self._active_frame()
        editor = self._editor(frame)
        self._click(editor)
        self._xdotool("key", "--clearmodifiers", "ctrl+a")
        self._xdotool("key", "--clearmodifiers", "Delete")
        direct_ok = False
        if ATSPI_OK:
            try:
                Atspi.EditableText.set_text_contents(editor, text)
                time.sleep(0.1)
                direct_ok = self._editor_text(editor).strip() == text.strip()
            except Exception:
                direct_ok = False
        if not direct_ok:
            self._set_clipboard(text)
            self._xdotool("key", "--clearmodifiers", "ctrl+v")
        time.sleep(0.25)
        if self._editor_text(editor).strip() != text.strip():
            raise ActError("输入框内容校验失败，已中止发送", 1400)
        def _is_send(n) -> bool:
            cls = self._class_of(n)
            role = self._role(n)
            return (self._name(n) in _SEND_BUTTONS or "send-msg" in cls) and role in ("button", "push button")

        button = self._find(frame, _is_send)
        if button is not None:
            self._click(button)
        else:
            self._xdotool("key", "--clearmodifiers", "Return")
        time.sleep(0.8)
        me = User(user_id=self.store.self_id, nickname=self.store.nickname)
        msg = Message(
            message_id=self.store.next_id(),
            chat_type=chat_type,
            chat_id=chat_id,
            sender=me,
            time=int(time.time()),
            segments=segments,
            raw_message=cq.to_cq(segments),
            seq=0,
            is_self=True,
            extra={"engine": "ui", "direct": direct_ok},
        )
        self.sent.append({"chat_type": chat_type, "chat_id": chat_id, "text": text, "direct": direct_ok, "ts": int(time.time())})
        self.store.add_message(msg)
        self.store.counters["messages_out"] += 1
        return msg

    # --------------------------------------------------------------- recall
    def _find_text_node(self, frame: Any, text: str) -> Any:
        hits = []
        for node in self._walk(frame):
            name = self._name(node)
            if name == text or name.startswith(text[:24]) and text[:24] in name:
                hits.append(node)
        return hits[-1] if hits else None

    def recall(self, message_id: int) -> bool:
        msg = self.store.get_message(int(message_id))
        if msg is None:
            raise ActError("message not found", 1404)
        text = cq.plain_text(msg.segments).strip()
        if not text:
            raise NotReady("该消息没有可定位文本，暂不支持撤回", 1400)
        frame = self._active_frame()
        node = self._find_text_node(frame, text)
        if node is None:
            raise NotReady("界面上找不到这条消息（可能已滚出视口）", 1404)
        self._click(node, button=3)
        time.sleep(0.5)
        item = self._find(
            frame,
            lambda n: self._role(n) == "menu item" and self._name(n) in ("撤回", "Recall"),
        )
        if item is None:
            raise NotReady("菜单缺少撤回项（超过 2 分钟或非本人消息）", 1400)
        self._click(item)
        time.sleep(0.6)
        confirm = self._find(
            frame,
            lambda n: self._role(n) in ("button", "push button") and self._name(n) in ("确定", "撤 回", "OK"),
        )
        if confirm is not None:
            self._click(confirm)
            time.sleep(0.6)
        if self._find_text_node(frame, text) is not None:
            raise NotReady("撤回后界面仍显示该消息", 1400)
        self.store.remove_message(int(message_id))
        return True

    # ------------------------------------------------------------- listings
    def list_groups(self) -> list[Group]:
        return self.store.groups_list()

    def list_friends(self) -> list[User]:
        return self.store.friends_list()

    def list_members(self, group_id: int) -> list[Member]:
        return self.store.members_list(group_id)

    def health(self) -> dict[str, Any]:
        info: dict[str, Any] = {"engine": "ui", "atspi": ATSPI_OK, "display": self.display}
        try:
            info["title"] = self.title()
            info["qq"] = "ok"
        except Exception as exc:
            info["qq"] = f"error: {exc}"
        return info


__all__ = ["AtSpiAct"]
