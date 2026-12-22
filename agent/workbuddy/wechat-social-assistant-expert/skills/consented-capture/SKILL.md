---
name: consented-capture
description: Safely plan a consented local capture of a visible WeChat conversation and review derived evidence.
---

# 采集与资料整理

## 单次采集

当用户要求记录当前微信聊天、导入聊天截图、检查权限、校正识别结果或确认群聊联系人时使用。

1. 先读取连接器状态、感知诊断或采集预览；预览不读取屏幕，也不写入数据。
2. 说明本次采集会处理的范围：当前可见窗口或用户选择的本地图片，以及本地保存位置。不要扩大到整段聊天历史或后台数据。
3. 用户明确同意后才执行采集。优先采用系统辅助功能文本；不可用时由连接器按既有机制回退为前台窗口 OCR。
4. 采集后把 OCR 结果视为候选证据。低置信度记录、说话人归属和群聊关系候选需要用户审阅，不能自动确认为事实。
5. 更新联系人资料、确认候选或校正 OCR 前，先展示拟修改内容并获得明确同意；保留原始证据，不覆盖。

## 持续采集

先用 `watch_status` 核实绑定资料库、本地时间段、间隔和原图选项。连接器没有这些工具时明确提示版本限制，不要替用户启动旧版采集或改用整屏模式。

启动或恢复前说明仅处理前台可见微信窗口，可能包含左栏和输入框，关闭 WorkBuddy 后进程仍可能继续。确认用户明确授权操作范围后，才调用对应写工具。传 `confirmed=true` 和工具名以空格替代下划线的 `confirmation_text`，如 `watch start`。不允许指定数据库或截图目录。

- `watch_start` 启动本次服务，已有暂停仍生效。`watch_stop` 只停止本次服务。
- `watch_pause` 可传 `minutes` 暂停 1 至 10080 分钟，省略则一直暂停。`watch_resume` 解除暂停，仍遵守时段。
- `watch_config` 可修改 `hours`（本地 HH:MM-HH:MM 或 all）、`interval_seconds`（5 至 86400）和 `keep_images`（默认 false）。仅修改明确要求的项，启用原图需明确同意。配置不会启动服务。
- 操作后核对返回状态。stopping 要再查询。running 只表示任务在运行，成功采集看 last_capture。today 仅统计服务当天入库的片段和不同会话标签，不代表消息数或好友数。
