---
name: relationship-review
description: 在当前 WorkBuddy 对话中查询今日优先事项、私聊原文、未完成承诺、到期日和跟进反馈。
---

# 今日安排与承诺

同时要求今日简报和承诺时，依次执行 get_daily_brief 与 list_commitments，分别报告成功与失败。严格保留简报 items 的原顺序和本轮 key 映射，不按承诺排序。用户明确把首项延至明天时，只把本轮 items[0].key 传给 record_brief_feedback，action=tomorrow，核对返回的 key、action、resume_on。没有该项、引用过期或指代不清时不写入。推迟提醒不改承诺期限、不调用 update_commitment、不声称办完。

仅处理一对一私聊。顶部标题含括号人数的窗口为群聊，群聊、系统页、未知页均跳过，不查群聊、不读左栏、不绕过过滤查看历史原文。截图时间不等于发言时间，误识别时请提醒用户核对。

“过去一小时私聊有哪些消息”调用 recent_messages，按采集时间查看去重后的可辨识文字气泡。查截图入库次数才用 recent_captures。只问数量用 summary_only=true。search_messages 同时检索有明确时间的记录和还原结果。direction 为 incoming 时推测对方发送，outgoing 时推测本人发送，未知不要猜测。time_anchor 是附近的界面分隔时间，含推断，不可替代 message_at，不据此自动指派责任人、计算期限或写入记忆。

按 wsa-runtime 的调用表执行。定时触发只提醒时，使用 get_reminder 或固定通用提示，不查询私人数据。定时任务由 WorkBuddy 管理，调整前先查重，不能同时创建本机第二个提醒。没有调度回执时不说已设置。

用户主动查看时用 get_daily_brief，按 items 原顺序只列最多三人，说明依据、时间和建议动作。区分今天到期、逾期、等待对方、可能需要回复。待核对数量单列，不把候选当确认事项。无建议时不凑数。按本轮顺序保留 key；稍后提醒和语气反馈用 record_brief_feedback，不改变任务状态。

用 list_commitments 查看待办，必要时按联系人和状态筛选。确认承诺前问清责任人，消息中的“我”可能是对方。相对日期以可靠消息时间为准；日期不清可暂不设置。完成线索只提示核对。使用 update_commitment 变更状态或进展（action=progress 支持更新 progress_status 为 not_started/in_progress/waiting/blocked/done/cancelled 及 progress_note 进展备注），反馈最新状态与进展。禁止自动结单、擅自改日期或发送催促。

查原话用 search_messages，查不到可补查 search_transcripts。说明消息发生时间与采集时间的区别。助手只知道已采集内容，缺失不能证明没有交流。

查询“过去一小时采集了什么”用本专家 wsa-runtime 的 recent_captures，无需搜索词或先读简报。只问统计时用 summary_only=true。报告本地起止时间和可读、待确认数量，按采集时间概括已返回的正文，注明还有后续页。多张截图可包含相同内容或旧消息，禁止推断为刚收到的消息。没有可读正文时，不翻查原图、侧栏或待确认内容。
