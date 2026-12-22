# v2.0 本地关系协作接口

入口 `wsa.service.RelationshipService` 绑定一个资料库和一个宿主标识。简报、记忆、待办、消息查询、采集控制及跟进协作复用既有业务模块。界面展示、历史报表、截图预览及平台适配仍各自负责。MCP 工具沿用命名，OpenClaw 工具增加 `wsa_` 前缀。

| 操作 | 参数与结果 |
|---|---|
| local_model_status | provider 为 rules、ollama 或 apple。检查可用性，Apple 首次可能编译辅助程序 |
| prepare_followup | 必填 name，可选 provider 和 tone（concise、warm、formal）。返回依据类型、编号、context_key、底稿和待审草稿 |
| list_handoffs | 无参数。返回当前标识涉及的最近 100 项，未结束的任务排在前面，含处理记录 |
| update_handoff | 每次写入需用户确认、confirmed=true 及 confirmation_text="change relationship handoff" |

## 操作约束

| action | 发起方 | 需要的附加参数 | 结果 |
|---|---|---|---|
| create | 任务创建者 | name、assignee、request_id、预览时的 context_key | assigned |
| claim | 指定接收者 | job_id、revision | claimed |
| submit | 已认领者 | job_id、revision、draft | submitted |
| return | 任务创建者 | job_id、revision | assigned，清空旧稿 |
| accept | 任务创建者 | job_id、revision | accepted，写入一条 draft/manual 草稿 |
| cancel | 任务创建者 | job_id、revision | cancelled |

request_id 由发起方生成，使用 8 至 80 位字母、数字、短横线或下划线。重试同一次创建应复用该值。更新操作用上一请求返回的 revision；版本冲突先刷新。同一份依据只能有一个活动任务。撤销后再次发起需换新请求编号。证据、联系人关联或联系偏好变化会重新核对资格，失效后只可撤销。删除来源时依赖的队列记录和仍未批准的协作底稿随之清理。

## 运行边界

选择两个不同的本地客户端，给它们设置同一个 WSA_DB，分别指定 WSA_AGENT_ID。调用 `wsa relationship update_handoff --json -` 可以从标准输入读取 JSON，避免在进程列表中暴露草稿。接收端需要主动查询。程序不主动启动其他 Agent、不跨设备同步，也不将模型输出当作工具调用。队列按宿主标识筛选，能自行设置环境或直接访问文件的进程不受身份隔离。MCP 返回内容对调用宿主可见。

模型输入词表来自已核实资料的主题分类，未匹配时只使用通用措辞。客户端不能传入自定义 URL、密钥或任意提示词。本机模型只润色，不决定联系人归属、优先级、完成状态或发送行为。姓名、草稿与任务记录仍属私人资料，须保护本地数据库及备份。
