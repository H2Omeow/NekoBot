# 事件层（watcher）与 JSONL 协议

NekoBot 的事件来源有两种：**demo/测试**与**真实 QQ 数据库**。真实模式分两段：

```
QQ 本地库 nt_msg.db (SQLCipher)
   └─(1) 解密：qqnt-export（流式，含 WAL 帧回放）→ nt_msg.plain.db
        └─(2) nekobot-watcher：轮询 (40050, 40001) 游标 → JSONL 事件
             └─(3) NekoBot WatcherIngest：JSONL → Store → EventBus → 各协议端
```

## ① 解密（复用 qqnt-export）

```bash
qqnt-desktop --cli \
  --db-dir ~/.config/QQ/nt_qq_<hash>/nt_db \
  --key-file ~/.qqnt-key \
  --work  /tmp/nbwork \
  --out   /tmp/nbout \
  --group 10002 --start 2026-12-06
```

> 密钥用 `qqnt-desktop --cli --extract-key` 或 GUI「以 root 读取内存」获得；也可以复用已有明文库。

## ② watcher

```bash
cargo build -p nekobot-watcher --release
./target/release/nekobot-watcher \
  --db /tmp/nbwork/nt_msg.plain.db \
  --jsonl /tmp/nb-events.jsonl \
  --self-id 10001 \
  --start-ts $(date -d '1 hour ago' +%s) \
  [--poll 1.0] [--once]
```

- 游标 `(40050, 40001)`，每轮每表最多 500 行；`--once` 用于批处理/测试。
- 真实库实测：2.0GB 库、1 小时窗口 → 519 行事件 / 0.75s。

## ③ JSONL 事件格式

```jsonc
{"kind":"self","user_id":10001,"nickname":""}
{"kind":"message","chat_type":"group","chat_id":10002,"message_id":0,
 "time":1796740001,"direction":0,"seq":625717,
 "sender":{"user_id":3040035181,"nickname":"伊蕾娜小姐"},
 "segments":[{"type":"text","data":{"text":"..."}}],"raw_message":"..."}
```

`direction`：0=别人、1=自己。`segments` 目前为文本（40800 protobuf 解出的 45101），图片/回复等字段在协议层扩展。

## ④ 接入 Bot

`config.json`：

```json
{"watcher": {"jsonl": "/tmp/nb-events.jsonl", "poll": 1.0, "enabled": true}}
```

`bot.mode="mock"` 也可只靠 watcher 提供事件；`bot.mode="ui"` 时 watcher 提供入站消息、UI 负责出站动作（发送/撤回/引用）。

## 已知限制

- 需要先有**明文库**；内置 SQLCipher 流式解密在路线图 (M3) 中。
- 撤回/入群等 notice 事件目前由 bot 主动动作触发；真实库中他人撤回的识别依赖 40011 系统消息解析（下一步）。
- 游标以时间为序；时钟回拨或库被重写时需要 `--start-ts` 重置。
