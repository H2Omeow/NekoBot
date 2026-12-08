# NekoBot

**真客户端 QQ 机器人** —— 不修改 QQ、不注入、不破解协议。事件来自本地数据库解密，动作走官方客户端 UI（AT-SPI + XTest）。

> 状态：**脚手架阶段（v0.0.1）**。设计文档先行，UI 动作层与事件层按里程碑推进。

## 为什么

- 官方/协议机器人被持续打击（NapCat、snowluma 均因律师函删库）。
- 真正稳定的路子是：**读自己的本地数据库**（离线、只读、可验证）+ **驱动官方客户端界面**（收发都经过真实客户端）。
- 参考项目（仅阅读架构，不复制代码）：QuitBot、dsh-qq-automate、QQBackup/nt_msg_db_util、PyWxDump、wxauto。
- 本仓库为 **clean-room 实现**（见 `docs/CLEANROOM.md`），MIT 许可。

## 架构

```
QQ DB (nt_msg.db-wal) ──> [watcher] ──JSONL events──> [nekobot core]
                                                       │
                              ┌────────────────────────┴──────────────┐
                              ▼                                       ▼
                        [act layer]                              [plugins]
                 AT-SPI 语义定位 / XTest 剪贴板粘贴         OneBot HTTP / WS（可选）
                              │
                              ▼
                       真实 QQ 客户端（Xvfb / 桌面）
```

- **watcher（Rust）**：增量解密 + WAL 尾随 + 消息事件（`40001` 消息ID、`40030` 群号、`40050` 时间戳、`40013` 方向、`40033` 发送者 QQ、`40800` protobuf）。
- **core（Python）**：事件路由、去重、限流、会话状态机、插件生命周期。
- **act（Python）**：官方客户端 UI 自动化 —— AT-SPI 定位控件、XTest 输入、剪贴板粘贴、发送后回读校验。
- **protocol**：JSONL 事件与 OneBot v11 的映射（可选对外）。

## 仓库结构

```
crates/protocol     # 事件与消息模型（serde）
crates/watcher      # 数据库尾随 + JSONL 事件输出
bot/nekobot         # 机器人核心、act 层、插件
docs/               # 设计、并行窗口、clean-room、路线图
scripts/dev-xvfb.sh # 无头环境启动 QQ（Xvfb + openbox + D-Bus + 托盘）
```

## 演示

见 [docs/DEMO.md](docs/DEMO.md)：5 分钟启动并在 v11/v12/Satori 上收发消息。

## 事件层（watcher）

真实消息来源：解密后的 `nt_msg.plain.db` → `nekobot-watcher` → JSONL → NekoBot 事件总线。
详见 [docs/WATCHER.md](docs/WATCHER.md)。实测：2.0GB 库 → 519 条事件/0.75s，ingest 后 Store 518 条消息。

## 快速开始（开发）

```bash
# 1) 无头启动 QQ（需要 linuxqq 已安装，账号需已登录过一次）
./scripts/dev-xvfb.sh

# 2) 事件流（先用 qqnt-chat-export 解出的明文库验证）
cd crates && cargo run -p nekobot-watcher -- --db ~/.cache/qqnt-desktop/work/nt_msg.plain.db --jsonl

# 3) 机器人核心
cd bot && python3 -m nekobot --config ../examples/nekobot.toml
```

## 许可与合规

- 仅供**自己的账号**、自用与研究；不得用于群发、骚扰、营销或违反腾讯服务条款的用途。
- 本仓库不包含、不复制任何第三方 GPL/非商业许可项目的代码；接口设计参考其公开文档与行为。

## 演示

见 [docs/DEMO.md](docs/DEMO.md)：5 分钟启动并在 v11/v12/Satori 上收发消息。

## 事件层（watcher）

真实消息来源：解密后的 `nt_msg.plain.db` → `nekobot-watcher` → JSONL → NekoBot 事件总线。
详见 [docs/WATCHER.md](docs/WATCHER.md)。实测：2.0GB 库 → 519 条事件/0.75s，ingest 后 Store 518 条消息。

## 快速开始

```bash
export PYTHONPATH=$PWD/bot
python3 -m nekobot demo        # 演示数据 + OneBot HTTP/WS + 管理后台
# http://127.0.0.1:6710 打开管理后台
python3 -m nekobot run --config config.example.json
```

## 协议支持

- OneBot v11（HTTP + 正向/反向 WS + token/echo）✅
- OneBot v12（WS 事件 + HTTP actions）✅
- Satori v1（Koishi：WS READY/事件 + HTTP API）✅
- Webhook（HMAC-SHA256 签名 POST，可过滤事件类型）✅
- 消息动作：Mock 后端全可用；`bot.mode=ui` 时由 AT-SPI 驱动真实 QQ（发送/撤回已实测，见 docs/UI.md）。

## 测试

```bash
PYTHONPATH=bot python3 -m unittest discover -s tests -v
```
