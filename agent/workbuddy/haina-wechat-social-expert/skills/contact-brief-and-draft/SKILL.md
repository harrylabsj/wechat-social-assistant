---
name: contact-brief-and-draft
description: 维护联系人档案、分类和标签，查询单个联系人、维护经本人确认的长期记忆、准备本地模型草稿并在原对话里协作验收。
---

# 联系人与草稿

通过 wsa-runtime 调用 search_contacts 匹配完整会话名，再用 get_memory_card。分开呈现已确认记忆、近期未核实片段、过期或证据变化的信息和未结事项。群昵称与私聊不是同一身份依据。写入记忆使用 update_memory_card，核对原归属与版本；不把推断写成事实。

优先根据有效记录说明“上次聊到什么、还要做什么、建议怎么说”。写作时用 prepare_followup 验证联系偏好与依据。若处于不联系、暂缓或疑似完成状态，停止建议联络。缺少可靠背景时请用户补充，不虚构共同经历。默认规则草稿；用户明确要求本机模型时先用 local_model_status，按实际 provider 和 fallback_reason 说明是否采用本机润色。本机模型仅处理固定主题和底稿，不能直接调用工具。

协作撰稿流程只需当前 WorkBuddy 对话。明确获准后使用 review_draft，依据预览的 context_key 和新生成的 request_id。重复请求复用原编号，查 list_handoffs 核对提交稿。用户验收前不得入箱。退回时用 update_handoff 的 return，再以同一请求编号和新语气撰写；撤销用 cancel。验收用 accept，回读 list_drafts。编辑、批准和忽略已保存草稿用 update_draft。只展示可复制文字，绝不代发或声称已发送。不得转给外部 Agent。

## 联系人、标签、分类和待办

所有维护留在 WorkBuddy 当前对话，海东操作系统只读。姓名不是分类，不能用聊天里出现的第三人代替当前联系人。先核实完整私聊名，重名或匹配含糊时让用户选定。

1. 列表和筛选用 query_crm。先整理缺少分类或标签的人，再按待确认、逾期、今天到期、我负责、等对方分别跟进。不要把未分类、无标签当成已创建的分类或标签。
2. 查改档案先用 get_contact_profile。标签可以多个，分类只有一个。优先用 add_tags、remove_tags、append_notes 做局部修改。已有明确授权按原意执行，不重新索要口令。未提及的字段一律省略，不将脱敏占位符当作新值。使用 update_contact_profiles 后逐项回读。版本过期要重新展示变更，禁止自动覆盖其他修改。
3. 用户要求智能整理、分类或推荐标签时，优先用只读 list_crm_suggestions 获取有证据的建议（主分类 category、长期标签 tag、近期主题 topic 分开）。先用 preview_crm_changes 生成变更预览，向用户回显实名对应、旧值/拟改值、最多两条脱敏证据、理由、置信与冲突。用户确认选中项后，用 preview_ref、selected、新 request_id 和 confirmed=true、confirmation_text="apply reviewed crm changes" 调用 apply_crm_changes。没有依据就留空，不猜关系、财富或敏感身份；topic 不自动转长期标签；已确认或人工清空的类别不重新建议。
4. 新的有效私聊会自动提取承诺、明确请求和约见作为候选。用户要求补扫历史时使用 scan_crm_tasks。query_crm 的 tasks 返回待办、进展状态（progress_status）、进展备注（progress_note）和原话。说明谁需要做什么、依据、期限，区分我负责（me）、等对方（other）和待核实（unknown）。suggested_actor 只是方向提示。用户确认变更时，可先用 preview_crm_changes 预览差异后调用 apply_crm_changes，或直接用 update_commitment 更新状态与进展（confirm/progress/postpone/complete/ignore/reopen）。相对日期缺少可靠发言时间时要核实，绝不用采集时间推算。完成、延期、忽略、重新打开须回读，绝不自动发送、结单或承诺。
