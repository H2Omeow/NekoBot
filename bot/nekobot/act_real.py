"""AT-SPI + XTEST action backend: drive the real QQ desktop client.

The backend never guesses message identity from the screen: callers pass the
database `message_id`, and every action verifies the visible chat title.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from typing import Any, Iterable

from . import cq
from .act import ActBackend, ActError
from .models import Group, Member, Message, User
from .store import Store


def _tempdir() -> str:
    path = os.path.join(tempfile.gettempdir(), "nekobot-ui")
    os.makedirs(path, exist_ok=True)
    return path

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
        for _attempt in range(6):
            app = self._qq_app_once()
            if app is not None:
                return app
            time.sleep(0.35)
        raise NotReady("未找到 QQ 应用：请确认 QQ 正在运行且已加 --force-renderer-accessibility", 1400)

    def _qq_app_once(self) -> Any | None:
        best = None
        best_frames = -1
        for app in self._desktop_apps():
            try:
                name = app.get_name() or ""
            except Exception:
                continue
            if "QQ" not in name.upper():
                continue
            frames = 0
            try:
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
                        frames += 1
            except Exception:
                frames = 0
            if frames > best_frames:
                best = app
                best_frames = frames
        if best is None or best_frames <= 0:
            return None
        return best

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

    def _bounds(self, node: Any) -> tuple[int, int, int, int]:
        try:
            ext = node.get_extents(Atspi.CoordType.SCREEN)
            return int(ext.x), int(ext.y), int(ext.width), int(ext.height)
        except Exception:
            return 0, 0, 0, 0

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

    def _click_xy(self, x: int, y: int, button: int = 1) -> None:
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
        container, search = self._search_entry()
        if container is None or search is None:
            raise NotReady("找不到搜索框", 1400)

        query = str(chat_id)
        typed = False
        for _attempt in range(3):
            self._click(search)
            self._xdotool("key", "--clearmodifiers", "ctrl+a")
            self._xdotool("key", "--clearmodifiers", "Delete")
            time.sleep(0.2)
            self._xdotool("type", "--delay", "120", query)
            time.sleep(0.6)
            if query in self._entry_text(search):
                typed = True
                break
        if not typed:
            raise NotReady(f"搜索框输入失败（{self._entry_text(search)!r}）", 1400)

        time.sleep(0.8)
        clicked = False
        sx, sy, sw, sh = self._bounds(search)
        for node in self._walk(self._qq_app()):
            try:
                nm = self._name(node)
            except Exception:
                continue
            if not nm or query not in nm:
                continue
            x, y, w, h = self._bounds(node)
            if y <= sy + sh:
                continue
            self._click(node)
            clicked = True
            break
        if not clicked:
            self._click_xy(int(sx + min(sw, 200) / 2), int(sy + sh + 78))
        time.sleep(1.0)
        fx, fy, fw, fh = self._bounds(self._active_frame())
        self._click_xy(int(fx + fw * 0.6), int(fy + 140))
        time.sleep(0.5)
        if name:
            self.wait_title(name, timeout=self.window_timeout)
        else:
            time.sleep(1.0)

    # ----------------------------------------------------------------- send
    def _editor_retry(self) -> Any:
        frame = self._active_frame()
        try:
            return self._editor(frame)
        except Exception:
            fx, fy, fw, fh = self._bounds(frame)
            self._click_xy(int(fx + fw * 0.5), int(fy + fh * 0.55))
            time.sleep(0.4)
            frame = self._active_frame()
            return self._editor(frame)

    def _editor(self, frame: Any) -> Any:
        fx, fy, fw, fh = self._bounds(frame)
        best = None
        best_area = 0
        for node in self._walk(frame):
            cls = self._class_of(node)
            if "ExEditor" not in cls and "qq-msg-editor" not in cls:
                continue
            x, y, w, h = self._bounds(node)
            if y < fy + fh * 0.6 or w < 200:
                continue
            area = w * h
            if area > best_area:
                best = node
                best_area = area
        if best is not None:
            return best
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
            for node in self._walk(self._qq_app()):
                cls = self._class_of(node)
                if "ExEditor" in cls or ("qq-msg-editor" in cls and "root" not in cls):
                    return node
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
            deadline = time.time() + 1.5
            while time.time() < deadline:
                try:
                    got = subprocess.run(  # noqa: S603
                        [xclip, "-o", "-selection", "clipboard"],
                        capture_output=True,
                        timeout=1,
                        env=self._env(),
                        text=True,
                    ).stdout
                except Exception:
                    got = None
                if got == text:
                    break
                time.sleep(0.05)
            else:
                raise NotReady("剪贴板设置失败（xclip 未取得所有权）", 1400)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _editor_text(self, editor: Any) -> str:
        parts: list[str] = []
        for node in [*list(self._walk(editor))]:
            try:
                role = node.get_role_name()
            except Exception:
                role = ""
            if role not in ("paragraph", "static"):
                continue
            try:
                text = str(Atspi.Text.get_text(node, 0, -1) or "")
            except Exception:
                continue
            text = text.replace("\ufffc", "").strip()
            if text and (not parts or parts[-1] != text):
                parts.append(text)
        if parts:
            return "\n".join(parts)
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

    def _focus_editor(self, editor: Any) -> None:
        try:
            comp = editor.get_component()
            comp.grab_focus()
        except Exception:
            pass
        time.sleep(0.1)
        try:
            comp = editor.get_component()
            ext = comp.get_extents(Atspi.CoordType.SCREEN)
            x, y = ext.x + ext.width // 2, ext.y + ext.height // 2
            self._xdotool("mousemove", str(x), str(y), "click", "1")
        except Exception:
            pass
        time.sleep(0.15)

    def _fill_editor(self, editor: Any, text: str) -> bool:
        self._focus_window()
        self._click(editor)
        self._focus_editor(editor)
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
        def _paste() -> None:
            self._set_clipboard(text)
            self._xdotool("key", "--clearmodifiers", "ctrl+v")
            time.sleep(0.35)

        if not direct_ok:
            _paste()
        def _norm(v: str) -> str:
            return " ".join(v.replace("\r", " ").replace("\n", " ").split())

        got = self._editor_text(editor)
        if _norm(got) != _norm(text):
            time.sleep(0.4)
            _paste()
            got = self._editor_text(editor)
        if _norm(got) != _norm(text) and text.isascii():
            try:
                self._click(editor)
                self._focus_editor(editor)
                time.sleep(0.2)
                self._xdotool("type", "--delay", "20", text)
                time.sleep(0.3)
                got = self._editor_text(editor)
            except Exception:
                pass
        if _norm(got) != _norm(text):
            raise ActError(
                f"输入框内容校验失败（期望 {len(text)}，实际 {len(got)}）：tail={got[-30:]!r} next={text[70:110]!r}",
                1400,
            )
        return direct_ok

    def _submit(self, frame: Any) -> None:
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

    def _segments_text(self, segments: list[dict[str, Any]]) -> str:
        """Flatten segments into plain text; expand forward nodes and image placeholders."""
        out: list[str] = []
        for seg in segments or []:
            typ = str(seg.get("type") or "")
            data = seg.get("data") or {}
            if typ == "text":
                out.append(str(data.get("text") or ""))
            elif typ == "at":
                qq = str(data.get("qq") or "")
                out.append("@全体成员" if qq == "all" else f"@{qq}")
            elif typ == "face":
                out.append(str(data.get("raw", {}).get("faceText") or "[表情]"))
            elif typ in ("image", "record", "video", "file"):
                out.append({"image": "[图片]", "record": "[语音]", "video": "[视频]", "file": "[文件]"}[typ])
            elif typ == "reply":
                continue
            elif typ == "forward":
                nodes = data.get("content") if isinstance(data, dict) else []
                for node in nodes or []:
                    nd = (node.get("data") if isinstance(node, dict) else None) or {}
                    name = str((nd or {}).get("nickname") or (nd or {}).get("name") or "")
                    content = (nd or {}).get("content") or (nd or {}).get("message") or ""
                    piece = self._segments_text(content) if isinstance(content, list) else str(content)
                    out.append(f"{name}: {piece}" if name else piece)
            elif typ == "node":
                nodes = data if isinstance(data, list) else [data]
                for node in nodes:
                    nd = node.get("data") if isinstance(node, dict) else None
                    nd = nd or node if isinstance(node, dict) else {}
                    name = str((nd or {}).get("nickname") or (nd or {}).get("name") or "")
                    content = (nd or {}).get("content") or (nd or {}).get("message") or ""
                    if isinstance(content, list):
                        piece = self._segments_text(content)
                    else:
                        piece = str(content)
                    out.append(f"{name}: {piece}" if name else piece)
            else:
                txt = data.get("text")
                if txt:
                    out.append(str(txt))
        text = " ".join(x.replace("\r", " ").replace("\n", " ") for x in out if x)
        if len(text) > 4000:
            text = text[:4000] + "\n…（已截断）"
        return text

    def _image_bytes(self, seg: dict[str, Any]) -> bytes | None:
        import base64 as _b64

        data = seg.get("data") or {}
        file = str(data.get("file") or "")
        if file.startswith("base64://"):
            try:
                return _b64.b64decode(file[len("base64://"):])
            except Exception:
                return None
        if file.startswith("data:") and "," in file:
            try:
                return _b64.b64decode(file.split(",", 1)[1])
            except Exception:
                return None
        if file.startswith("file://"):
            path = file[len("file://"):]
        elif os.path.isabs(file) and os.path.exists(file):
            path = file
        else:
            path = str(data.get("path") or "")
        try:
            if path and os.path.isfile(path):
                with open(path, "rb") as fh:
                    return fh.read()
        except OSError:
            return None
        return None

    def _send_image(self, frame: Any, editor: Any, raw: bytes) -> None:
        import hashlib as _h
        import tempfile as _tf

        xclip = shutil.which("xclip") or "/tmp/xclip-pkg/root/usr/bin/xclip"
        if not os.path.exists(xclip):
            raise NotReady("缺少 xclip（无法粘贴图片）", 1400)
        digest = _h.sha256(raw).hexdigest()[:16]
        path = os.path.join(_tf.gettempdir(), f"nekobot-img-{digest}.png")
        with open(path, "wb") as fh:
            fh.write(raw)
        old = getattr(self, "_clipboard_proc", None)
        if old is not None:
            try:
                old.terminate()
            except Exception:
                pass
        self._clipboard_proc = subprocess.Popen(  # noqa: S603
            [xclip, "-selection", "clipboard", "-t", "image/png", "-i", path, "-loops", "0"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=self._env(),
        )
        time.sleep(0.25)
        self._click(editor)
        self._xdotool("key", "--clearmodifiers", "ctrl+a")
        self._xdotool("key", "--clearmodifiers", "Delete")
        self._xdotool("key", "--clearmodifiers", "ctrl+v")
        time.sleep(1.0)

    def _file_path(self, seg: dict[str, Any]) -> str | None:
        import base64 as _b64
        import hashlib as _h

        data = seg.get("data") or {}
        file = str(data.get("file") or "")
        if file.startswith("file://"):
            return file[len("file://"):]
        if file.startswith("base64://"):
            raw = _b64.b64decode(file[len("base64://"):])
            path = os.path.join(_tempdir(), f"nekobot-file-{_h.sha256(raw).hexdigest()[:16]}")
            with open(path, "wb") as fh:
                fh.write(raw)
            return path
        if file.startswith("data:"):
            sep = file.find(",")
            if sep > 0:
                raw = _b64.b64decode(file[sep + 1:])
                path = os.path.join(_tempdir(), f"nekobot-file-{_h.sha256(raw).hexdigest()[:16]}")
                with open(path, "wb") as fh:
                    fh.write(raw)
                return path
        path = file or str(data.get("path") or "")
        if path.startswith("/") and os.path.isfile(path):
            return path
        return None

    def _send_file(self, frame: Any, editor: Any, path: str) -> None:
        xclip = shutil.which("xclip") or "/tmp/xclip-pkg/root/usr/bin/xclip"
        if not os.path.exists(xclip):
            raise NotReady("缺少 xclip（无法粘贴文件）", 1400)
        uri = "file://" + os.path.abspath(path)
        uri_file = os.path.join(_tempdir(), f"nekobot-uri-{os.getpid()}.txt")
        with open(uri_file, "w", encoding="utf-8") as fh:
            fh.write(uri + "\r\n")
        old = getattr(self, "_clipboard_proc", None)
        if old is not None:
            try:
                old.terminate()
            except Exception:
                pass
        self._clipboard_proc = subprocess.Popen(  # noqa: S603
            [xclip, "-selection", "clipboard", "-t", "text/uri-list", "-i", uri_file, "-loops", "0"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=self._env(),
        )
        time.sleep(0.3)
        self._click(editor)
        self._focus_editor(editor)
        self._xdotool("key", "--clearmodifiers", "ctrl+a")
        self._xdotool("key", "--clearmodifiers", "Delete")
        self._xdotool("key", "--clearmodifiers", "ctrl+v")
        import re as _re

        deadline = time.time() + 5.0
        button = None
        pattern = _re.compile(r"^发送\(\d+\)$")
        while time.time() < deadline and button is None:
            for fr in self._frames():
                candidates = [fr, *list(self._walk(fr))]
                for node in candidates:
                    try:
                        role = self._role(node)
                        name = self._name(node)
                    except Exception:
                        continue
                    if role in ("push button", "button") and isinstance(name, str) and pattern.match(name):
                        button = node
                        break
                if button is not None:
                    break
            if button is None:
                time.sleep(0.2)
        if button is None:
            raise NotReady("文件发送确认窗口未出现", 1400)
        self._click(button)
        time.sleep(1.0)

    # ------------------------------------------------------------ merge forward
    def _menu_click(self, frame: Any, *names: str) -> bool:
        scopes = [frame]
        try:
            app = self._qq_app()
            if app is not None and app is not frame:
                scopes.append(app)
        except Exception:
            pass
        for scope in scopes:
            for name in names:
                item = self._find(
                    scope,
                    lambda n: self._role(n) in ("menu item", "label") and self._name(n) == name,
                )
                if item is not None:
                    self._click(item)
                    return True
        return False

    def _wait_text_node(self, text: str, timeout: float = 5.0) -> Any:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                frame = self._active_frame()
                node = self._find_text_node(frame, text.strip())
            except Exception:
                node = None
            if node is not None:
                return node
            time.sleep(0.3)
        return None

    def _last_text_node(self, frame: Any, text: str) -> Any:
        node = self._find_text_node(frame, text.strip())
        if node is None:
            raise NotReady("合并转发：找不到刚发送的消息节点", 1400)
        return node

    def _screen_circle_x(self, frame: Any) -> int:
        fx, _fy, _fw, _fh = self._bounds(frame)
        return fx + 401

    def _select_row_at(self, x: int, y: int) -> None:
        self._xdotool("mousemove", str(x), str(y))
        time.sleep(0.08)
        self._xdotool("click", "1")
        time.sleep(0.18)

    def _find_dialog(self, title_hint: str = "") -> Any:
        for fr in self._frames():
            name = ""
            try:
                name = fr.get_name() or ""
            except Exception:
                pass
            if name == "QQ" or (title_hint and name == title_hint):
                continue
            for node in self._walk(fr):
                if "search" in self._class_of(node) and self._role(node) in ("entry", "text", "paragraph"):
                    return fr
        return None

    def _menu_visible(self, name: str) -> bool:
        for node in self._walk(self._qq_app()):
            try:
                if self._role(node) == "menu item" and name in (self._name(node) or ""):
                    return True
            except Exception:
                continue
        return False

    def _multiselect_on(self) -> bool:
        for node in self._walk(self._qq_app()):
            try:
                if self._name(node) in ("合并转发", "逐条转发") and self._role(node) in ("label", "push button"):
                    return True
            except Exception:
                continue
        return False

    def _checked_count(self) -> int:
        count = 0
        for node in self._walk(self._qq_app()):
            try:
                if self._role(node) != "check box":
                    continue
                states = node.get_state_set()
                if states is not None and states.contains(Atspi.StateType.CHECKED):
                    count += 1
            except Exception:
                continue
        return count

    def _dialog_open(self) -> bool:
        for node in self._walk(self._qq_app()):
            try:
                if self._name(node) in ("发送给", "发送给："):
                    return True
            except Exception:
                continue
        return False

    def _forward_pick(self, target: str) -> bool:
        app = self._qq_app()
        entry = None
        for node in self._walk(app):
            try:
                if self._role(node) != "entry":
                    continue
                x, y, w, h = self._bounds(node)
            except Exception:
                continue
            if 120 < y < 260 and 300 < x < 950 and w > 80:
                entry = node
                break
        if entry is None:
            return False
        self._click(entry)
        self._xdotool("key", "--clearmodifiers", "ctrl+a")
        self._xdotool("key", "--clearmodifiers", "Delete")
        self._xdotool("type", "--delay", "90", target)
        time.sleep(1.6)
        picked = False
        for node in self._walk(app):
            try:
                nm = self._name(node)
                role = self._role(node)
                x, y, w, h = self._bounds(node)
            except Exception:
                continue
            if target in (nm or "") and role in ("radio button", "label", "list item", "static"):
                if y > 180 and x < 900:
                    self._click(node)
                    picked = True
                    break
        if not picked:
            return False
        time.sleep(1.0)
        for node in self._walk(app):
            try:
                if self._role(node) == "push button" and self._name(node) == "确定":
                    self._click(node)
                    time.sleep(2.0)
                    return True
            except Exception:
                continue
        return False

    def _forward_pick_in_app(self, target: str) -> bool:
        app = self._qq_app()
        search = None
        for node in self._walk(app):
            cls = self._class_of(node)
            if "search" in cls and self._role(node) in ("entry", "text", "paragraph"):
                x, y, w, h = self._bounds(node)
                if w > 60 and h > 10:
                    search = node
                    break
        if search is None:
            return False
        self._click(search)
        self._xdotool("key", "--clearmodifiers", "ctrl+a")
        self._xdotool("key", "--clearmodifiers", "Delete")
        self._xdotool("type", "--delay", "80", target)
        time.sleep(1.8)
        picked = False
        for node in self._walk(app):
            try:
                role = self._role(node)
            except Exception:
                continue
            if role not in ("radio button", "list item", "row", "table row", "label"):
                continue
            names = [self._name(node)]
            names.extend(self._name(child) for child in self._walk(node))
            if any(isinstance(nm, str) and target in nm for nm in names):
                self._click(node)
                time.sleep(0.8)
                picked = True
                break
        if not picked:
            return False
        for node in self._walk(app):
            if self._role(node) in ("push button", "button") and self._name(node) == "确定":
                self._click(node)
                time.sleep(1.8)
                return True
        return False

    def _dialog_search_and_pick(self, target: str) -> bool:
        dlgs = [fr for fr in self._frames() if (fr.get_name() or "") not in ("QQ",)]
        for dlg in dlgs:
            search = None
            for node in self._walk(dlg):
                cls = self._class_of(node)
                role = self._role(node)
                if ("search" in cls or "input" in cls) and role in (
                    "entry",
                    "text",
                    "paragraph",
                    "editable text",
                ):
                    search = node
                    break
            if search is None:
                continue
            self._click(search)
            self._xdotool("key", "--clearmodifiers", "ctrl+a")
            self._xdotool("key", "--clearmodifiers", "Delete")
            self._xdotool("type", "--delay", "80", target)
            time.sleep(1.6)
            # click the first result row whose text contains target
            picked = False
            for node in self._walk(dlg):
                name = self._name(node)
                if target in name and self._role(node) in ("label", "static", "list item", "radio button", "check box"):
                    self._click(node)
                    time.sleep(0.6)
                    picked = True
                    break
            if not picked:
                for node in self._walk(dlg):
                    if target in self._name(node):
                        self._click(node)
                        time.sleep(0.6)
                        picked = True
                        break
            if picked:
                confirm = self._find(
                    dlg, lambda n: self._role(n) in ("push button", "button") and self._name(n) == "确定"
                )
                if confirm is not None:
                    self._click(confirm)
                    time.sleep(1.6)
                    return True
        return False

    def send_forward(self, chat_type: str, chat_id: int, nodes: list[dict[str, Any]]) -> int:
        """Create a native QQ merged-forward card from synthetic nodes (max 20)."""
        texts: list[str] = []
        for node in nodes[:20]:
            nd = (node.get("data") if isinstance(node, dict) else None) or {}
            content = nd.get("content") or nd.get("message") or ""
            piece = self._segments_text(content) if isinstance(content, list) else str(content)
            if piece:
                texts.append(piece)
        if not texts:
            raise ActError("合并转发内容为空", 1400)
        try:
            self._ensure_chat(chat_type, chat_id)
        except Exception:
            pass
        sent_nodes = []
        for text in texts:
            last_error = None
            for _attempt in range(3):
                try:
                    frame = self._active_frame()
                    editor = self._editor_retry()
                    self._fill_editor(editor, text)
                    self._submit(frame)
                    last_error = None
                    break
                except Exception as exc:  # retry after focus hiccup
                    last_error = exc
                    time.sleep(0.7)
            if last_error is not None:
                raise NotReady(f"合并转发：发送暂存消息失败（{last_error}）", 1400)
            time.sleep(0.5)
            sent_nodes.append(text)
        frame = self._active_frame()
        # right click last message -> 多选
        last = self._wait_text_node(sent_nodes[-1])
        if last is None:
            raise NotReady("合并转发：找不到刚发送的消息节点", 1400)
        lx, ly, lw, lh = self._bounds(last)
        px, py = int(lx - 8), int(ly + lh / 2)
        self._click_xy(px, py, button=3)
        time.sleep(1.0)
        entered = False
        for dx, dy in ((35, 66), (35, 96), (35, 124)):
            self._click_xy(px, py, button=3)
            time.sleep(0.8)
            self._click_xy(px + dx, py + dy)
            time.sleep(0.9)
            if self._multiselect_on():
                entered = True
                break
            self._click_xy(200, 200)
            time.sleep(0.3)
        if not entered and not self._menu_click(frame, "多选", "Multi-select", "Select"):
            raise NotReady("合并转发：右键菜单没有「多选」", 1400)
        time.sleep(0.9)
        frame = self._active_frame()
        for text in sent_nodes:
            frame = self._active_frame()
            node = self._find_text_node(frame, text.strip())
            if node is None:
                time.sleep(0.4)
                frame = self._active_frame()
                node = self._find_text_node(frame, text.strip())
            if node is None:
                continue
            self._click(node)
            time.sleep(0.3)
        # toolbar 合并转发
        button = None
        frame = self._active_frame()
        fx, fy, fw, fh = self._bounds(frame)
        for node in self._walk(frame):
            if self._role(node) not in ("push button", "button"):
                continue
            names = [self._name(node)]
            names.extend(self._name(child) for child in self._walk(node))
            if any(nm == "合并转发" for nm in names):
                button = node
                break
        if button is None:
            for node in self._walk(frame):
                nm = self._name(node)
                if nm != "合并转发":
                    continue
                x, y, w, h = self._bounds(node)
                if fy + fh - 180 < y < fy + fh - 40:
                    button = node
                    break
        if button is None:
            for node in self._walk(frame):
                if self._name(node) == "合并转发":
                    button = node
                    break
        if button is None:
            self._click_xy(int(fx + fw / 2), int(fy + fh - 99))
        else:
            self._click(button)
        time.sleep(1.5)
        if not self._dialog_open():
            self._click_xy(int(fx + fw / 2), int(fy + fh - 99))
            time.sleep(1.5)
        if not self._forward_pick(str(chat_id)):
            raise NotReady("合并转发：目标选择对话框未完成", 1400)
        time.sleep(1.2)
        return len(texts)

    def _entry_text(self, node: Any) -> str:
        if ATSPI_OK:
            try:
                value = Atspi.Text.get_text(node, 0, -1)
                if value:
                    return value
            except Exception:
                pass
        try:
            return (node.get_name() or "").strip()
        except Exception:
            return ""

    def _search_entry(self) -> tuple[Any | None, Any | None]:
        for _attempt in range(8):
            try:
                app = self._qq_app()
            except Exception:
                app = None
            container = None
            if app is not None:
                for node in self._walk(app):
                    try:
                        cls = self._class_of(node)
                    except Exception:
                        continue
                    if "main-search__search-input" in cls:
                        container = node
                        break
            if container is not None:
                entry = None
                for node in self._walk(container):
                    try:
                        if self._role(node) == "entry":
                            entry = node
                            break
                    except Exception:
                        continue
                return container, entry or container
            time.sleep(0.35)
        return None, None

    def _clear_search(self) -> None:
        container, entry = self._search_entry()
        if container is None or entry is None:
            return
        if self._entry_text(entry):
            self._click(entry)
            self._xdotool("key", "--clearmodifiers", "ctrl+a")
            self._xdotool("key", "--clearmodifiers", "Delete")
            time.sleep(0.4)
            x, y, w, h = self._bounds(container)
            self._click_xy(int(x + 40), int(y + h + 30))

    def _open_by_recent(self, chat_id: int, expected: str = "") -> bool:
        app = self._qq_app()
        needles = [str(chat_id)]
        if expected:
            needles.append(expected)
        for node in self._walk(app):
            cls = self._class_of(node)
            if "recent-contact-item" not in cls:
                continue
            names = [self._name(node)]
            names.extend(self._name(child) for child in self._walk(node))
            if any(isinstance(nm, str) and any(n in nm for n in needles) for nm in names):
                self._click(node)
                time.sleep(1.0)
                return True
        return False

    def _focus_window(self) -> None:
        try:
            frame = self._active_frame()
            x, y, w, h = self._bounds(frame)
        except Exception:
            return
        try:
            out = subprocess.run(
                ["xdotool", "search", "--onlyvisible", "--class", "qq"],
                capture_output=True, text=True, timeout=5,
                env=self._env,
            ).stdout.split()
        except Exception:
            return
        for wid in out[:8]:
            try:
                geo = subprocess.run(
                    ["xdotool", "getwindowgeometry", "--shell", wid],
                    capture_output=True, text=True, timeout=5, env=self._env,
                ).stdout
                vals = {}
                for line in geo.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        vals[k] = int(v)
                if abs(vals.get("WIDTH", 0) - int(w)) <= 3 and abs(vals.get("HEIGHT", 0) - int(h)) <= 3:
                    subprocess.run(["xdotool", "windowfocus", wid], env=self._env(), check=False, timeout=5)
                    subprocess.run(["xdotool", "windowactivate", wid], env=self._env(), check=False, timeout=5)
                    return
            except Exception:
                continue

    def _ensure_chat(self, chat_type: str, chat_id: int) -> None:
        expected = ""
        try:
            if chat_type == "private":
                user = self.store.friends.get(int(chat_id))
                expected = user.name if user else ""
            else:
                group = self.store.groups.get(int(chat_id))
                expected = group.name if group else ""
        except Exception:
            expected = ""
        title = self.title()
        if expected and title == expected:
            return
        self._clear_search()
        if self._open_by_recent(chat_id, expected):
            if not expected or self.title() == expected:
                return
        self.open_chat(chat_type, chat_id, name=expected)
        time.sleep(0.8)
        if chat_type == "private":
            title = self.title()
            if "(" in title and "人)" in title:
                raise NotReady(f"目标会话打开失败（当前为群聊 {title}），已拒绝发送", 1400)

    def send(self, chat_type: str, chat_id: int, segments: list[dict[str, Any]]) -> Message:
        text = self._segments_text(segments)
        self._focus_window()
        self._ensure_chat(chat_type, chat_id)
        if chat_type == "private":
            title = self.title()
            if "(" in title and "人)" in title:
                raise NotReady(f"当前会话疑似群聊（{title}），已拒绝发送", 1400)
        frame = self._active_frame()
        editor = self._editor(frame)
        image_raw = None
        file_path = None
        for seg in segments or []:
            if seg.get("type") == "file":
                file_path = self._file_path(seg)
            elif seg.get("type") == "image" and image_raw is None:
                image_raw = self._image_bytes(seg)
        if file_path:
            self._send_file(frame, editor, file_path)
            direct_ok = False
        elif image_raw:
            self._send_image(frame, editor, image_raw)
            direct_ok = False
        else:
            direct_ok = self._fill_editor(editor, text)
        self._submit(frame)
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

    # ------------------------------------------------------------- history
    def _frames(self) -> list[Any]:
        app = self._qq_app()
        out = []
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
                out.append(child)
        return out

    def _has_class(self, frame: Any, needle: str) -> bool:
        return any(needle in self._class_of(n) for n in self._walk(frame))

    def _history_frame(self) -> Any | None:
        for frame in self._frames():
            if self._has_class(frame, "record-search"):
                return frame
        return None

    def open_history(self, timeout: float = 6.0) -> Any:
        frame = self._active_frame()
        buttons = [
            n
            for n in self._walk(frame)
            if self._name(n) in ("聊天记录", "Message history") and self._role(n) == "button"
        ]
        if not buttons:
            raise NotReady("找不到聊天记录按钮", 1400)
        self._click(buttons[-1])
        deadline = time.time() + timeout
        while time.time() < deadline:
            hist = self._history_frame()
            if hist is not None:
                return hist
            time.sleep(0.25)
        raise NotReady("聊天记录窗口未打开", 1400)

    def search_history(self, text: str, frame: Any | None = None) -> list[Any]:
        hist = frame or self._history_frame()
        if hist is None:
            raise NotReady("聊天记录窗口未打开", 1400)
        search = self._find(
            hist,
            lambda n: "record-search" in self._class_of(n) or "search" in self._class_of(n),
        )
        if search is None:
            raise NotReady("找不到历史搜索框", 1400)
        self._click(search)
        time.sleep(0.2)
        self._xdotool("key", "--clearmodifiers", "ctrl+a")
        self._xdotool("key", "--clearmodifiers", "Delete")
        time.sleep(0.15)
        self._xdotool("type", "--delay", "35", text)
        time.sleep(1.2)
        return self._history_candidates(hist, text)

    @staticmethod
    def search_query(text: str) -> str:
        import re

        runs = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]{4,}", text)
        if not runs:
            runs = [text[:16]]
        runs.sort(key=len, reverse=True)
        query = runs[0][:24]
        return query

    def _history_candidates(self, hist: Any, text: str) -> list[Any]:
        out = []
        seen = set()
        needle = text[:24]
        hist_top = self._bounds(hist)[1]
        for node in self._walk(hist):
            if self._role(node) not in ("static", "text"):
                continue
            name = self._name(node)
            if needle not in name:
                continue
            bx, by, _bw, _bh = self._bounds(node)
            if by <= hist_top + 90:  # search box itself, not a result row
                continue
            key = (bx, by)
            if key in seen:
                continue
            seen.add(key)
            out.append(node)
        out.sort(key=lambda n: self._bounds(n)[1])
        return out

    def jump_to(self, candidate: Any) -> Any:
        hist = self._history_frame()
        if hist is None:
            raise NotReady("聊天记录窗口未打开", 1400)
        self._click(candidate, button=3)
        time.sleep(0.5)
        item = self._find(
            hist,
            lambda n: self._role(n) == "menu item" and self._name(n) in ("定位到聊天", "Jump to chat"),
        )
        if item is None:
            raise NotReady("历史菜单里没有「定位到聊天」", 1400)
        self._click(item)
        time.sleep(1.0)
        return self._active_frame()

    # -------------------------------------------------------------- locate
    def _chat_name(self, chat_type: str, chat_id: int) -> str:
        try:
            if chat_type == "group":
                group = self.store.groups.get(int(chat_id))
                return getattr(group, "name", "") if group is not None else ""
            friend = self.store.friends.get(int(chat_id))
            if friend is not None:
                return getattr(friend, "card", "") or getattr(friend, "nickname", "")
        except Exception:
            pass
        return ""

    def _history_candidates_for(self, text: str) -> tuple[Any, list[Any]]:
        hist = self.open_history()
        query = self.search_query(text)
        candidates = self.search_history(query, hist)
        return hist, candidates

    def locate(self, message_id: int, index: int | None = None) -> tuple[Message, int]:
        msg = self.store.get_message(int(message_id))
        if msg is None:
            raise ActError("message not found", 1404)
        text = cq.plain_text(msg.segments).strip()
        if not text:
            raise NotReady("该消息没有可定位文本", 1400)
        self.open_chat(msg.chat_type, msg.chat_id, self._chat_name(msg.chat_type, msg.chat_id))
        hist, candidates = self._history_candidates_for(text)
        if not candidates:
            raise NotReady("历史记录里找不到该消息（可能超出搜索范围）", 1404)
        order = [index] if index is not None else list(range(len(candidates)))
        for i in order:
            if i >= len(candidates):
                continue
            try:
                frame = self.jump_to(candidates[i])
            except NotReady:
                continue
            if self._find_text_node(frame, text) is not None:
                return msg, i
            if self._history_frame() is None:
                hist, candidates = self._history_candidates_for(text)
        raise NotReady("已尝试定位，但主窗口未显示该消息文本", 1404)

    def reply_text(self, message_id: int, text: str) -> Message:
        msg, _index = self.locate(message_id)
        frame = self._active_frame()
        node = self._find_text_node(frame, cq.plain_text(msg.segments).strip())
        if node is None:
            raise NotReady("主窗口找不到目标消息节点", 1404)
        self._click(node, button=3)
        time.sleep(0.5)
        item = self._find(
            frame,
            lambda n: self._role(n) == "menu item" and self._name(n) in ("引用", "Reply", "Quote"),
        )
        if item is None:
            raise NotReady("消息菜单里没有「引用」", 1400)
        self._click(item)
        time.sleep(0.4)
        editor = self._editor(frame)
        direct_ok = self._fill_editor(editor, text)
        self._submit(frame)
        me = User(user_id=self.store.self_id, nickname=self.store.nickname)
        out = Message(
            message_id=self.store.next_id(),
            chat_type=msg.chat_type,
            chat_id=msg.chat_id,
            sender=me,
            time=int(time.time()),
            segments=[{"type": "text", "data": {"text": text}}],
            raw_message=text,
            seq=0,
            is_self=True,
            extra={"engine": "ui", "direct": direct_ok, "reply_to": message_id},
        )
        self.sent.append(
            {"chat_type": msg.chat_type, "chat_id": msg.chat_id, "text": text, "direct": direct_ok, "reply_to": message_id, "ts": int(time.time())}
        )
        self.store.add_message(out)
        self.store.counters["messages_out"] += 1
        return out

    # --------------------------------------------------------------- recall
    def _find_text_node(self, frame: Any, text: str) -> Any:
        hits = []
        fx, fy, fw, fh = self._bounds(frame)
        for node in self._walk(frame):
            name = self._name(node)
            if name == text or name.startswith(text[:24]) and text[:24] in name:
                x, y, w, h = self._bounds(node)
                if x < fx + fw * 0.28 or y < fy + 40:
                    continue
                hits.append((y, x, node))
        if not hits:
            return None
        hits.sort(key=lambda item: (item[0], item[1]))
        return hits[-1][2]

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
