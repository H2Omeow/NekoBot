# 路线图

## v0.0.x 脚手架（当前）
- [x] 仓库、许可、clean-room 声明、设计文档
- [x] 事件协议（JSONL）与 Rust watcher 骨架（明文库轮询）
- [x] Python 核心骨架：事件去重、插件注册、配置加载
- [x] AT-SPI/XTest 动作层接口定义（stub + 契约测试）
- [x] Xvfb 开发脚本

## v0.1.0 事件层可用
- [ ] watcher 接入增量解密（复用 qqnt-chat-export 的流式解密，或直接调用其二进制）
- [ ] WAL 尾随 + checkpoint 处理 + `msg_id` 去重
- [ ] 群/私聊事件、@ 识别、引用关系
- [ ] systemd user unit / 容器部署说明

## v0.2.0 动作层最小闭环
- [ ] AT-SPI：窗口发现、会话打开、聊天记录搜索、定位到聊天（含 AutomationId 校验）
- [ ] 发送：剪贴板 + Enter + 回读校验（引用回复）
- [ ] 撤回与错误上报
- [ ] `nekobot smoke` 自检命令（发送→回读→撤回）

## v0.3.0 插件与体验
- [ ] 插件 API（on_message、on_mention、命令解析、限流、白名单）
- [ ] 内置插件：echo、帮助、定时提醒、群管理
- [ ] OneBot v11 HTTP/WS 适配器（只读事件 + 发送动作）
- [ ] 多会话并行窗口 + 基准数据
- [ ] 可观测性：指标、结构化日志、审计

## v0.4.0 跨平台（按需）
- [ ] Windows UIA 后端（契约与 Linux 相同）
- [ ] 打包（PyInstaller/wheel）与文档

## v1.0.0
- [ ] 稳定性：72h 压测、故障恢复、窗口隐藏/恢复、焦点抢占
- [ ] 安全：动作白名单、速率限制、审计
- [ ] 文档与示例完善
