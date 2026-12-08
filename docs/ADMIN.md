# 管理后台

启动后访问 `http://127.0.0.1:6710/`。

- 登录：配置 `admin.password` 为空时自动登录；否则 `POST /api/login {"password":"..."}` 换取 HttpOnly Cookie。
- Dashboard：自身账号、运行时长、消息数、事件数、动作数、连接状态、后端 health。
- 事件流：SSE `GET /api/events/stream`；日志流 `GET /api/logs/stream`。
- 调试台：`POST /api/console {"action":"get_status","params":{}}`，返回 OneBot 结构。
- 配置：`GET /api/config`（token/password 掩码）、`PUT /api/config` 保存白名单段。
- 测试消息：`POST /api/demo/send {"kind":"group","chat_id":1,"user_id":2,"text":"hi"}`。

配置项见 `config.example.json`。
