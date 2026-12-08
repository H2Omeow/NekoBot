#!/usr/bin/env python3
"""Smoke test the AT-SPI UI backend against a running QQ client.

Usage: DISPLAY=:0 PYTHONPATH=bot python3 scripts/ui_smoke.py [chat_id] [name]
"""

from __future__ import annotations

import sys
import time

from nekobot.act_real import AtSpiAct
from nekobot.store import Store


def main() -> int:
    chat_id = int(sys.argv[1]) if len(sys.argv) > 1 else 10003
    name = sys.argv[2] if len(sys.argv) > 2 else "example-user"
    store = Store(0, "NekoBot")
    act = AtSpiAct(store, {"display": ":0"})
    print("health:", act.health())
    act.open_chat("private", chat_id, name)
    print("opened:", act.title())
    text = f"【NekoBot】UI 冒烟 {int(time.time())}"
    msg = act.send("private", chat_id, [{"type": "text", "data": {"text": text}}])
    print("sent:", msg.message_id, "direct_write:", act.sent[-1]["direct"])
    time.sleep(1.0)
    print("recall:", act.recall(msg.message_id))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
