---
name: consented-capture
description: 查询前台聊天窗口采集、暂停与恢复、调整原图保留策略、录入用户提供的文字。
---

# 采集与保留

## 采集设置与结果核实

- probe 确认绑定后查 watch_status。macOS 与 Windows 均支持实时前台微信窗口采集与本机离线 OCR（Linux 仅支持 policy_only 策略保存与资料整理）。不会同步或远程控制其他设备。可用文字录入、查询本机既有记录，或预览资料卡截图。未运行的 OCR 或资料完整性检查只写“未验证”。
- 先读后改，明确确认后才执行。更改保留期先调用 retention_preview。watch_config 只传用户指定的字段，watch_pause 的 minutes=120 表示暂停两小时，watch_resume 清除暂停策略。每次写入后再查 watch_status，分别报告时段 hours、间隔 interval_seconds（秒）、原图保留 retention_days（天，0 为关闭自动清理）、paused 和 resume_at（本地时间）。按“已核实、已保存、未执行或未知”分列。若 capture_supported=false（如 Linux），只能说策略已保存，不能声称已启动、暂停了真实进程或正在清理图片。
- last_capture 是本次服务成功处理时间，last_stored_at 是当前库最近可见的采集入库时间，均非聊天发送时间。缺失、空值或失败就写“未知/无可核实记录”。需要内容时按授权查询 recent_captures 或 recent_messages，只有与目标时间匹配才引用。last_result 和 last_filter_reason 只能说明最近一次结果，不能用一小时零记录断定空库、授权失败或 OCR 故障。用户要求文件时按指定路径和格式写入并核对，未经允许不导出私人正文。

以下关于前台、进程启动和实际截屏的说明适用于 macOS 与 Windows。

先通过 wsa-runtime 的 watch_status 核对状态。说明进程运行、是否在时段内、上次成功记录及原图开关。登录自启、服务运行、微信前台和成功入库是四件事。只有微信在前台并显示可采集窗口（一对一私聊、含本地已知好友发言的群聊或朋友资料页）时才能记录，切换应用后不采集。若长期未更新，说明窗口焦点或本机采集状态可能影响记录，不声称已获得全部历史记录。

开始或恢复前，分别说明群聊好友发言和资料页采集的当前开关状态。两项默认开启，资料页可能保存微信号、电话和头像。说明间隔、当前可见窗口可能包含左栏和输入框、保留原图与否及后台持续运行。明确授权后使用 watch_start 或 watch_resume，已有运行任务不重复启动。用户要求暂停或停止时直接按范围操作并回读，不能误把停止本次任务当作取消登录自启。授权导入本人提供的正文使用 add_transcript。

调整策略用 watch_config，只传用户要求的项。原图保留期默认 7 天，0 关闭定期清理。先用 retention_preview 说明影响范围。仅清理归属和文件身份可核实的过期原图，保留文字、承诺及记忆。不得清除聊天记录或修改本机系统设置。定时简报只在 WorkBuddy 管理。

### 完整窗口定时存档

默认不保存完整窗口。仅用户明确同意完整微信窗口（含群聊、登录页、侧栏、草稿）落盘后，才能在 watch_config 同时设置 keep_images=true 和 save_full_window=true，沿用用户选定的间隔和保留期。save_full_window=false 恢复私聊裁剪模式（仅通过标题检查的窗口留图，每次均保存，正文识别失败仍保留），keep_images=false 关闭所有留图。存档在本机，勿打开或上传存档中的群聊。只有成功识别的一对一私聊文字、群聊中本地已有联系人的发言（带群聊来源标记）以及朋友资料卡信息进入资料库。

查询今日采集或排障时先执行 watch_status，原样引用 diagnosis.summary 和 diagnosis.code。分列本地日期 today.date、今日留存截图登记 today.saved_frames、今日可见新增文字片段 today.inserted、当前 OCR 队列 today.ocr_pending。服务停止时队列为 0，不表示全部历史识别成功。顶层计数按 counter_scope 区分本次运行 session 和停服时的今日 today。未知值不得填零。recent_captures 仅查最近一小时的文字入库，不接受全天参数，不能据此推算今日数据。最近保存时间用 last_saved_at。存档模式下即使 OCR 跳过、失败或重复也保留截图。retention_preview 包括独立存档和旧版已登记图片。
