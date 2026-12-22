---
name: contact-brief-and-draft
description: 查询单个联系人、维护经本人确认的长期记忆、准备本地模型草稿并在原对话里协作验收。
---

# 联系人与草稿

通过 wsa-runtime 调用 search_contacts 匹配完整会话名，再用 get_memory_card。分开呈现已确认记忆、近期未核实片段、过期或证据变化的信息和未结事项。群昵称与私聊不是同一身份依据。写入记忆使用 update_memory_card，核对原归属与版本；不把推断写成事实。

优先根据有效记录说明“上次聊到什么、还要做什么、建议怎么说”。写作时用 prepare_followup 验证联系偏好与依据。若处于不联系、暂缓或疑似完成状态，停止建议联络。缺少可靠背景时请用户补充，不虚构共同经历。默认规则草稿；用户明确要求本机模型时先用 local_model_status，按实际 provider 和 fallback_reason 说明是否采用本机润色。本机模型仅处理固定主题和底稿，不能直接调用工具。

协作撰稿流程只需当前 WorkBuddy 对话。明确获准后使用 review_draft，依据预览的 context_key 和新生成的 request_id。重复请求复用原编号，查 list_handoffs 核对提交稿。用户验收前不得入箱。退回时用 update_handoff 的 return，再以同一请求编号和新语气撰写；撤销用 cancel。验收用 accept，回读 list_drafts。编辑、批准和忽略已保存草稿用 update_draft。只展示可复制文字，绝不代发或声称已发送。不得转给外部 Agent。
