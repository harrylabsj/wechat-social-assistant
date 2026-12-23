---
name: wsa-runtime
description: 供海纳在 WorkBuddy 内检查并调用本专家内置的人脉助手服务。可打开人脉工作台，适用于一切本地资料、状态和写入操作。
---

# 本机服务

仅处理一对一私聊。顶部标题含括号人数的窗口为群聊，群聊、系统页、未知页均跳过，不查群聊、不读左栏、不绕过过滤查看历史原文。截图时间不等于发言时间，误识别时请提醒用户核对。

“过去一小时私聊有哪些消息”调用 recent_messages，按采集时间查看去重后的可辨识文字气泡。查截图入库次数才用 recent_captures。只问数量用 summary_only=true。search_messages 同时检索有明确时间的记录和还原结果。direction 为 incoming 时推测对方发送，outgoing 时推测本人发送，未知不要猜测。time_anchor 是附近的界面分隔时间，含推断，不可替代 message_at，不据此自动指派责任人、计算期限或写入记忆。

以下操作由专家内部执行，用户只在 WorkBuddy 中作决定。通过本技能目录定位 scripts，不依赖工作目录。先看 references/commands.md 的操作表。不要猜测 API。

1. 已内置服务，无需安装其他技能。首次访问用本技能 scripts/run.sh probe。Windows 使用 scripts/run.ps1 加同样参数。需要 Python 3.11+，未检测到时说明前提，可先根据用户提供的文字在对话内整理。ready 可直接使用。needs_init 表示没有主库，说明将在本机创建私人资料库，用户明确同意后用 initialize。legacy 表示发现旧资料，说明将创建升级副本，保留原库且不会管理旧图，获得单独授权后才用 upgrade-copy。两种操作均需按调用表通过标准输入传确认参数，执行后重新探测。初始化不授权截图，也不设置提醒。固定提醒无需探测。
2. 每次执行使用 `bash "<本技能目录>/scripts/run.sh" 操作名`。有参数时用空格分隔操作名和单独的 `-` 参数，例如 `bash scripts/run.sh search_messages -`，将规范 JSON 对象通过标准输入传入。不得把用户文字拼进 shell，禁止传数据库路径、程序、网址、Agent 身份或口令。按真实返回的 ok、data 和 error 处理。
3. 已有绑定冲突或版本不匹配，保留现场，说明本机服务未连接并建议在对话中检查绑定。禁止自行降级、另起旧服务、切到独立空库、静默下载或导入数据。权限不足时只说明缺少的系统授权。
4. 变更前核对目标和授权。由专家填入内部确认字段，成功后回读目标状态。版本冲突时刷新，不在新对象上自动重放。不要向用户回显后台标识、完整路径、原始日志或其他联系人资料。

## 调用示例和排错

在本技能目录执行。过去一小时内容直接用 `bash scripts/run.sh recent_captures`。仅核对数量时用下面第一条。示例均为固定输入，实际参数须安全序列化后从标准输入传入。

```bash
printf '%s' '{"summary_only":true}' | bash scripts/run.sh recent_captures -
printf '%s' '{"query":"方案","page":1}' | bash scripts/run.sh search_messages -
printf '%s' '{"query":"方案"}' | bash scripts/run.sh search_transcripts -
```

UNKNOWN_OPERATION 或 INVALID_ARGUMENT 先查命令与参数，只读查询可纠正后重试。BINDING_ERROR 才核对主库绑定，PERMISSION_DENIED 表示访问被拒绝，DATABASE_ERROR 先检查库状态。不能根据一次参数错误断言权限不足或没有记录。写入结果不确定时先回读，不自动重放。

## 打开人脉工作台

当用户说“打开人脉工作台”“人脉看板”“打开 CRM”时，优先在当前 WorkBuddy 会话右侧展示本机的只读工作台。通过本专家 wsa-runtime 技能目录的 `bash scripts/run.sh open_workbench` 无参调用。未就绪先按初始化约定处理。

成功后只使用本次 data.url（必须是 http://127.0.0.1:数字端口/contacts），使用 WorkBuddy 内置浏览器在右侧面板打开。不要用系统浏览器、shell open、外部网站或发布功能。不要把页面的联系人、聊天或待办抄进回复。看到加载结果才说已打开。若宿主未提供内置浏览器控制，给出可点击的本机链接“打开人脉工作台”，提醒在 WorkBuddy 右侧浏览器打开。不要在会话里替用户启用浏览器权限。

只能在工作台浏览、筛选、搜索和刷新。修改仍由当前专家对话执行，写入后提示点击刷新。链接只在本机有效，闲置约 60 分钟自动关闭，再次打开重新调用。不得将链接分享、同步或发布到外部平台。
