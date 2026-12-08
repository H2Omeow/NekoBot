"""NekoBot command line entry point."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .bot import NekoBot
from .config import Config, example


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", "-c", help="config json path", default=None)
    p.add_argument("--http-port", type=int, help="OneBot HTTP port")
    p.add_argument("--ws-port", type=int, help="OneBot WebSocket port")
    p.add_argument("--admin-port", type=int, help="admin console port")
    p.add_argument("--token", help="OneBot access token")
    p.add_argument("--no-admin", action="store_true", help="disable admin console")
    p.add_argument("--user-id", type=int, help="self QQ number")
    p.add_argument("--nickname", help="self nickname")
    p.add_argument("--jsonl", help="watcher JSONL path to ingest")
    p.add_argument("--log-level", default=None, choices=["debug", "info", "warning", "error"])


def _overrides(args: argparse.Namespace) -> dict:
    out: dict = {}
    if args.http_port is not None:
        out.setdefault("onebot", {})["http_port"] = args.http_port
    if args.ws_port is not None:
        out.setdefault("onebot", {})["ws_port"] = args.ws_port
    if args.token is not None:
        out.setdefault("onebot", {})["access_token"] = args.token
    if args.admin_port is not None:
        out.setdefault("admin", {})["port"] = args.admin_port
    if args.no_admin:
        out.setdefault("admin", {})["enabled"] = False
    if args.user_id is not None:
        out.setdefault("bot", {})["user_id"] = args.user_id
    if args.nickname is not None:
        out.setdefault("bot", {})["nickname"] = args.nickname
    if args.jsonl:
        out.setdefault("watcher", {})["jsonl"] = args.jsonl
    if args.log_level:
        out.setdefault("logging", {})["level"] = args.log_level
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nekobot", description="NekoBot: OneBot v11 compatible real-client QQ bot")
    sub = parser.add_subparsers(dest="cmd")

    run = sub.add_parser("run", help="run the bot")
    _add_common(run)

    demo = sub.add_parser("demo", help="run with seeded demo data")
    _add_common(demo)

    init = sub.add_parser("init-config", help="write an example config file")
    init.add_argument("path", nargs="?", default="nekobot.json")

    sub.add_parser("version", help="print version")

    args = parser.parse_args(argv)
    if args.cmd in (None, "version"):
        print(f"NekoBot {__version__}")
        return 0
    if args.cmd == "init-config":
        path = Path(args.path).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        cfg = Config.load(None)
        cfg.path = path
        cfg.save()
        print(f"wrote example config: {path}")
        return 0
    if args.cmd in ("run", "demo"):
        overrides = _overrides(args)
        bot = NekoBot(args.config, demo=(args.cmd == "demo"), overrides=overrides)
        bot.run_forever()
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
