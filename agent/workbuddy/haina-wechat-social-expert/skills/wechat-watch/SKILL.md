---
name: wechat-watch
description: 在社交助手中检查微信采集服务、调整时段和间隔、暂停恢复及管理原图保留。无需单独安装技能。
---

# 微信后台采集

只通过本专家的 wsa-runtime 和它的调用表操作。不要寻找同名全局技能。用户只在当前对话里选择和确认。不要将脚本、路径、确认词或记录编号交给用户操作。

- 问“现在会截屏吗”先看 watch_status。依次核对 state、hours、paused、last_capture、last_result 和 errors。没有 last_capture 时说明本进程暂无成功记录。即使运行中也只处理前台可见的微信窗口。今天新增的片段不代表完整聊天。
- 开启前按 consented-capture 说明采集范围和保留规则。仅在 macOS 获得本人授权后使用 watch_start，随后回读。系统录屏权限需本人授予。不要为排查问题启动第二个进程或修改登录项。
- “暂停两小时”使用 watch_pause 和 minutes=120。恢复用 watch_resume，停止用 watch_stop。工作时段或间隔用 watch_config，保留其他设置。变更后回读，报告生效时段与剩余限制。
- 调整原图清理前先看 retention_preview，天数默认 7 天。不要把定时提醒写进采集服务。用户要求安排每日提醒时在 WorkBuddy 查询是否已有同一任务，确认时间后只设置通用提示，查看内容须用户主动发起。

查询“过去一小时采集了什么”用本专家 wsa-runtime 的 recent_captures，无需搜索词或先读简报。只问统计时用 summary_only=true。报告本地起止时间和可读、待确认数量，按采集时间概括已返回的正文，注明还有后续页。多张截图可包含相同内容或旧消息，禁止推断为刚收到的消息。没有可读正文时，不翻查原图、侧栏或待确认内容。
