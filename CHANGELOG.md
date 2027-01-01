# Changelog

All notable changes to WeChat Social Assistant are documented here.

## v3.20.3 - WorkBuddy 人脉工作台与待办

- 大通讯录分段加载，读取失败可重试。联系人详情支持返回列表，内嵌面板可确认隐藏联系人。
- 朋友资料卡可记录共同群名，修正昵称角标误读。根据后续网址核对交付，减少群公告、他人请求和重复截图产生的待办。

## v3.20.2 - WorkBuddy 资料不足时的查询与核实

- 将真实查询和建库引导分开。资料库不可用时逐项说明缺口，先整理本次提供的真实材料，不用演示内容替代实际结果。
- 找人支持意向待确认，分开呈现候选线索、明确需求和可核实的建档统计。

## v3.20.1 - 内嵌工作台头像修复

- 修复联系人列表和详情页无法显示资料卡头像的问题。仅按需读取当前可见联系人的照片，隐藏联系人后不再提供头像。

## v3.20.0 - WorkBuddy 内嵌人脉工作台

- 在对话中打开工作台，直接搜索、筛选、查阅资料和刷新，内嵌模式无需启动本机网页服务。
- 数据按需读取，修改仍由用户在对话中确认。保留原本机网页作为兼容入口。

## v3.19.4 - WorkBuddy 社交人脉助手

- 改进私聊与群聊判断，减少普通短句和业务清单被误判为群成员昵称的情况。
- 放大复核短回复和时间，过滤图片缩略图中的零散文字。滚动查看时结合气泡位置、字形和相邻消息减少重复记录。

## v3.19.3 - 微信聊天识别与群聊去重

- 支持圆角输入框，复核低置信度短回复和居中时间，减少漏字及时间误读。
- 过滤聊天截图和小程序卡片中的密集文字，避免将图片内容当作对话。
- 分离群名与置顶公告，减少调整窗口大小或滚动后重复记录同一条群消息。

## v3.19.2 - 微信窗口识别与裁剪保护

- 按实际分栏和输入框位置裁剪，支持窄侧栏、宽侧栏、三栏窗口和独立聊天窗口。无法确认聊天区时跳过，避免把完整截图当成聊天区保存。
- 按右侧聊天区判断气泡方向与时间位置。保留 3.19.1 的首次使用引导、采集授权和首条记录核验。

## v3.19.0 - 智能人脉检索

- 支持按行业、地区、标签、近况、试用反馈和关系变化组合找人，区分本人自述、私聊提及和仅资料卡。大库先检索索引，再读取候选会话。

## v3.18.0 - 商业关系推进

- 在人脉洞察中按联系人与产品查看合作进展和原话。经营分析增加按人去重的试用转化，不将试用意愿或私聊线索计入已成交。

## v3.17.0 - 主动式私人秘书

- 增加晨报、优先原因、当日会面提醒和单独的等待清单，沿用 WorkBuddy 提醒与反馈设置，不自动外发消息。

## v3.16.0 - 可追溯人脉画像

- 默认模型按最新任务证据更新画像和建议，关联进展可定位原话。保留历史版本，证据变化时撤下过时进展。

## v3.15.0 - 多轮承诺管理

- 区分已回应、愿意试用与实际反馈。WorkBuddy 可复核脱敏对话并选择有原话支持的进展，保留人工决定。

## v3.14.1 - 时间线补漏

- 利用发送列和时间分隔标记找回缺少完整气泡的回复，支持礼拜日期标记，更新历史帧索引。

## v3.14.0 - 增量 AI 人脉画像

- 新建档、资料变化、重要变化、累计五条有效私聊或凌晨补齐时进入更新计划，支持指定联系人重算。旧画像不再按日期过期。
- WorkBuddy 默认模型根据上次结果、当前证据摘要与新增脱敏片段生成。保存时验证版本并记录历史，工作台只读展示四个固定栏目。
- 合并资料卡与联系人档案的展示，保留手动填写和清空的字段，改进资料页、约定和时间线识别。

## v3.13.0 - WorkBuddy 分析复用

- 按联系人及证据快照保存授权生成的画像和建议，证据变化或满 30 天后需重新分析。按联系人复用商机计算。
- 已授权的 WorkBuddy 定时任务可检查完整日、周、月报告，跳过无数据和未变化的报告。统计已保存结果数及业务字符量，不推算模型账单。

## v3.12.0 - 增量采集与检索

- 保留原图策略，重复画面可跳过 OCR。macOS 完整窗口留图模式在标题校验和重合行验证通过后，可只重读右侧聊天变化区域。
- 增量保存可复算的气泡索引，按受影响会话更新搜索词。时间线支持 30 条分页和原话定位。

## v3.11.0 - 工作台响应优化

- 复用只读快照，数据库变更后失效。首页移除头像数据，按需读取，复用联系人详情与分析结果。

## v3.10.0 - 联系人详情与谈话时间线

- 通讯录统一先展示朋友资料卡，再显示随谈话更新的人脉洞察、待办与谈话时间线。缺少的信息自动隐藏。
- 时间线合并展示消息总数和私聊来信数，保留时间依据和原话定位。
- 对可识别的大众点评店铺分享卡只展示店名，保留分店名称和前后对话。

## v3.9.0 - 经营分析

- 新增最近六期的同期趋势、互动升温与降温、恢复互动及证据查询。可切换包含估算与仅确认日期。
- 按首次记录期统计商机阶段和成交比例，分离弱线索，历史报表只采用截止日之前的阶段记录。
- WorkBuddy 默认模型根据匿名统计生成经营报告，通过 save_business_report 校验统计快照后保存。工作台只展示与当前周期、截至日、统计口径和数据一致的报告，不调用模型。

## v3.8.0 - 商业机会与人脉洞察

- 商机按朋友聚合，可按到期、推进中、待复核和已结束筛选。弱线索独立收起，跟进草稿绑定具体需求证据。
- 支持“我需要”“我能提供”和朋友间撮合。区分能力、需求与话题，分别生成匿名征询草稿，不自动联系。新增基于已确认档案的人脉分布。

## v3.7.0 - 今日行动

- 优先展示履约核实、到期待办和待回复事项。同一人只列一次，每页最多五人，按行动类型筛选，支持定位原话和生成当前行动草稿。
- 刷新后重新核对行动与来源，暂停联系或依据过期时不生成草稿。

## v3.6.0 - 精简工作台

- 导航随有效内容显示。空白详情收起，缩减窄屏布局与重复提示，保留原有通讯录、经营分析与只读边界。

## v3.5.0 - 动态人脉画像与精简工作台

- 从有效私聊分别提取本人能力、需求、关注和关系线索，保留证据与档案变化。资料有冲突时暂停画像，话题线索不进入供需撮合。
- 按联系人聚合机会和画像，移动资料核对与草稿入口，隐藏无内容的分组、指标和空白模块。

## v3.4.0 - 联系人身份统一与同名消歧

- 支持按微信号、昵称、备注及同一账号的历史变更发现待核对身份。多人冲突单独列出，隐藏联系人不参与候选。
- WorkBuddy 通过一次性预览确认合并、撤销、独立资料卡绑定与解绑。关联操作保留原始聊天和档案。
- 群聊遇到同名或账号归属不唯一时跳过，后台自动采集的独立资料卡不凭昵称建立群聊归属。

## v3.3.2 - 群聊图片文字误识别修复

- 群聊正文独立检查置信度、字号、字符密度和图片标记，避免将图片小字当成好友发言。
- 增加群聊证据复核与可撤销的单条排除。保留原始采集，工作台、搜索和待办使用同一可见范围。

## v3.3.1 - 独立日期核验

- 新增按来源分层的盲核队列。核验时冻结预测和算法版本，支持预览、确认、批次撤销和误差复查，核验不会改写联系人时间线。
- 按采集时区判断人工提供的本地日期和时间。修复跨年闰日识别，支持带星期的独立日期分隔线。

## v3.3.0 - 本机版

- 修复跨帧漏读后的消息重放、长气泡的软折行重叠及同屏群聊重复短回复误删。采集状态增加队列跳过和连续空读告警。
- 收紧已知群成员标签识别。群聊与私聊统计保持分离。

## v3.2.1 - 历史时间补全与核验

- 基于原始证据只读重算历史日期，展示范围和不确定原因。支持分层抽样、预览更正、按批次撤销和核验一致率。
- 日期上限不计入覆盖率，人工更正优先于推算，未提供人工对照时不报告准确率。

## v3.2.0 - 发言时间识别

- 支持独立相对日期、跨帧证据匹配、同屏历史与末段时分分离、连续画面新增消息的首次出现区间。
- macOS 在许可的聊天正文范围内放大中心区域复核日期，适配深浅背景，保留气泡中的时间回复。

## v3.1.2 - 本机版

- 保护共享截图目录、备份和手工笔记，导出默认脱敏，明确清理范围。
- 群聊归属与资料页自动关联需要更强证据，保留气泡中的日期、时间回复和既有互动时间。
- 修复采集队列、数据导入、草稿清理和 MCP 异常处理，减少重复读取与写锁竞争。

## v3.1.1 - 本机版

- 实时采集可用截图时间戳补充小时级估算，时分标记优先，保留原始发言、分段及采集时间。混合历史画面和跨日冲突不强行定日。
- 来信时间、搜索、历史月度分析、维护与质量看板展示来源，估算不计入确切活跃或承诺截止日。

## v3.1.0 - 本机版

- 存量建档按完整可见私聊整理职业信息、互动日期、分类标签和话题。会话名和资料卡中的机构、职务仅作线索。独立卡片分开展示，明确身份冲突时不自动关联。
- 相邻采集窗口的同向消息对重合时可提示估算日期。保留原始消息、手工清空记录及时间精度，拒绝同批次冲突变更。
- 新增建档工作台、逐人依据与匿名汇总。包含本地 V3.0.0 验收期间的商机、草稿及待办统计修复。

## v3.0.0 - 本地开发版

以下里程碑合并交付，未单独发布。

- 2.6.1 分段标记、邻近消息时间窗口、结构化历史记录导入及日期覆盖统计。
- 2.6.2 数据质量视图、批量更正、按证据排除重复及整批撤销。
- 2.7.0 机会识别、意向依据、阶段和下次推进计划。
- 2.8.0 资源检索、需求与供给双向匹配。
- 2.9.0 关系图谱、共同公司与群聊、路径和连接人数。
- 2.10.0 按本地日、周、月复盘，分开发言和采集口径。
- 2.11.0 本人习惯、关系及反馈驱动的沟通草稿。
- 3.0.0 今日秘书汇总待办核对、机会、维护和介绍建议，工作台仍只读。

## v2.6.0 - 本机版

- 新增维护视图，结合联系人优先级、维护周期与有效互动日间隔预警。晨报分别提供问候建议与日期核实提示，不自动发送。
- 支持按人反馈、暂缓、日期补录和撤销，保留用户自定义周期。履约待核实、疑似重复身份及时间不明时不自动拟稿。
- 利用现有消息索引记录时间依据，区分发言时间、仅日期、分段标记估算及采集日。可按联系人、月份、收发方向查询，支持私聊单条时间确认。

## v2.5.0 - 本机版

- 分开识别双方承诺、请求、约定和群聊线索。支持多句多事项、月底日期和责任人核对。
- 待办详情展示后续完成、改期、取消、进展、受阻和未解决线索，提供原话定位。晨报与画像优先提示核实。
- 线索预览绑定任务版本及后续证据。正式变更须明确确认，支持状态历史及重新打开。沿用现有 schema。

## v2.4.0 - 本机版

- 联系人详情按私聊证据实时重算需求、阶段、近期主题与下一步，工作台可定位原话。WorkBuddy 对话综合证据给出画像，支持可选 Apple 或 Ollama 本地证据筛选，失败时标明规则回退。
- 采集诊断区分私聊、群聊、资料卡和未恢复异常。截图保存不再计作 OCR 已恢复。

## v2.3.0 - 随 v2.4.0 交付

- 基于对方私聊自述与资料卡生成公司、职务、行业、地区候选，展示变化和证据。待核对列表提供昵称、备注及同微信号线索，合并仍需确认。
- 复用签名预览、版本检查、审计和撤销。人工清空后不重新推荐，不改动数据库结构。

## v2.2.10 - 本机版

- 私聊与各群聊分别去重，消息和群聊来源在同一事务写入。跳过冲突昵称和隐藏资料卡别名。
- 群聊好友发言和朋友资料页采集使用两个独立开关，默认均开启，保留已有的显式关闭设置。资料页自动识别仅新增或补空，状态显示识别统计。
- WorkBuddy 导入资料卡须传同一会话预览返回的 preview_ref，编辑须传 expected_updated_at。
- 晨报只使用私聊证据，区分咨询、本人承诺及等待回复。优先列出即将截止的已确认任务，并返回评分依据。

可用 `python3 tools/check_group_sources.py /path/to/social.db` 只读检查历史来源冲突。仅返回可疑记录编号和原因，无法恢复已被覆盖的群名。

## v2.2.9 - 2026-12-25

- 新增群聊中本地已知好友的发言采集：只采集本地已存在的联系人，跳过未知群成员与已隐藏联系人，记录来源群聊 `group_name`；新增 `capture_group_friends` 开关（默认开启，可关闭）。
- 新增朋友资料页自动识别与 `wechat_id` 存储：支持微信号/手机号提取，并同步到 `people.wechat_id` 与朋友资料卡。
- 修复 OCR 与时间线：同步 macOS/Windows 输入框分隔线检测，修复宽气泡折行与彩色表情遮罩识别，并收紧表情边缘漂移去重的语义保护。
- 修复群聊发言人分段与去重、群聊待办来源标记、`hot_unfulfilled` 承诺召回及代码审查发现的其他问题。

## v2.2.8 - 2026-12-25

- 补齐 Windows 前台微信窗口采集全链路，与 macOS 能力对齐：
  - 新增 `wsa/windows_capture.py`（零第三方依赖），通过 Win32 API 实现锁屏检测、前台微信进程识别（兼容 `WeChat.exe` 与 `Weixin.exe`）、可见窗口句柄校验、`PrintWindow`/`BitBlt` 定向窗口截图、纯 Python PNG 编解码/裁剪、像素级左右分栏检测，以及与 macOS `direct_ocr` 对齐的私聊标题多通道校验与群聊过滤（复用系统内置 `Windows.Media.Ocr`）。
  - 打通 Windows 后台采集服务（`watch_start`/`watch_stop`/`watch_status`/`retention_preview`）、`msvcrt` 进程锁与当前用户注册表登录自启（`HKCU\...\Run`）。
- 恢复专家中文简介为原线上版本并拓展人脉管理说明；将「专家帮你做」三个快捷场景更新为「打开人脉工作台」「今天有哪些需要跟进」「哪些人脉需要今天维护」。
- 新增深度跟进分析引擎 `daily_followup_digest` 与基于邓巴圈层+关系衰减模型的人脉定期维护引擎 `maintenance_due`（支持按联系人自定义 `cadence_days` 维护周期，如 3/7/14/30/60 天或 0 免维护）。
- 修复 OCR 与时间线体验：自动检测微信输入框顶部横线彻底隔离未发送草稿；还原宽气泡自动折行避免词中硬回车；新增离线微信彩色表情识别模块（`wsa/emoji_vision.py`），精准识别并保存 `👍`/`🙏`/`😊` 等常用表情（未收录彩色表情输出 `[表情]`），消除表情误识乱码；后台自动采集支持自动识别并幂等导入微信通讯录「朋友资料」页（含自动提取 11 位手机号）。

## v2.2.7 - 2026-12-25

- 适配 WorkBuddy 开放平台审核规范，版本号递增至 2.2.7，服务类目调整为「工具 > 办公」，移除自然语言鉴权引导文案并重新提审。

## v2.2.6 - 2026-12-24

- 修复群聊标题人数括号被 OCR 漏识时误作私聊入库的缺陷：在 `direct_ocr` 与 `recognize_crop` 中新增正文群聊特征二次拦截（检测非邮箱的群聊 `@` 提及与左侧多群成员昵称行），命中时按群聊跳过。
- 新增 WorkBuddy 会话内联系人合并与取消合并能力（`link_contacts`、`list_contact_links`），可将繁简体/别称变体建立可撤销关联，保留全部原始采集记录。
- 后台服务与 WorkBuddy 社交人脉助手统一升至 2.2.6，继续使用 schema 9。

## v2.2.5 - 2026-12-24

- 新增 WorkBuddy 会话内删除（隐藏）联系人与恢复显示能力（`set_contact_visibility`、`list_hidden_contacts`）：后台在 `contact_enrichments` 中标注为不显示并记录审计事件，保留底层聊天原文与截图；隐藏后该联系人及其待办自动从人脉工作台、列表筛选、检索与每日简报中移除，可随时恢复。
- 增强 WorkBuddy 会话内待办进展状态更新能力：新增 `progress` 操作与 `progress_status`（`not_started`、`in_progress`、`waiting`、`blocked`、`done`、`cancelled`）、`progress_note`（进展备注，写入增量表 `commitment_progress`，保持 schema 9）；修复 `preview_crm_changes` / `apply_crm_changes` 中 `action=update` 的键错误；只读工作台待办卡片同步展示进展标签与备注。
- 后台服务与 WorkBuddy 社交人脉助手统一升至 2.2.5，继续使用 schema 9。

## v2.2.4 - 2026-12-24

- 修复微信在前台但无可见窗口（关闭或最小化主窗口）以及采集中途窗口切换被误报为 `CaptureError` 的问题：改为记录 `no_visible_window` / `window_switched` 正常跳过，无可见窗口时暂停截图并在窗口恢复后自动继续。
- 细化采集异常分类（`NoVisibleWindowError`、`WindowSwitchedError`、`ScreenPermissionError`），将正常跳过与真实采集/权限/OCR 异常分开统计。
- 在服务状态与日志中记录真实异常的失败阶段（`last_error_stage`）、脱敏原因（`last_error_reason`）、发生时间（`last_error_at`）、连续异常次数（`consecutive_errors`）、退避截止时间（`backoff_until`）与恢复时间（`recovered_at`）。
- 连续真实异常启用指数退避重试（上限 300 秒），并在恢复或配置变更后自动重置。
- 后台服务与 WorkBuddy 社交人脉助手统一升至 2.2.4，继续使用 schema 9。

## v2.2.2 - 2026-12-24

- 优化长时间静止窗口、短暂漏识别和滚动时的消息去重，保留同屏的多次真实发言。
- 仅在确认合并的联系人之间复用相邻画面，保留原采集来源和撤销关联能力。
- 后台服务与 WorkBuddy 社交人脉助手统一为 2.2.2，继续使用 schema 9。

## v2.2.1 - 2026-12-23

- 修复相邻截图增量去重、短气泡漏识别和待办证据关联。对同文新发言、金额变化及否定词变化保留独立记录。
- 新采集保存气泡布局及字形摘要，升级时从仍可用的本库截图回填。原图过期后沿用布局。没有原图的旧记录保留原始 OCR。
- WorkBuddy 社交人脉助手与后台统一为 2.2.1，沿用 schema 9 并增加布局辅助表。

## v2.2.0 - 未发布（待验收）

- 首轮独立验收返工修复（待复验）：
  - 统一规范事件与证据 ID 源（`conversation_events` 供目录与 `scan` 索引共用），`primary_message` 100% 指向时间线内 `evidence_id`，候选执行人绑定气泡方向而非整句代词启发式；相邻帧同文候选合并来源并保留正式状态，候选包含关系重复合并。
  - 布局/气泡层识别真实 OCR 语音时长与“转文字”按钮、文件卡（文件名/角标/大小/微信电脑版）与截图小行高/符号图片块，媒体不参与文字合并、摘要、任务或标签提取。
  - 改期信号不再新建候选任务；后续改期提示校验事项内容重合或紧邻纯时间变更，过滤“我团队开发了”等完成体陈述、营销拉票与泛邀请；补充口语评审委托、非委托问句反例与“楼下见/约见”及历史锚点复核标记。
  - 会话隔离改用宿主注入的 `WORKBUDDY_CONVERSATION_ID` 推导会话范围，无宿主会话上下文时采用每进程随机范围（禁止跨进程沿用预览/回执）。默认 `init_db()` 和旧库首次写入拒绝隐式迁移 8→9，必须显式 `upgrade=True` 或 `upgrade-copy`；`schema_version()` 改为只读查询。
  - 本地模型结构化适配器正式接入 `scan_crm_tasks` 任务提取与 `list_crm_suggestions`/档案建议业务路径（默认 rules 关闭，显式开启 ollama 时调用，伪证据/跨人证据拒绝并返回 `MODEL_FALLBACK` 规则降级）；专家 README 版本同步 2.2.0。

- 版本与迁移：服务与内置运行时升至 `2.2.0`，专家 `haina-wechat-social-expert` 版本 `2.2.0`；SQLite schema 升至 `9`，仅通过 WSA 显式迁移新增 `crm22_*` 增量表（消息元数据、来源映射、建议与证据、待办扩展元数据、幂等回执），只读目录与工作台绝不建表。通过 `capabilities` 能力标识区分新旧能力，旧 schema 8 库保留只读兼容。
- 消息结构化（P0）：统一 `structuring.py` 分离文字、语音、图片、文件、贴图、引用与系统提示；媒体只展示占位与可靠元数据、不参与任务或标签提取；引用只对新回复提取。目录摘要与时间线使用同一过滤流；区分分段标记 `anchor_raw`/`time_anchor`、时间质量与 `message_at`（仅见时分或回看历史时不推断当天日期）；目录统计增加已确认活跃与互动时间未知人数。采集循环记录后台/锁屏等跳过原因计数。
- 智能待办（P0）：`task_extract.py` 支持句中逗号委托、问句委托、单方承诺、条件句提示、双方约见（`joint` 与执行人 `followup_actor` 分离）与过期历史约见核对（`historical_review`）；`query_crm` tasks 支持 `assignee` 与 `joint` 交叉筛选；后续完成/改期只给 `lifecycle_hint`，不自动改状态；源删除/改判群聊后目录、任务、建议、简报与索引同步失效。
- 档案与长期记忆（P1）：`profile_advisor.py` 支持 8 类主分类建议与自定义/未分类显示、长期标签与近期主题（`topic`）分离；已确认值与人工清空优先、同证据拒绝持久抑制、同名/多来源归属冲突提示并拒绝盲写。新增 `local_extract.py` 本地结构化模型适配器（默认 rules 离线运行；本机 ollama 白名单枚举与证据 ID 校验，超时/离线/错 JSON/注入/跨人证据/URL 参数均拒绝并降级 `MODEL_FALLBACK`）。
- 对话预览确认闭环：新增 `list_crm_suggestions`、`preview_crm_changes`、`apply_crm_changes`。预览使用 HMAC 签名短期令牌（10 分钟、绑定受信会话 scope、不写用户库）；应用前整批预检版本与可见性，任一冲突整批回滚，`crm22_receipts` 保证跨进程 `request_id` 幂等。撤销通过预览生成逆变更并追加事件，不删除历史、不覆盖后续无关修改。
- 两个只读工作台：专家 `/contacts` 窄屏列表/详情切换、四维统计、七类待办分组与交叉筛选、待办证据定位、返回保留筛选/滚动/焦点、六类异常区分提示；海东 `/api/contacts` HTTP 列表裁剪批量时间线与待办原文（详情按人取证），宽屏四维与待办分组升级，保持仅 GET 与非 GET 405，并透传能力标识做旧版降级。
- 已知边界：真实盲测（30 人/50 事项/200 气泡）与真实前台权限/锁屏/审核环境 UI 实测需另行授权执行，不在离线合成测试结论内。

## 2.1.4 - Unreleased

- Manage contact fields and batch tag/category changes in WorkBuddy with revision checks and per-field history.
- Suggest topics from direct conversations and review extracted promises, requests and appointments before assigning tasks.
- Publish read-only contact, tag, category and task views with per-message speaker labels.

## 2.1.3 - Unreleased

- Detect the divider and chat header boundary from pixels before OCR. Read only the right pane, requiring consistent title evidence and rejecting group counts.
- Suppress repeated private text from unchanged or partially hidden conversation views, while preserving scheduled screenshots.

## 2.1.2 - Unreleased

- Add opt-in timed foreground WeChat window archiving before OCR. Store every authorized sample including identical views.
- Keep archive receipts independent of successful text ingestion. Only private chat text passes to the relationship database.
- Report saved frames and OCR backlog separately. Use one ordered worker for recognition, independent of sampling.

## 2.1.1 - Unreleased

- Cross-check multiple header regions and reject group counts before recognizing private chat text.
- Retry ambiguous frames at the configured interval and expose a timestamped, content-free filter reason.

## 2.1.0 - Unreleased

- Gate foreground OCR on a private chat header. Exclude group counts, ambiguous windows and system pages.
- Reconstruct direct chat bubbles with inferred directions and separate time anchors. Suppress matched scrolling overlaps without rewriting original records.
- Add WorkBuddy recent_messages and restrict its local relationship queries to eligible direct evidence.

## 2.0.0 - Unreleased

- Keep user decisions in the WorkBuddy conversation. Add scoped search, draft review, a local writer role and content-free reminder responses. Background capture is status-only by default.

- Share core relationship operations across CLI, HTTP, MCP and WorkBuddy.
- Add optional local drafting via Ollama and Apple Foundation Models, with fixed-template inputs and a rule fallback.
- Add a local agent queue, revision checks, atomic draft acceptance, contact evidence checks and audit history.
- Add a collaboration screen and adapters for WorkBuddy, OpenClaw and Hermes. No automatic outbound messages.

## 1.9.0 - Unreleased

- Exclude third-party reply reports and resolved questions. Show a quiet ready dot when a scheduled brief has no recommendations.

- Add a local daily brief for up to three distinct contacts with confirmed commitments, recent reply checks and valid next-contact memories.
- Add count-only macOS menu reminders, configurable timing and a local dashboard opened on demand.
- Add evidence-scoped deferral, dismissal and draft tone feedback in the dashboard, CLI, MCP and WorkBuddy runner. Never send messages or close tasks automatically.

## 1.8.0 - Unreleased

- Add contact memory cards in the relationship panel, CLI and MCP. Keep explicit facts, unverified excerpts, open commitments and expired entries separate.
- Add a seven-day screenshot-only retention setting for new managed images. Both watch loops check the daily schedule. Keep text, tasks and memory, and skip unverified or shared files.
- Support isolated upgrades from schema 5, 6 and 7. A copy cannot claim the original screenshot receipts.

## 1.7.1 - Unreleased

- Require a nearby first-person action, exclude descriptions and nominal phrases, and recognize short promises after conversational openers.
- Deduplicate repeated clauses within a single observation block. Preserve independent messages, manual review and unknown assignees.

## 1.7.0 - Unreleased

- Add evidence-backed commitment candidates, responsibility review, editable due dates and manual completion hints.
- Support confirmation, postponement, completion, dismissal and renewed review in Web, CLI and MCP with revision checks.
- Count only confirmed open tasks in the relationship dashboard. Clean up task history with the last source.
- Build schema 7 on a separate copy of a schema 5 or 6 database.

## 1.6.0 - Unreleased

- Store timestamped messages separately from raw evidence with source, speaker, review state and current conversation ownership.
- Add incremental SQLite search, optional FTS5 trigram acceleration, and literal substring fallback for short queries.
- Add message-time sorting, the read-only messages CLI, the search_messages MCP tool and an isolated upgrade-copy path for schema 5.
- Keep historical imports out of current follow-up scoring. Use explicit message time for derived event candidates.

## 1.5.3 - Unreleased

- Add an opt-in macOS login agent, single watcher per database and a menu bar control.
- Add six database-bound MCP controls and a local WorkBuddy skill for background capture, scheduled hours, timed pause and statistics.
- Keep only OCR text by default for managed capture, skip identical frames and recheck window and pause state before saving.

## 1.5.2 - Unreleased

- Use message and interaction times for follow-up signals and feedback while retaining capture times for evidence lookup.
- Recalculate both contacts’ interaction times on reassignment, preserving passive captures and independent sources.
- Preserve Accessibility roles when reconstructing windows so input controls stay out of transcripts and filtered exports.
- Honor empty reviewed transcripts and retain timestamped history messages through OCR review, including corrections and rejections.
- Abort paginated dashboard exports when a selected library changes.

## 1.5.1 - 2026-09-24

Release-line reconciliation: the v1.4.5 security and data-safety tree is
published to PyPI as 1.5.1 (PyPI 1.5.0 was an intermediate build published
from an uncommitted working tree on 2026-09-14; its changes are superseded
by the v1.4.5 line, and PyPI releases are immutable so a new version number
is required). No functional change versus v1.4.5.

## 1.4.5 - 2026-09-20

Security and data-safety release. Upgrade is strongly recommended.

### Fixed — dashboard rendering

- Renaming the HTML escaper to `text()` collided with render-local `const
  text` elements in the timeline and draft list: with at least one outreach
  draft, every dashboard poll threw `TypeError` and stopped rendering. The
  shadowed elements are renamed and a static test keeps the helper unique.
- The dashboard now sends `X-Frame-Options: DENY` and
  `Content-Security-Policy: frame-ancestors 'none'` — the CSRF token lives in
  the page itself, so a framing defense is required against clickjacking.
- Concurrent dashboard saves of the same contact no longer overwrite each
  other: the field merge runs inside one `BEGIN IMMEDIATE` transaction.

### Fixed — permission safety

- `backup --out`, `export-data --out` and encrypted backups no longer chmod
  user-chosen directories to `0700` (`wsa export-data --out /tmp/a.json`
  previously turned `/tmp` owner-only). Only directories WSA itself owns are
  tightened; a user's output file is secured directly.
- Exports and encrypted backups write through an owner-only temporary file,
  so an interrupted run can no longer leave a group/world-readable file, and
  screenshots are created `0600` like every other data file.

### Fixed — data safety

- `owned_capture_images` compares references as resolved paths (the same file
  written as `~/...` and as an absolute path counts as one file), chunks the
  id list past SQLite's host-parameter limit, and the v1 migration marks
  pre-migration screenshots as WSA-managed so retention can retire them.
- New `wsa captures-dir --purge-orphans [--yes]` retires screenshots no
  capture row references anymore (crash-window leftovers). Reset still never
  touches them; this is the explicit, separately confirmed way.

### Fixed — reliability

- Every `ocr.py` helper process (`screencapture`, Vision OCR, frontmost,
  `sips`, `osascript`) now runs with a hard timeout; a hung helper ends the
  capture cycle instead of stalling the watch loop forever.
- Swift helpers compile to a temporary file and rename into place, so a
  killed or concurrent build can never leave a half-written binary that the
  mtime check would trust.
- The watch failure branches log defensively: a full disk or closed stderr
  can no longer defeat the catch-all and kill the watcher.
- `import-image` failure branches exit `2` instead of `0`, so scripts can
  detect a failed import.

### Fixed — MCP

- A JSON-RPC line that is valid JSON but not an object gets a protocol error
  response instead of ending the server (hosts previously saw only EOF).
- Expected capture failures are reported as tool errors (`isError: true`)
  instead of misleading `Invalid params` / `Internal error` codes.
- `wsa-mcp --db` pins the database process-wide, `WSA_MCP_ENFORCE_PATHS`
  cannot be silently downgraded by an inherited `0`, `get_status` resolves
  `captures_dir` under the media policy, and `list_outreach_drafts` clamps
  its default limit the same way as explicit ones.

### Fixed — parsing and pipelines

- An unparseable email `Date` header no longer stores its raw string (which
  crashed the whole suggestion pipeline and skewed string-ordered "latest
  interaction" comparisons); the person simply yields no suggestion.
- ICS timestamps ending in `Z` keep their UTC offset instead of `rstrip`
  silently dropping it; vCard names encoded as QUOTED-PRINTABLE (`=E5=...`)
  are decoded instead of imported as mojibake contacts.
- Unmatched archive files still land in `relationship_sources` under their
  topic bucket, but the bucket's people row never gains a
  `last_interaction_at`, so bucket labels stop appearing as contacts with
  drafts in suggestions and profiles.
- Sent and dismissed outreach drafts are terminal: they cannot be
  re-approved, edited, re-sent or dismissed again.
- One person who is both a direct contact and a group speaker yields one
  suggestion (higher score wins) instead of two.
- Short conversational replies (「好的」「收到」 and particle-suffixed lines)
  no longer become "name hints" — and are no longer deleted from profiles as
  duplicates of one.
- Obsidian imports skip unreadable notes instead of aborting, and skip
  same-name duplicates instead of silently overwriting the first note's
  fields.
- `WSA_CAPTURES_DIR` relative paths anchor at the database directory, so
  watch and purge started from different working directories agree on where
  screenshots live; the archive manifest default honours
  `WSA_ARCHIVE_MANIFEST`.

### Fixed — data loss (from the 2026-09-03 review, unreleased until now)

- `reset` deleted **every** image file in the resolved screenshot directory
  rather than the screenshots the target database owns. With `WSA_CAPTURES_DIR`
  exported (the standalone installer does this), `wsa reset --yes --db
  /tmp/scratch.db` wiped the real screenshot library, and so did any test that
  exercised the reset path. Reset now deletes only files that the database's
  own captures reference, carry the `image_managed` ownership bit, resolve
  inside a managed capture root, and no other capture still references — the
  rule `delete-contact` and retention purge already used. User-imported images
  and unreferenced files are preserved.
- `reset` now prints the database path, the capture directory and a sample of
  the files it will remove, in both `--dry-run` and confirmed runs.
- The ownership rule lives in one place (`store.owned_capture_images`) instead
  of three near-copies.

### Fixed — test isolation

- The test suite inherited `WSA_*` from the developer's shell, so tests
  resolved the real database and screenshot directory. `tests/_env_guard.py`
  now scrubs those variables before `wsa` is imported in every test module,
  and a hygiene test fails if a module skips the guard.

### Fixed — privacy

- Removed real contact names, chat fragments and the in-repo denylist of
  private terms from the published tree. The release hygiene test now checks a
  git-ignored `.private-denylist` instead, and enforces a positive allowlist of
  placeholder fixture names.
- Added `MANIFEST.in` so the source distribution no longer ships the test suite.
- Local data is created owner-only: `0700` directories, `0600` database,
  screenshots, settings, logs, reports and exports. Both installers set
  `umask 077`.

### Fixed — dashboard security

- The local dashboard rejected nothing sent by a browser: any page could POST
  to it, and a DNS-rebinding page could read every contact timeline. It now
  validates `Host`/`Origin`, requires `Content-Type: application/json` and a
  per-session token on writes, and sends `Cross-Origin-Resource-Policy`.
- The CRM view reuses one profile build instead of three per poll, bounds its
  capture scan, and stops polling while the tab is hidden.

### Fixed — reliability (from the 2026-09-03 review)

- `watch` no longer exits on an unexpected error (full disk, locked database,
  missing helper); it logs and continues.
- Missing Xcode Command Line Tools now reports `xcode-select --install`
  instead of a bare `FileNotFoundError` on first capture.
- Failed automated captures (watch, MCP) delete the screenshot they created;
  one-shot `capture`/`quick-capture` keep it, controlled by
  `--keep-failed-image` / `--no-keep-failed-image`.
- `watch.log` rotates at 5 MB instead of growing without bound.
- `stop-watch` prints the database each matched process names, and says when a
  process carries no `--db` and therefore matches any selection.

### Fixed — MCP and crypto (from the 2026-09-03 review)

- Encrypted backups use PBKDF2 with 600,000 iterations instead of OpenSSL's
  10,000 default; `wsa backup --encrypt` prints the matching decrypt command.
  **Backups created before 1.4.5 still decrypt with the old default.**
- `create_encrypted_backup` only accepts a `WSA_`-prefixed passphrase variable,
  so a caller cannot select one whose value it already knows.
- The MCP capture root is trusted for media arguments only, not for database,
  export or backup paths; an unconfigured `wsa-mcp` defaults its trusted root
  to the database directory rather than the working directory.
- Retention cutoffs parse naive timestamps as local time, matching the rest of
  the codebase, instead of silently treating them as UTC.

## 1.4.4 - 2026-08-27

- Fixed contact attribution for full WeChat window screenshots: Vision OCR
  now uses the right-panel title bounds to recover the selected private chat
  even when the left session list contains many timestamps and unread badges.
- Added regression coverage for the “示例联系人” private-chat capture shape.

## 1.4.3 - 2026-08-27

- Added a CRM dashboard notice when captures contain only the WeChat session
  list or other non-conversation UI, explaining how to collect contact
  timelines from a specific chat window.
- Exposed capture count in the CRM summary so successful screenshots are
  visible even when no contact record can be derived.

## 1.4.2 - 2026-08-26

- Added a standalone one-line installer for PyPI users without a source
  checkout; it creates the data directory, virtual environment, shell env,
  database, and local screenshot directory.
- Made `WSA_DB` a supported default database override for installed CLI/MCP
  commands.
- Kept iCloud capture storage opt-in for standalone users via `--icloud` or
  `WSA_USE_ICLOUD=1`; local storage is the default.

## 1.4.1 - 2026-08-26

- Removed machine-specific path sentinels from the public test suite and
  republished the package with privacy-safe source distribution contents.
- Added explicit Apache-2.0 package metadata, security guidance, and release
  hygiene documentation.

## 1.4.0 - 2026-08-24

- Added the contact-centric local CRM dashboard with conversation timelines,
  derived summaries, relationship signals, and follow-up context.
- Added configurable iCloud/local screenshot storage and migration-safe path
  handling while keeping SQLite and logs local.
- Added accessibility-first capture, ScreenCaptureKit/window OCR fallback,
  perception diagnostics, privacy retention, redacted export, and encrypted
  backup controls.
- Added MCP and agent adapters for Hermes and OpenClaw with explicit
  confirmation gates for capture, writes, deletion, and outreach drafts.
