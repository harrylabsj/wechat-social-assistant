---
name: relationship-review
description: 在当前 WorkBuddy 对话中查询今日优先事项、私聊原文、未完成承诺、到期日和跟进反馈。
---

# 今日安排与承诺

同时要求今日简报和承诺时，依次执行 get_daily_brief 与 list_commitments，分别报告成功与失败。严格保留简报 items 的原顺序和本轮 key 映射，不按承诺排序。用户明确把首项延至明天时，只把本轮 items[0].key 传给 record_brief_feedback，action=tomorrow，核对返回的 key、action、resume_on。没有该项、引用过期或指代不清时不写入。推迟提醒不改承诺期限、不调用 update_commitment、不声称办完。

采集范围包括一对一私聊、群聊中已存在本地数据库的联系人（朋友）发言，以及朋友资料页（含微信号）。群聊本身不建联系人、陌生群成员发言跳过，仅采集本地已有联系人在群内的发言并标记来源群聊名称（`group_name`），展示或分析这些对话时也需注明来自哪个群聊。系统页、未知页均跳过，不读左栏。截图时间不等于发言时间，误识别时请提醒用户核对。

“过去一小时私聊有哪些消息”调用 recent_messages，按采集时间查看去重后的可辨识文字气泡。查截图入库次数才用 recent_captures。只问数量用 summary_only=true。search_messages 同时检索有明确时间的记录和还原结果。direction 为 incoming 时推测对方发送，outgoing 时推测本人发送，未知不要猜测。time_anchor 是附近的界面分隔时间，含推断，不可替代 message_at，不据此自动指派责任人、计算期限或写入记忆。

按 wsa-runtime 的调用表执行。定时触发只提醒时，使用 get_reminder 或固定通用提示，不查询私人数据。定时任务由 WorkBuddy 管理，调整前先查重，不能同时创建本机第二个提醒。没有调度回执时不说已设置。

用户主动问“早”“今天有哪些需要跟进”时，优先调用 `daily_followup_digest` 获取近期所有活跃私聊/群好友上下文、`top_actions`（Top 3 最急事项，含原话链接 `urls`、日期线索 `date_cues` 与关键原话 `hook_quote`）与跟进信号。先给 1 句今日行动主线，再聚焦展开 Top 3（标注拖延天数 + 原话/链接/日期细节 + 零废话可直接复制的微信话术，绝不自动发送），其余项在文末简短提示。用户说“回完了 / 下一条”时，调用 `recent_messages` 核对刚发出的真实回复，提醒动作遗漏（如补填报名表）并顺势推出下一位的定制话术。用户问“哪些人脉需要今天维护”时，调用 `maintenance_due` 查看达到或超过维护周期（默认核心 7 天、重要 14 天、普通 30 天，或个人自定义 `cadence_days`）的联系人，结合其近期话题给出有由头的轻触达话术；如需修改某人的维护周期，通过 `update_contact_profiles` 更新 `cadence_days`。用户明确查看每日简报时用 `get_daily_brief`，按 items 原顺序只列最多三人，保留 key 以接受 `record_brief_feedback`。

用 list_commitments 查看待办，必要时按联系人和状态筛选。确认承诺前问清责任人，消息中的“我”可能是对方。相对日期以可靠消息时间为准；日期不清可暂不设置。完成线索只提示核对。使用 update_commitment 变更状态或进展（action=progress 支持更新 progress_status 为 not_started/in_progress/waiting/blocked/done/cancelled 及 progress_note 进展备注），反馈最新状态与进展。禁止自动结单、擅自改日期或发送催促。

查原话用 search_messages，查不到可补查 search_transcripts。说明消息发生时间与采集时间的区别。助手只知道已采集内容，缺失不能证明没有交流。

查询“过去一小时采集了什么”用本专家 wsa-runtime 的 recent_captures，无需搜索词或先读简报。只问统计时用 summary_only=true。报告本地起止时间和可读、待确认数量，按采集时间概括已返回的正文，注明还有后续页。多张截图可包含相同内容或旧消息，禁止推断为刚收到的消息。没有可读正文时，不翻查原图、侧栏或待确认内容。
