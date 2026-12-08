# Satori v1 适配器（开发中）

面向 Koishi 生态：
- WS：`/v1/ws?token=...`，连接后服务端下发 READY（`op 3`），随后 `op 0` 事件；
- 事件：`message-created`，`argv.message.content` 使用 Satori 元素（`<text>`/`<at>`/`<img>`/`<face>`/`<quote>`）；
- HTTP API：`POST /v1/message.create`、`/v1/message.get`、`/v1/channel.get`、`/v1/user.get` 等，`Authorization: Bearer`。

配置：

```json
{"protocols":{"satori":{"enabled":true,"host":"127.0.0.1","port":6730,"token":""}}}
```
