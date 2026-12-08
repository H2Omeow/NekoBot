"""Message segments and CQ code encoding/decoding (OneBot v11)."""

from __future__ import annotations

from typing import Any, Iterable

Segment = dict[str, Any]


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("[", "&#91;")
        .replace("]", "&#93;")
        .replace(",", "&#44;")
    )


def _unescape(text: str) -> str:
    return (
        text.replace("&#91;", "[")
        .replace("&#93;", "]")
        .replace("&#44;", ",")
        .replace("&amp;", "&")
    )


def text_seg(text: str) -> Segment:
    return {"type": "text", "data": {"text": text}}


def at_seg(qq: int | str) -> Segment:
    return {"type": "at", "data": {"qq": str(qq)}}


def is_special(seg: Segment) -> bool:
    return seg.get("type") == "text" and "[" in seg.get("data", {}).get("text", "")


def parse_cq(code: str) -> list[Segment]:
    """Parse a CQ-coded string into segments."""
    out: list[Segment] = []
    buf: list[str] = []
    i, n = 0, len(code)
    while i < n:
        ch = code[i]
        if ch == "[":
            j = code.find("]", i)
            if j == -1:
                buf.append(ch)
                i += 1
                continue
            inner = code[i + 1 : j]
            if inner.startswith("CQ:"):
                inner = inner[3:]
            sections = inner.split(",")
            kind = sections[0].strip()
            valid = kind.isidentifier()
            data: dict[str, str] = {}
            if valid:
                for part in sections[1:]:
                    if "=" not in part:
                        valid = False
                        break
                    k, v = part.split("=", 1)
                    data[k.strip()] = _unescape(v)
            if valid:
                if buf:
                    out.append(text_seg(_unescape("".join(buf))))
                    buf = []
                out.append({"type": kind, "data": data})
                i = j + 1
                continue
        buf.append(ch)
        i += 1
    if buf:
        out.append(text_seg(_unescape("".join(buf))))
    return out


def to_segments(message: Any, auto_escape: bool = False) -> list[Segment]:
    """Accept OneBot message (string or array) and normalize to segments."""
    if isinstance(message, str):
        if auto_escape:
            return [text_seg(message)] if message else []
        return parse_cq(message)
    if isinstance(message, list):
        out: list[Segment] = []
        for item in message:
            if isinstance(item, str):  # tolerate raw text inside array
                if item:
                    out.append(text_seg(item))
                continue
            if not isinstance(item, dict):
                raise ValueError(f"invalid segment: {item!r}")
            kind = item.get("type")
            if not isinstance(kind, str):
                raise ValueError(f"segment missing type: {item!r}")
            data = item.get("data", {})
            if not isinstance(data, dict):
                raise ValueError(f"segment data must be object: {item!r}")
            out.append({"type": kind, "data": {str(k): v for k, v in data.items()}})
        return out
    raise ValueError("message must be a string or an array of segments")


def to_cq(segments: Iterable[Segment]) -> str:
    parts: list[str] = []
    for seg in segments:
        kind = seg.get("type")
        data = seg.get("data", {})
        if kind == "text":
            parts.append(_escape(str(data.get("text", ""))))
        else:
            attrs = ",".join(f"{k}={_escape(str(v))}" for k, v in data.items())
            parts.append(f"[CQ:{kind}{',' + attrs if attrs else ''}]")
    return "".join(parts)


def plain_text(segments: Iterable[Segment]) -> str:
    out = []
    for seg in segments:
        kind = seg.get("type")
        data = seg.get("data", {})
        if kind == "text":
            out.append(str(data.get("text", "")))
        elif kind == "face":
            out.append(f"[表情:{data.get('id', '')}]")
        elif kind == "image":
            out.append("[图片]")
        elif kind == "record":
            out.append("[语音]")
        elif kind == "video":
            out.append("[视频]")
        elif kind == "at":
            out.append(f"@{data.get('qq', '')}")
        else:
            out.append(f"[{kind}]")
    return "".join(out)


def segments_for_storage(segments: list[Segment]) -> list[Segment]:
    """Copy safe for JSON storage."""
    return [{"type": s.get("type"), "data": dict(s.get("data", {}))} for s in segments]
