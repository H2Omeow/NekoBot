# Changelog

## v0.5.0 — 内置 SQLCipher 解密

- 新增 `nekobot-crypto` crate：SQLCipher 4 页格式（4096 页、HMAC-SHA1、PBKDF2-SHA512 4000 轮）、
  密钥文件解析、流式解密、WAL 帧校验与回放、`SIGSTOP` 一致性快照。
- `nekobot-watcher` 可直接读加密 `nt_msg.db`：`--key-file` + `--cache-dir`，自动检测/解密/缓存复用；
  损坏页给出 `.recover` 一次性恢复提示。
- 4 个 Rust 单测（含 WAL 回放）；真实库验证 2.1GB → 519 事件/17s。
- 文档：`docs/WATCHER.md` 更新；版本号 0.5.0。

## v0.4.0 (2026-12-08)

- 事件层真库联调：qqnt-export 解密 → `nekobot-watcher` JSONL → `WatcherIngest` → Store/EventBus
- 真库实测：2.0GB nt_msg、1 小时窗口 519 行 JSONL、0.75s；ingest 得 518 条消息 + self 事件
- `delete_msg` 撤回后推送 OneBot `notice/group_recall|friend_recall` 事件
- 新增 `tests/test_watcher_ingest.py`（ingest 与 notice 用例）；22 个 Python 单测全绿
- docs/WATCHER.md（流水线、命令、JSONL schema、限制）

## v0.3.0 (2026-12-08)

- `locate(message_id)`：QQ 历史窗口搜索 → 右键「定位到聊天」→ 主窗口文本校验，跨虚拟化/懒加载
- `reply_text(message_id, text)`：定位后右键「引用」→ 输入 → 发送，真实 QQ 3.2.30 实测通过
- OneBot v11 `reply` 段：send_* 消息数组带 reply 段自动走引用回复；事件与 CQ 码同步携带
- `AtSpiAct.search_query()`：自动从消息文本提取可搜索片段（去括号/emoji）
- 20 个 Python 单测；真实客户端端到端（定位→引用→撤回）验证

## v0.2.0 (2026-12-08)

- 多协议适配器：OneBot v12（WS 事件 + HTTP actions）、Satori v1（Koishi WS/HTTP）、通用 Webhook（HMAC 签名 + 重试 + 事件过滤）
- 配置 `protocols` 段，可与 OneBot v11 同时开启；后台显示各适配器状态
- AT-SPI UI 动作后端：真实 QQ 客户端上完成 打开会话 / 发送 / 撤回 全链路实测
- 结论文档：QQ ProseMirror 的 EditableText 直写无效，发送需剪贴板+焦点串行
- 19 个 Python 单测；`scripts/ui_smoke.py`；docs/UI.md

## v0.1.0 (2026-12-08)

- OneBot v11：62 actions、HTTP API、正向 WebSocket、反向 WS 客户端、token/echo、数组与 CQ 码
- 管理后台：登录、Dashboard、SSE 事件/日志、调试台、配置编辑
- Store/EventBus/CQ 编解码/Mock 后端/JSONL 事件摄取/demo 数据
- Rust 事件协议 crate + watcher 骨架；CI；13 个单测
