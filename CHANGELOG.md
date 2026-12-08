# Changelog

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
