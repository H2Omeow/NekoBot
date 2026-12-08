# 演示与接入（5 分钟）

## 1) 一键启动

```bash
cd NekoBot
PYTHONPATH=bot python3 -m nekobot demo
```

输出（默认端口）：

| 服务 | 地址 | 说明 |
|---|---|---|
| OneBot v11 HTTP | http://127.0.0.1:6700 | `POST /<action>` 或 `POST /` 通用体 |
| OneBot v11 WS | ws://127.0.0.1:6701/ | 正向 WS，同端口即 `/api/ws` 别名 |
| OneBot v12 WS/HTTP | 6720 / 6721 | 事件 + `send_message` 等 |
| Satori v1 WS/HTTP | 6730 / 6731 | `/v1/ws`、`/v1/message.create` |
| 管理后台 | http://127.0.0.1:6710 | 无密码时自动登录；生产请设置 `admin.password` |

## 2) OneBot v11 快速自测

```bash
curl -s http://127.0.0.1:6700/get_login_info | jq
curl -s -X POST http://127.0.0.1:6700/send_group_msg -H 'Content-Type: application/json' \
  -d '{"group_id":10001,"message":[{"type":"text","data":{"text":"hello"}}],"echo":"e1"}' | jq
curl -s -X POST http://127.0.0.1:6700/send_group_msg -H 'Content-Type: application/json' \
  -d '{"group_id":10001,"message":[{"type":"reply","data":{"id":"123"}},{"type":"text","data":{"text":"收到"}}]}' | jq
```

事件流：`ws://127.0.0.1:6701/`（数组格式），`?access_token=` 或 `Authorization: Bearer` 鉴权。

## 3) OneBot v12

```bash
curl -s -X POST http://127.0.0.1:6721/send_message -H 'Content-Type: application/json' \
  -d '{"detail_type":"group","group_id":10001,"message":[{"type":"text","data":{"text":"v12"}}]}' | jq
```

WS：连 `ws://127.0.0.1:6720/`，先收 `{"type":"meta","detail_type":"lifecycle"}`，之后是 `message` 事件。

## 4) Satori（Koishi）

- WS：`ws://127.0.0.1:6730/v1/ws`（可带 `?token=`）
- HTTP：`POST /v1/message.create`：

```bash
curl -s -X POST http://127.0.0.1:6731/v1/message.create -H 'Content-Type: application/json' \
  -d '{"channel_id":"10001","content":"<text>hi satori</text>"}' | jq
```

## 5) 接入真实 QQ（UI 模式）

```json
{
  "bot": {"self_id": 10001, "nickname": "NekoBot", "mode": "ui"},
  "onebot": {"http_port": 6700, "ws_port": 6701, "access_token": "changeme"},
  "admin": {"enabled": true, "port": 6710, "password": "changeme"},
  "watcher": {"enabled": false}
}
```

要求：QQ 以 `--force-renderer-accessibility` 启动、窗口可见；`xdotool`、`xclip` 可用。发送/撤回/引用回复/`locate` 已在真实 QQ 3.2.30 验证。

事件来源二选一（或同时）：
- UI 轮询：`bot.mode="ui"` 时由动作层回读；
- 数据库 watcher：`docs/WATCHER.md` 配好后设置 `watcher.jsonl`。

## 6) 管理后台

打开 / 后可用：状态卡片、SSE 事件/日志、调试台（16 个常用 action）、配置编辑（保存到 `config.json`）。

## 7) 常见问题

- **端口占用**：`config` 里改端口，或 `lsof -i :6700` 查占用。
- **401**：`onebot.access_token` 非空时必须带 token。
- **收不到事件**：确认客户端先完成 WS 握手再触发消息；v11 事件是数组格式。
- **Windows**：Python 3.10+；UI 动作层暂只支持 Linux/X11（Windows 用 UIA 在路线图上）。
