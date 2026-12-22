---
name: relationship-review
description: Review local relationship priorities, cooling contacts, commitments, and evidence-backed follow-up suggestions.
---

# 关系回顾与跟进

当用户询问“今天该联系谁”“哪些关系需要维护”“本周社交回顾”时使用。

1. 今日优先级优先读取 get_daily_brief（连接器 1.9 起）。工具不可用时读取关系看板或日报/周报；需要时再读取关系质量、下一步建议和反馈记录。
2. 只列出有明确依据的联系人，最多三位。优先考虑明确承诺、临近时间点、长期未联系和用户设定的目标。
3. 每位联系人按以下格式说明：
   - **为什么现在联系：** 关联的记录日期、承诺或间隔。
   - **可以聊什么：** 已出现过的具体话题或待办。
   - **建议怎么说：** 一段不超过三句的可编辑草稿。
4. 不把“关系质量分”当作人的价值排序；它只能作为资料完整度和行动风险的辅助信号。
5. 如需记录“已联系”“暂缓”或其他反馈，先展示拟写入内容并获得明确同意，再调用写工具。

## 承诺与待办（连接器 1.7 起）

先检查工具是否可用。用户要查询承诺时调用 `list_commitments`，优先报告进行中且已逾期的事项，区分 `me` 和 `other`，并提供截止日和采集编号。不得将候选、跟进建议或完成线索当成用户已确认的事实。未知发言人需要用户核实。

用户明确要求变更时，先核对目标事项、责任人、日期和当前版本。调用 `update_commitment` 时传 `task_id`、`revision`、`action`、`confirmed=true` 和 `confirmation_text="update local commitment"`。确认时指定 actor，延期时传 YYYY-MM-DD 格式的 due。动作可用 confirm、postpone、complete、ignore、reopen。版本冲突时重新查询，不能盲目重试或批量确认。禁止自动结单或发送消息。

## 简报反馈

`get_daily_brief` 不需要参数。保留建议排序、原始时间与证据编号，待核对的提问不代表欠回复。不要从已屏蔽或已暂缓的联系人中自行补足三人。用户明确指定建议和动作后才调用 `record_brief_feedback`，传入当前 key、action、confirmed=true 和 confirmation_text="record brief feedback"。tomorrow 与 week 暂缓本条建议；dismiss 仅忽略非待办线索；gentler 和 useful 调整草稿。核对完成线索时进入待办流程，不能推断已完成。
