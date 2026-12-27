---
name: wechat-watch
description: 在社交人脉助手中检查聊天窗口采集服务、调整时段和间隔、暂停恢复及管理原图保留。无需单独安装技能。
---

# 微信后台采集

## 采集设置与结果核实

- probe 确认绑定后查 watch_status。macOS 与 Windows 均支持实时前台微信窗口采集与本机离线 OCR（Linux 仅支持 policy_only 策略保存与资料整理）。不会同步或远程控制其他设备。可用文字录入、查询本机既有记录，或预览资料卡截图。未运行的 OCR 或资料完整性检查只写“未验证”。
- 先读后改，明确确认后才执行。更改保留期先调用 retention_preview。watch_config 只传用户指定的字段，watch_pause 的 minutes=120 表示暂停两小时，watch_resume 清除暂停策略。每次写入后再查 watch_status，分别报告时段 hours、间隔 interval_seconds（秒）、原图保留 retention_days（天，0 为关闭自动清理）、paused 和 resume_at（本地时间）。按“已核实、已保存、未执行或未知”分列。若 capture_supported=false（如 Linux），只能说策略已保存，不能声称已启动、暂停了真实进程或正在清理图片。
- last_capture 是本次服务成功处理时间，last_stored_at 是当前库最近可见的采集入库时间，均非聊天发送时间。缺失、空值或失败就写“未知/无可核实记录”。需要内容时按授权查询 recent_captures 或 recent_messages，只有与目标时间匹配才引用。last_result 和 last_filter_reason 只能说明最近一次结果，不能用一小时零记录断定空库、授权失败或 OCR 故障。用户要求文件时按指定路径和格式写入并核对，未经允许不导出私人正文。

以下关于前台、进程启动和实际截屏的说明适用于 macOS 与 Windows。

采集服务启动后，默认采集一对一私聊、群聊中已知好友发言和朋友资料页（含电话、微信号及头像）。capture_group_friends 和 capture_friend_cards 默认均开启，可通过 watch_config 分别关闭。启动前用 watch_status 核对并说明实际范围，保留用户已关闭的设置。顶部标题含括号人数的窗口为群聊：群聊本身不建联系人、陌生群成员发言跳过，仅采集本地已有联系人在群内的发言并标记来源群聊名称（`group_name`），展示这些对话时也需注明来自哪个群聊。系统页、未知页均跳过，不读左栏。截图时间不等于发言时间，误识别时请提醒用户核对。

“过去一小时私聊有哪些消息”调用 recent_messages，按采集时间查看去重后的可辨识文字气泡。查文字入库次数用 recent_captures，今日留存截图登记查 watch_status.today.saved_frames。只问数量用 summary_only=true。search_messages 同时检索有明确时间的记录和还原结果。direction 为 incoming 时推测对方发送，outgoing 时推测本人发送，未知不要猜测。time_anchor 是附近的界面分隔时间，含推断，不可替代 message_at，不据此自动指派责任人、计算期限或写入记忆。

只通过本专家的 wsa-runtime 和它的调用表操作。不要寻找同名全局技能。用户只在当前对话里选择和确认。不要将脚本、路径、确认词或记录编号交给用户操作。

- 问“现在会截屏吗”先看 watch_status。依次核对 state、hours、paused、last_capture、last_result 和 errors。没有 last_capture 时说明本进程暂无成功记录。即使运行中也只处理前台可见的微信窗口。今天新增的片段不代表完整聊天。
- 开启前按 consented-capture 说明采集范围和保留规则。仅在 macOS 或 Windows 获用户确认后使用 watch_start，随后回读。本专家不修改系统设置或登录项，也不为排查问题启动第二个进程。
- “暂停两小时”使用 watch_pause 和 minutes=120。恢复用 watch_resume，停止用 watch_stop。工作时段或间隔用 watch_config，保留其他设置。变更后回读，报告生效时段与剩余限制。
- 调整原图清理前先看 retention_preview，天数默认 7 天。不要把定时提醒写进采集服务。用户要求安排每日提醒时在 WorkBuddy 查询是否已有同一任务，确认时间后只设置通用提示，查看内容须用户主动发起。

查询“过去一小时采集了什么”用本专家 wsa-runtime 的 recent_captures，无需搜索词或先读简报。只问统计时用 summary_only=true。报告本地起止时间和可读、待确认数量，按采集时间概括已返回的正文，注明还有后续页。多张截图可包含相同内容或旧消息，禁止推断为刚收到的消息。没有可读正文时，不翻查原图、侧栏或待确认内容。

### 采集诊断

先读 watch_status 的 diagnosis.summary 和 code。区分服务是否运行、最近一次处理结果和真正写入。last_text_insert_at、last_text_source 和 last_card_write_at 指本次服务的最近新增文字及资料卡写入，不是发言时间。private_inserted 统计新增私聊采集记录，group_inserted 统计新增好友群发言，分别用 private_duplicates 和 group_duplicates 查看重复记录。saved_frames 是留图次数。error_unconfirmed 表示上次异常后尚未确认恢复，结合 diagnosis.unresolved_stages 中尚待核实的阶段和时间说明，不能仅因已保存截图就宣称 OCR 恢复。

用 watch_status 查看 last_result、last_filter_reason 与 last_filter_at。background_app（微信不在前台）、screen_locked（系统锁屏）、no_visible_window（微信在前台但无可见窗口，窗口恢复后自动继续）与 window_switched（采集期间窗口切换）均属于正常跳过，不计入 errors。group 表示群聊未产生可入库的好友发言，需核对开关与好友匹配情况，system 表示系统界面。empty_header（未定位右侧会话区或标题为空）、missing_divider、missing_title、weak_title、missing_search、ambiguous_title、ambiguous_marker、no_wide_match、conflicting_title 为标题证据不足，empty_body 为正文识别为空。证据不足会在下一个采集周期重试。真实异常会记录 last_error_stage、last_error_reason、last_error_at、consecutive_errors、backoff_until 与恢复时间 recovered_at，并对连续真实异常自动退避重试。原因仅对应最后一次过滤，结合时间报告。unchanged 仅表示画面相同，不能当成已入库。不得推测缺少权限、关闭群聊过滤或直接读取原图。

### 完整窗口定时存档

默认不保存完整窗口。仅用户明确同意完整微信窗口（含群聊、登录页、侧栏、草稿）落盘后，才能在 watch_config 同时设置 keep_images=true 和 save_full_window=true，沿用用户选定的间隔和保留期。save_full_window=false 恢复私聊裁剪模式（仅通过标题检查的窗口留图，每次均保存，正文识别失败仍保留），keep_images=false 关闭所有留图。存档在本机，勿打开或上传存档中的群聊。只有成功识别的一对一私聊文字、群聊中本地已有联系人的发言（带群聊来源标记）以及朋友资料卡信息进入资料库。

查询今日采集或排障时先执行 watch_status，原样引用 diagnosis.summary 和 diagnosis.code。分列本地日期 today.date、今日留存截图登记 today.saved_frames、今日可见新增文字片段 today.inserted、当前 OCR 队列 today.ocr_pending。服务停止时队列为 0，不表示全部历史识别成功。顶层计数按 counter_scope 区分本次运行 session 和停服时的今日 today。未知值不得填零。recent_captures 仅查最近一小时的文字入库，不接受全天参数，不能据此推算今日数据。最近保存时间用 last_saved_at。存档模式下即使 OCR 跳过、失败或重复也保留截图。retention_preview 包括独立存档和旧版已登记图片。

文字识别仅使用微信右侧会话面板。左侧搜索框、加号和列表不参与判定。无法定位面板时不退回整屏识别。截图保存次数与新增正文数分开报告。

### 截图时间估算
优先使用已核实的消息时间、明确发言日期和微信日期标记。实时采集缺少日期且无旧记录冲突时，用截图时间戳推算至小时。date_source 为 screenshot_clock 表示微信时分搭配截图日期，screenshot 表示仅用截图小时。显示 estimated_date、estimated_hour，标为估算，原始 captured_at 保留。跨午夜两小时内能明确匹配前晚的时分按前日估算；无法判定就保留未知。手动导入和回看旧记录不按今天补日期。coverage.screenshot_estimated 是估算总数的子集，dated_percent 表示含估算的日期覆盖率，不能称为准确率。不得用截图推算时间确认承诺截止日。
