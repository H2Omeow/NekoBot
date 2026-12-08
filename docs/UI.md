# UI 动作后端（真实 QQ 客户端）

`bot.mode = "ui"` 时，`AtSpiAct`（`bot/nekobot/act_real.py`）通过 AT-SPI + xdotool 驱动官方 QQ 客户端，不修改、不注入客户端。

## 依赖

- `python3-gi`、`at-spi2-core`（Debian/Ubuntu 默认已装）
- `xdotool`；粘贴输入需要 `xclip`
- QQ 启动参数加 `--force-renderer-accessibility`（QT_ACCESSIBILITY=1）
- X11 或 XWayland；窗口必须可见（最小化/托盘时无法操作）

## 已验证能力（2026-12-08，QQ 3.2.30 Debian 13）

| 动作 | 状态 | 说明 |
|---|---|---|
| 发现窗口 / 读取会话标题 | ✅ | `chat-header__contact-name` |
| 搜索并打开会话 | ✅ | 搜索框 `main-search__search-input` + 回车 |
| 发送文本 | ✅ | 剪贴板粘贴 + 回车/发送按钮；发送前校验编辑器内容 |
| 撤回最近消息 | ✅ | 右键文本节点 → 撤回 → 确认 |
| 数据库消息 ID 定位 `locate()` | ✅ | 历史窗口搜索→定位到聊天→主窗口文本校验 |
| 引用回复 `reply_text()` | ✅ | 定位后右键「引用」→输入→发送，实测通过 |

## 关键实测结论

1. **EditableText 直写无效**：QQ 的 ProseMirror 编辑器暴露 `EditableText`，但 `Atspi.EditableText.set_text_contents()` 不生效（内容仍为空）→ 必须走剪贴板+焦点。这意味着**同一 X display 内发送天然串行**。
2. 消息正文以 `static` 节点呈现，`ml-item` 容器 `Name` 为空且 bounds 不稳定；定位消息应按文本节点查找。
3. 编辑器文本需从子节点（`paragraph`/`static`）读取，容器节点只返回对象替换符 `\ufffc`。
4. 窗口隐藏后无法操作，需 DBus 托盘激活恢复：

```bash
dbus-send --session --dest=:1.160 /StatusNotifierItem \
  org.kde.StatusNotifierItem.Activate int32:0 int32:0
```

## 并发模型

- 单账号：读并行、发送串行（焦点/剪贴板全局唯一）；
- 多账号：每账号独立 HOME + 独立 Xvfb + 独立实例。

## 运行

```bash
DISPLAY=:0 PYTHONPATH=bot python3 scripts/ui_smoke.py 10003 example-user
```
