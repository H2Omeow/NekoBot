"""Configuration loading/saving for NekoBot."""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any


DEFAULTS: dict[str, Any] = {
    "bot": {
        "user_id": 0,
        "nickname": "NekoBot",
        "mode": "mock",  # mock | ui
    },
    "onebot": {
        "http_host": "127.0.0.1",
        "http_port": 6700,
        "ws_host": "127.0.0.1",
        "ws_port": 6701,
        "ws_path": "/api/ws",
        "access_token": "",
        "event_post_urls": [],
        "reverse_ws_urls": [],
        "report_self_message": False,
        "post_format": "array",  # array | string
    },
    "admin": {
        "host": "127.0.0.1",
        "port": 6710,
        "password": "",
        "enabled": True,
    },
    "watcher": {
        "jsonl": "",
        "poll_seconds": 1.0,
    },
    "logging": {
        "level": "info",
        "buffer": 500,
    },
    "protocols": {
        "onebot12": {
            "enabled": False,
            "host": "127.0.0.1",
            "port": 6720,
            "http_port": 6721,
            "access_token": "",
        },
        "satori": {
            "enabled": False,
            "host": "127.0.0.1",
            "ws_port": 6730,
            "http_port": 6731,
            "token": "",
        },
        "webhook": {
            "enabled": False,
            "urls": [],
            "secret": "",
            "event_types": ["message", "notice", "meta_event"],
            "timeout": 5.0,
            "retries": 2,
        },
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class Config:
    data: dict[str, Any] = field(default_factory=lambda: _merge(DEFAULTS, {}))
    path: Path | None = None

    @classmethod
    def load(cls, path: str | os.PathLike[str] | None = None) -> "Config":
        p = Path(path).expanduser() if path else None
        data = _merge(DEFAULTS, {})
        if p and p.exists():
            try:
                loaded = json.loads(p.read_text("utf-8"))
                if isinstance(loaded, dict):
                    data = _merge(data, loaded)
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"invalid config file {p}: {exc}") from exc
        cfg = cls(data=data, path=p)
        cfg._apply_env()
        return cfg

    def _apply_env(self) -> None:
        env = os.environ
        if env.get("NEKOBOT_ACCESS_TOKEN"):
            self.data["onebot"]["access_token"] = env["NEKOBOT_ACCESS_TOKEN"]
        if env.get("NEKOBOT_WATCHER_JSONL"):
            self.data["watcher"]["jsonl"] = env["NEKOBOT_WATCHER_JSONL"]
        if env.get("NEKOBOT_USER_ID"):
            try:
                self.data["bot"]["user_id"] = int(env["NEKOBOT_USER_ID"])
            except ValueError:
                pass

    # convenience accessors -------------------------------------------------
    @property
    def bot(self) -> dict:
        return self.data["bot"]

    @property
    def onebot(self) -> dict:
        return self.data["onebot"]

    @property
    def admin(self) -> dict:
        return self.data["admin"]

    @property
    def watcher(self) -> dict:
        return self.data["watcher"]

    @property
    def protocols(self) -> dict:
        self.data.setdefault("protocols", {})
        return self.data["protocols"]

    @property
    def logging(self) -> dict:
        return self.data["logging"]

    def save(self, path: str | os.PathLike[str] | None = None) -> Path:
        p = Path(path).expanduser() if path else self.path
        if p is None:
            raise ValueError("no config path given")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + "\n", "utf-8")
        return p

    def to_json(self) -> str:
        return json.dumps(self.data, ensure_ascii=False, indent=2)

    def asdict(self) -> dict:
        return asdict(self)["data"]


def example() -> dict:
    return json.loads(json.dumps(DEFAULTS, ensure_ascii=False))
