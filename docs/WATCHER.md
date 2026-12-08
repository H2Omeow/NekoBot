# 事件层（watcher）与 JSONL 协议

NekoBot 的事件来源有两种：**demo/测试**与**真实 QQ 数据库**。真实模式分两段：

```
QQ 本地库 nt_msg.db (SQLCipher)
   └─(1) 解密：qqnt-export（流式，含 WAL 帧回放）→ nt_msg.plain.db
        └─(2) nekobot-watcher：轮询 (40050, 40001) 游标 → JSONL 事件
             └─(3) NekoBot WatcherIngest：JSONL → Store → EventBus → 各协议端
```

## ① 解密（内置，v0.5.0+）

watcher 现在**直接读加密库**：检测 1024 字节伪头（偏移 0x20 为 `QQ_NT DB`）→ 短暂
`SIGSTOP` QQ（快照一致性，读取后立即 `SIGCONT`）→ SQLCipher 流式解密 → 回放 `-wal`
已提交帧 → 写入缓存 `<db>.plain.db`（mtime 比源库新时自动复用）。

```bash
cargo build -p nekobot-watcher --release
./target/release/nekobot-watcher \
  --db ~/.config/QQ/nt_qq_<hash>/nt_db/nt_msg.db \
  --key-file ~/.qqnt-key \
  --cache-dir ~/.cache/nekobot \
  --jsonl /tmp/nb-events.jsonl \
  --self-id 10001 \
  --start-ts $(date -d '1 hour ago' +%s)
```

- 密钥：16 字节 ASCII 或 32 位 hex（也接受 `x'…'`）；`qqnt-desktop --cli --extract-key`
  或本仓库后续的 UI 助手可获得。
- 页格式：4096 页；密文 `[0..4048)`，IV `[4048..4064)`，HMAC-SHA1 `[4064..4084)`
  覆盖 `page[0..4064)`+页号(LE)；page 1 从偏移 16 起、并补 `SQLite format 3\0`。
- KDF：PBKDF2-HMAC-SHA512(pass, salt, 4000, 32)；HMAC key 用 `salt^0x3a` + 2 轮。
- WAL：帧头 24B（页码/库大小/盐/校验和），仅回放已提交帧；校验和按头 magic 自动判别
  BE/LE。实测一次拉取（2.1GB 库 + 39 帧）约 17s，产出 519 条事件。
- 若 QQ 曾留下损坏页导致某表不可读，watcher 会明确提示一条一次性恢复命令：
  `sqlite3 <plain> '.recover' | sqlite3 <fixed>`，之后 `--db <fixed>` 继续使用。

> 旧方案仍可用：`qqnt-desktop --cli --db-dir … --key-file … --work …` 先产出明文，
> 再以 `--db <plain>` 运行 watcher。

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
- 真实库实测：2.1GB 加密库 → 解密+WAL+轮询 17s → 519 行事件（含自身 1 行）。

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
