# OneBot v11 兼容说明

监听：
- HTTP API：`POST http://127.0.0.1:6700/<action>` 或 `POST /` + `{"action","params","echo"}`
- 正向 WebSocket：`ws://127.0.0.1:6701/api/ws`（连接后收事件，可发 action）
- 反向 WebSocket：配置 `reverse_ws_urls` 后由 NekoBot 主动连接
- HTTP POST 上报：事件按 `post_format` 推送（后续 M1 完成）

鉴权：`Authorization: Bearer <token>`、裸 token、或 `?access_token=`。

已实现 action（62 个）：get_login_info / get_self_info / get_status / get_version_info / get_friend_list / get_group_list / get_group_info / get_group_member_list / get_group_member_info / get_stranger_info / get_recent_contact / send_private_msg / send_group_msg / send_msg / send_forward_msg / send_group_forward_msg / send_private_forward_msg / delete_msg / get_msg / get_forward_msg / get_group_msg_history / get_friend_msg_history / can_send_image / can_send_record / get_image / get_record / get_file / get_group_system_msg / get_group_honor_info / get_group_at_all_remain / get_cookies / get_csrf_token / get_credentials / get_online_clients 等；不支持项返回 retcode 1401。

事件：message（private/group）、message_sent、notice（friend_recall/group_recall/group_increase/decrease）、meta_event（lifecycle/heartbeat）、request 预留。

示例：

```bash
curl -s -X POST http://127.0.0.1:6700/send_group_msg \
  -H 'Content-Type: application/json' \
  -d '{"group_id":741234567,"message":[{"type":"text","data":{"text":"hello"}}],"echo":1}'
```

```json
{"status":"ok","retcode":0,"data":{"message_id":7536080531457314816},"echo":1}
```

## 回复（引用）消息

`send_private_msg` / `send_group_msg` / `send_msg` 的 `message` 数组里带 `{"type":"reply","data":{"id":"<message_id>"}}` 段时，会走 `ActBackend.reply_text()`：在真实客户端里先定位原消息（历史窗口搜索 + 「定位到聊天」+ 文本校验），再右键「引用」发送，最后回读校验。Mock 后端同样支持（`extra.reply_to`，事件里会回显 reply 段）。

```json
{"action": "send_group_msg", "params": {"group_id": 123, "message": [
  {"type": "reply", "data": {"id": "0"}},
  {"type": "text", "data": {"text": "收到"}}
]}}
```
