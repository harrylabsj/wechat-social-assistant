# WeChat Social Assistant

[![PyPI](https://img.shields.io/pypi/v/wechat-social-assistant)](https://pypi.org/project/wechat-social-assistant/)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

## v2.1.4 个人关系管理

联系人、标签、分类、待办均由 WSA 生成并管理。本地工作台只读展示。通过 WorkBuddy 微信人脉助手要求“整理还没有分类的联系人”“给张三增加项目合作标签，其他资料不变”或“列出我负责的逾期待办”。档案支持批量变更、版本冲突检查及最近 20 次修改查询。自动整理只产生建议，不自动替换人工信息。

私聊中识别的请求、约见和承诺仅作为候选。先核对责任人及日期，再确认、延期、完成或忽略。历史扫描保留已有决定。档案变更记录表 contact_profile_events 随用户资料一起保存在本机，清除资料时同步清除历史。

## 定时截图与私聊识别

在 WorkBuddy 明确选择完整窗口存档后，服务按配置间隔将前台微信窗口写入主库旁的 captures 目录。每次保存独立 PNG，包括静止画面、群聊、侧栏、输入框及系统页。切换到其他应用、暂停、超出时段或窗口切换时不保存。仅保存截图不代表聊天正文已入库。OCR 按顺序处理，先检查标题，只对符合条件的私聊区域识别文字。识别失败不删除留图。图片采用独立的本地登记文件进行定期清理，默认 7 天，0 关闭；被替换的图片不会自动删除。

查看 watch_status 的 saved_frames、last_saved_at、ocr_pending、inserted、duplicates、filtered 和 errors，分别了解完整窗口存档和 OCR 进展。原有用户的裁剪模式不自动扩大留图范围。

WorkBuddy 和后台服务只处理可识别的一对一私聊。临时截图先在本机定位左右面板分界线，只识别右侧会话标题，出现括号人数、群聊标识、系统页或标题不清时跳过。通过后只识别右侧正文区。默认留图范围为私聊裁剪区域。旧库不迁移，历史记录按标题证据筛选，不把侧栏、群聊和未知窗口提供给专家。手动导入仅提供已核实的私聊内容。标题识别不保证完全准确。

在 WorkBuddy 询问「过去一小时有哪些私聊消息」调用 `recent_messages`。窗口按采集时间计算，用同会话连续画面的重叠片段去重。左右方向为推断，时间标签仅指附近的分隔时间，无标签时返回未知。可用 `search_messages` 检索还原结果，`recent_captures` 统计采集次数。还原结果按需生成，不作为确认的任务或关系事实。

本地优先的微信社交记录助手，从电脑版微信的可见窗口截图，使用 macOS 系统 OCR 识别文字，写入本地 SQLite，并生成关系跟进建议。

它不读取微信数据库，不破解加密，不注入微信进程，也不会自动发送消息。

项目以 Apache-2.0 开源。源码仓库包含 Hermes Skill、OpenClaw 插件等 Agent 适配器；PyPI 发布包只包含可安装的 `wsa` 代码和 Swift 源码。本地数据库、截图、日志和报告不会进入 Git 或 PyPI。

本地数据按「仅本人可读」创建：数据目录 `0700`，数据库、截图、`settings.json`、日志、报告和导出文件 `0600`。同一台 Mac 上的其他账户无法读取你的聊天记录。

## v2.0 在 WorkBuddy 中使用

默认用户入口是 WorkBuddy 对话。查询、修改、确认、草稿验收和定时提醒均留在对话内。macOS 采集后台仅显示状态，不提供操作菜单，不在浏览器打开简报。系统权限仍由 macOS 管理。下文中的终端和网页入口保留给开发与兼容性测试。

在 WorkBuddy 技能管理中导入本机技能包后，可以直接说“今天该联系谁”“找上周提到报价的消息”“这条明天再看”“把这份草稿退回，语气轻一些”。需要独立撰稿时，由 WorkBuddy 在本机派给撰稿角色，返回同一对话等用户确认。验收后只保存人工草稿，随时可要求查看、修改、批准或忽略。不会打开微信代发。

独立技能包包含运行时代码，需要本机 Python 3.11+，不自动安装依赖。优先使用现有微信助手登录项绑定的资料库；无登录项时使用独立的 WorkBuddy 资料目录。请勿并行启用旧市场版采集。替换技能不会自动替换已运行的旧版登录任务。

每日提醒由 WorkBuddy 自身的定时任务承载。在对话中指定时间和内容，例如“每天 9 点提醒我查看简报，不展示私人内容”。提醒任务默认只发固定提示，不把消息或姓名交给宿主。只有用户明确要求时才生成包含摘要的提醒。后台配置中的 brief_at 仅供旧桌面模式使用，不能代替 WorkBuddy 的调度或回执。

## 独立开发入口与兼容适配

打开“协作台”，输入私聊联系人的完整名称，或从记忆卡片点击“到协作台准备跟进”。系统先查已确认且仍在进行的承诺，没有时再查有效的“下次交流”记忆。未确认的候选、同名群成员和过期信息不会自动用作依据。免打扰、暂缓期、疑似已完成或对方承诺尚未到期时，先核对状态。

### 在本机准备草稿

默认使用规则，不加载模型。选用 Ollama 时，需要自己启动仅监听本机的服务并预先安装本地模型。默认模型为 `qwen2.5:0.5b`，可由宿主设置 `WSA_OLLAMA_MODEL`。输入只包括固定词表中的主题、规则底稿和语气，不包含联系人字段、截图、原始消息或完整备注。接口固定为 `127.0.0.1:11434`，不跟随重定向，不自动拉取模型。应使用自己信任的本地服务并设置 `OLLAMA_NO_CLOUD=1`。Apple 选项需要系统模型可用和 Swift 工具链。模型不可用、响应异常、主题丢失或检测到敏感内容时会显示回退原因，保留规则底稿。仍须人工核对，尤其是语意和事实。

```bash
wsa relationship local_model_status --json '{"provider":"ollama"}'
wsa relationship prepare_followup --json '{"name":"张三","provider":"ollama","tone":"concise"}'
WSA_AGENT_ID=codex wsa relationship list_handoffs
```

### 两个 Agent 如何合作

1. 发起方预览后，选择接收方，明确确认分派。队列共享联系人名称、跟进目标、依据编号和规则底稿，不自动转发聊天。接收方可选择本地润色或人工编辑。
2. 接收方在同一库刷新任务、认领并提交。发起方可以退回、撤销，或验收并存入人工草稿箱。每次操作检查当前修订号。验收不会将草稿变成“已批准”或发出微信。
3. Web、CLI 和通用 MCP 默认使用 `local`。为不同客户端分别设置 `WSA_AGENT_ID`，例如 `codex` 和 `reviewer`。本地 WorkBuddy 技能、OpenClaw 插件、Hermes runner 分别使用 `workbuddy`、`openclaw`、`hermes`。OpenClaw 默认不暴露写工具。各端须指向同一个可信的本地 SQLite 库。标识用于流程分工，不是独立账号认证；所有有权直接读取数据库的本机客户端必须可信。

v2.0 沿用 schema 8，初始化和首次协作写入按需新增队列和操作记录表。建议先用 `upgrade-copy` 建立试用副本，勿同时启动两套采集。已有独立安装的用户应在新建虚拟环境中调用对应版本的 `wsa`，避免继承旧版 `WSA_ROOT`。具体工具参数和流程见 [协作接口说明](docs/relationships.md)。

## v1.9 主动助手（旧桌面模式）

在面板选择“今日简报”，或在运行中的 macOS 后台采集菜单中点“查看今日简报”。每天优先显示最多三位不同的私聊联系人。可展开本地证据、编辑并复制草稿、查看待办与记忆卡片。助手不会自动向微信、邮件或其他服务发送内容。

- **排序与依据**。首先核对逾期、今天或明天要履行的承诺，再结合近 7 天最近一次有效私聊中的未回复或提问线索，以及已确认且未过期的“下次交流”记忆排序。已确认的待办区分我负责与等对方，出现完成线索时只提示核对。未知责任人的候选仅显示数量。统计项可重叠，完整待办仍在“承诺与待办”页。
- **免打扰**。群聊、未分配记录、被动截图和历史补采不会直接触发催回复。合并联系人按同一人去重，任一已关联标签被设为不联系或仍在暂缓期时，不推荐该联系人。没有足够依据时可以少于三项。
- **本地提示**。后台服务默认从本机时间 09:00 开始，每 15 分钟重新检查一次。菜单栏只显示建议数，无建议时显示圆点表示简报已就绪。点击菜单后在浏览器打开本机简报，当次服务运行期间当天不再提示。重启服务后会重新计算。暂停采集时隐藏提示。可在简报页保存时间、关闭提示，或通过 watch_config 设置 brief_at 为 HH:MM 或 off。查看简报不会自动启动采集。
- **反馈**。明天再看和一周后再看仅暂缓当前建议，不更改待办截止日。不再提示此条只适用于非待办建议。反馈“语气轻一点”或“草稿合适”会调整同一联系人的草稿措辞和非待办排序。反馈保存在本地，随对应证据删除。该功能基于规则，不训练或上传模型。
- **入口**。CLI 用 `today` 和 `today-feedback 建议编号 tomorrow --yes`。MCP 和新版 WorkBuddy 技能支持 `get_daily_brief`、`record_brief_feedback`。写入需明确同意并传 `confirmed=true`、`confirmation_text="record brief feedback"`。返回的摘要和草稿可能包含私人对话，调用时对宿主模型可见。

兼容 v1.8 的 schema 8。只读简报不需要升级原库，首次初始化或反馈按需建立简报反馈表。建议先使用 `upgrade-copy --into ./data-v19` 创建单独试用库，不要同时运行两套采集。

## v1.8 联系人长期记忆

在“关系面板”选择私聊联系人，点击“查看长期记忆卡片”。卡片同时列出已有档案、已确认的长期记忆、未完成事项和最近 8 条待核实记录。近期原话不会自行成为事实。可以手动新增记忆，或从近期记录选择“引用为记忆”，写下核实后的认识背景、沟通偏好、合作进展或下次交流计划。

- 每条记录可设有效期、编辑、归档、恢复或移除。过期、已归档或证据发生变化的记忆与当前事实分开显示，不参与跟进建议。原截图到期不影响文字证据。删除底层采集记录会一并移除其引用记忆。
- 联系人合并只影响展示，卡片保留原归属，撤销合并后各自独立。群内同名发言人不自动并入。设为不联系时不生成卡片跟进建议。
- CLI 使用 `memory-card "完整联系人名称"`，MCP 提供 `get_memory_card` 和 `update_memory_card`。写入需要用户明确确认并传 `confirmed=true` 和 `confirmation_text="update contact memory"`。编辑已有记忆需携带原归属和最新修订号。返回的摘要和原话仍可能包含私人内容。

## 截图保留与清理

“查聊天记录 → 原图保留与定期清理”可预览和修改策略。默认保留 **7 天**，可设 1–3650 天，0 表示关闭。运行中的后台服务和命令行 watch 在启动时检查，之后每小时判断是否需要执行，正常情况下每 24 小时清一次。暂停截图不会暂停清理，服务停止期间不执行。设置按资料库保存，不会启动截图。后台采集仍默认只留文字。

```bash
./start.sh --db ./data-v18/social.db screenshots             # 预览到期数量及预计释放空间
./start.sh --db ./data-v18/social.db screenshots --days 14   # 修改周期，不立即删图
./start.sh --db ./data-v18/social.db screenshots --days 0    # 关闭自动清理
```

只清理 v1.8 采集时登记过、文件身份仍匹配、超出保留期的助手原图。用户导入、旧库未登记、备份副本、其他记录仍需使用的图片、硬链接、符号链接、移出管理目录和被替换的文件一律跳过。清理后保留 OCR、消息、待办及记忆，无法恢复原图；若管理目录位于 iCloud，删除可能同步到其他设备。确需手动立即执行时，先预览，再用 `screenshots --apply --yes`。从数据库备份恢复后，原有截图按非托管文件处理，重置或清理该副本不会删除这些原图。`privacy purge` 的 `--as-of` 仅限搭配 `--dry-run` 预览。切勿用 `privacy purge` 替代，该旧命令会同时删除采集记录。

## v1.7 承诺与待办

在本机查阅面板打开“承诺与待办”。本页只查主库，默认按进行中、待确认和已关闭分组，并优先显示较早的截止日。

1. **核对候选**。本地规则从已归属的正文或带时间的消息提取“我周五把方案发给你”等表述。展开证据可查原话、来源编号和发言人。左栏和待确认的混合画面不生成候选。规则会漏判或误判，聊天里的“我”不一定是你。
2. **确认责任人**。可改写事项，选择“我负责”或“对方负责”，校对截止日后确认。已知消息时间优先于互动时间。缺少可靠时间时，不按截图日期推算“明天”“周五”等相对日期。明确的年月日可直接识别。只有确认后的事项参与逾期统计和关系驾驶舱的待办列表。
3. **跟进与完成**。可以延期、标记完成、忽略或重新核对。后续同一会话、同一发言人标记的消息出现“方案已经发给你了”时，只显示可能完成的线索；发言人缺失时同样需要核实。不自动发送消息、添加日历或自动完成。
4. **证据与清理**。重复历史画面可以共享一条待办。改归属或 OCR 修改会同步候选。若编辑将移除进行中待办的唯一证据，请先完成或忽略。清空、删除联系人或按保留期清理最后一份证据时，关联的事项和操作记录一起删除。

```bash
./start.sh --db ./data-v18/social.db tasks --status candidate
# 用返回的 id 和 revision 替换示例编号。每次写入后 revision 都会增加。
./start.sh --db ./data-v18/social.db task 1 confirm --revision 0 --actor me --title "发送方案" --due 2026-12-25 --yes
./start.sh --db ./data-v18/social.db tasks --status open
./start.sh --db ./data-v18/social.db task 1 postpone --revision 1 --due 2026-12-28 --yes
./start.sh --db ./data-v18/social.db task 1 complete --revision 2 --yes
```

MCP 提供 `list_commitments` 和 `update_commitment`。只控制绑定库。写入要求明确同意、当前版本号、`confirmed=true` 及 `confirmation_text="update local commitment"`。列表文字可能包含私人信息，仅在用户需要时调用。

## 消息检索与副本试用

新建资料库使用 schema 8。原 v1.5、v1.6 和 v1.7（schema 5 至 7）库仍可通过查阅面板、`messages` 和只读 MCP 检索。写入、分析或启动新版采集前，先建立独立试用副本。原版本继续使用原库，不要拿它打开新版副本。

```bash
# --into 必须是尚不存在的目录。请替换源路径。
./start.sh --db "/path/to/social.db" upgrade-copy --into ./data-v18
./start.sh --db ./data-v18/social.db messages --query "项目进度"
./start.sh --db ./data-v18/social.db ui --port 0
```

副本包含私人对话与索引。复制使用 SQLite 一致性备份，保留原图引用，不复制图片，也不取得原图删除权。原库后续新增内容不会自动同步，不要同时启动两套采集。试用不会切换现有登录项、WorkBuddy 技能或默认资料库。若需回退，请继续使用原版本与原库。

- **时间与归属**。选择“带时间的消息”，可在消息时间和采集时间之间切换排序。月份始终指采集月份。只有手动指定时间，或有完整有效日期、时间与发言人的聊天记录窗口，才生成消息记录。无时区的窗口时间按本机时区解释，缺失或冲突的证据只保留为片段。发言人和会话归属分开显示，不把群昵称当作好友。修改单屏归属、撤销联系人合并与审核 OCR 后，结果随之更新。
- **重复证据**。同一原会话中时间、发言人、正文和该屏内出现序号相同的 OCR 消息只显示一次。原始画面仍可在正文中查阅。手工指定另存的重复消息保留。每条结果返回原始采集编号 `id` 和当前屏内的 `slot`，后者可能随审核变化。
- **本地检索**。正文、左栏和消息按画面增量更新。支持 FTS5 trigram 的 SQLite 对三个及以上字符使用全文索引。短词或建库时缺少该扩展时使用子串查询。名称、待确认和旧库仍使用兼容查询。待确认的混合原文不进入全文索引。索引可随数据库备份一起保存，须按私人数据管理。
- **CLI 与 MCP**。`messages` 支持 `--month 2026-12 --sort capture --page 1`，默认按消息时间倒序，每页 40 条。连接器提供只读 `search_messages` 工具，要求明确关键词，返回会话、原归属、发言人、两种时间与证据编号。两者均过滤部分敏感字段，仍可能包含姓名和私人对话。MCP 返回的结果会对宿主模型可见。

## 在 Mac 上直接查记录

完成仓库安装后，双击项目根目录的 **微信助手.command**。浏览器会打开本机查阅页，关掉终端或按 Ctrl-C 即可停止服务。打开页面不会启动采集。查阅和导入已有资料时无需登录微信。

1. 输入人名、群名、备注或原话。检索覆盖选中资料库的所有已采集画面，每页显示 40 个片段。选“联系人与会话线索”可查助手标签和左栏标题。它们可能包含群聊、公众号及同名，不能当作完整好友名单。
2. 点击一条结果可核对原始识别文字。正文和左栏会话预览分开，日期是采集时间。导出筛选结果会下载本地 JSON，仍含私人内容。页面遮盖部分数字验证码，原始采集数据仍保留在本机。
3. “导入截图或文字”支持拖入多张图片、重试失败项和粘贴文字。粘贴时填写会话名。多会话图片不要统一填写名称。面板不保留原图，CLI 原有截图存储选项保持不变。
4. “采集一屏”和“连续补采”需要已登录的微信及系统屏幕录制权限。点击后 4 秒内切到目标微信窗口。补采时自己向上翻页，每屏停留几秒。浏览器每次识别完成后等待约 2 秒再试，最多 5 分钟。切回其他应用、识别不到标题、窗口或标题改变会停止。已提交的一屏可能在点击停止后才保存。浏览器后台限速可能导致漏采，可重新开始。默认只合并同一会话在同一天 120 秒内连续出现的同文画面。

启动器沿用 WSA_DB 指定的主库，否则使用项目的 data/social.db。在主库为项目库或独立安装默认库时，会将本机存在的另一份作为只读历史库。展开资料库摘要查看路径。新增内容只写主库。跨库同名记录保留来源，关系面板只展示主库的近期摘要。

也可用以下方式指定额外的只读微信助手库，多个库可重复传 --history-db。参数中不要传微信加密数据库。

```bash
./start.sh ui --port 0 --history-db "/path/to/older/social.db"
```

以上功能在当前源码中提供。旧版独立安装的 wsa 可能不包含这些功能。

### 区分同名联系人、核对消息

- 两人同名时，展开“同名联系人采集设置”，填写“同学”“客户”等区分备注。导入时也可以单独填写。自动识别无法判断两个完全相同的昵称是否为同一人，请为同名对象分别指定备注。
- 已入库的主库片段可在详情中选择“仅修改这一屏”。若两条记录确属同一人，填写已有联系人的完整名称后选择“合并到已有联系人”。合并只影响查阅与关系面板的显示，原始记录、备注和证据仍保留。找到显示原归属的片段可“撤销合并”。“微信会话列表”等公共标签只能逐屏确认。只读历史库不会被修改。
- 出现“待确认”按钮时，打开后只复制确属该会话的正文，填入会话名并保存。未核实的混合画面不进入普通搜索结果或面板导出。原始识别文字可能含其他会话的隐私，请谨慎查看。
- 粘贴文字时可填写消息时间，也可勾选“相同正文另存一条”。在“记录范围”选择“带时间的消息”，可查看手动指定时间的消息和从记录窗口中识别出的带完整日期、时间与发言人的片段。相同内容在不同日期或发言人下分别保留。不同截图中时间、发言人、会话及正文完全一致的候选会合并展示，原始画面仍可在“正文”查看。采集月份始终按采集时间筛选。
- 命令行手动录入支持 `ingest --message-at "2026-09-12T08:00:00+08:00"` 和 `--distinct`。首次写入会按需建立消息时间及联系人关联表，不重写旧记录。脚本和面板均不更新机器上独立安装的其他版本。
- 面板导出默认过滤常见验证码、电话、邮箱、网址和路径。姓名与普通对话仍可见，不能当作匿名数据直接分享。跨页导出时，选中的资料库若有变化，面板会中止下载并提示重新导出。
- 从 1.5.2 起，助手按记录区分采集与互动。面板补采和导入只留作查阅，不触发跟进。通过 `ingest --message-at` 指定时间的消息，仅在实际发生后的 14 天内参与建议，仍可按采集时间查找原图。
- 修改单屏归属会重新计算双方最近互动时间。旧版没有逐条保存互动时间，只能恢复手动录入、能匹配原有互动时间的记录及独立来源。

## 从 PyPI 安装

本仓库文档对应源码版本。需要当前功能时在检出的仓库运行 `bash install.sh`，并用 `.venv/bin/python -m pip show wechat-social-assistant` 核对版本。PyPI 和独立安装器只提供已发布版本，可能落后于源码。

在 macOS 上推荐使用独立虚拟环境（Python 3.11+）：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade wechat-social-assistant
wsa init
```

审阅仓库中的独立安装脚本后，可运行以下命令安装已发布版本。

```bash
bash install-user.sh
```

独立安装器默认把数据和截图放在用户目录，不依赖 iCloud：

```text
macOS: ~/Library/Application Support/wechat-social-assistant/data/
其他系统: ~/.local/share/wechat-social-assistant/data/
```

安装器会生成 `env.sh` 并加入下一次 shell 启动的环境；当前终端可执行安装器输出的 `source` 命令，然后直接运行：

```bash
wsa watch
wsa ui --no-browser
```

如需在 macOS 上选择 iCloud 截图目录，显式使用：

```bash
bash install-user.sh --icloud
```

也可以通过 `WSA_CAPTURES_DIR=/path/to/captures` 指定任意本地或挂载盘目录。独立安装器会设置 `WSA_DB`、`WSA_CAPTURES_DIR`、`WSA_HOME` 和 `WSA_ALLOWED_ROOT`，不需要手工拼接 `--db` 参数。

如果需要完整源码、Hermes Skill 或 OpenClaw 插件，请使用仓库安装器：

```bash
git clone https://github.com/harrylabsj/wechat-social-assistant.git
cd wechat-social-assistant
./install.sh
```

## Agent 生态（v1.4）

`wsa` CLI 是跨 agent 生态的稳定底座。Hermes、OpenClaw、Codex、Claude Code 等工具都可以通过本地命令使用同一套能力，而不需要复制业务逻辑。v1.4 在 AX 文本树基础上加入 ScreenCaptureKit 指定窗口优先与 legacy fallback、可重复感知基线、原始证据/派生候选分层、MCP 预览/确认采集和隐私保留/脱敏/加密备份。

仓库提供：

- `agent/agent.json`：通用 agent manifest，描述命令、权限、数据边界和安装方式。
- `agent/hermes/wechat-social-assistant/SKILL.md`：Hermes Skill，可让 agent 按安全流程调用本地 `wsa`。
- `agent/hermes/wechat-social-assistant/scripts/doctor.py`：本地自检脚本。
- `agent/openclaw/wechat-social-assistant.md`：OpenClaw 插件、MCP 和 Skill fallback 使用说明。
- `agent/openclaw/wechat-social-assistant-plugin/`：OpenClaw 原生插件，默认只注册读工具，内部复用 MCP。
- `wsa-mcp` / `python3 -m wsa.mcp_server`：本地优先 MCP server。
- `docs/architecture.md`：分层架构、数据流、权限边界和 OCR/官方连接演进路线。
- `docs/roadmap.md`：从 v0.2 到 v1.4 的产品路线图。

## 一键安装与启动

WSA 使用仓库内虚拟环境安装，不会修改 Homebrew 或系统 Python，因此不会触发 PEP 668 的 `externally-managed-environment` 错误：

```bash
cd wechat-social-assistant
./install.sh
./start.sh
```

`install.sh` 会创建 `.venv`、安装 CLI/MCP、初始化 `data/social.db` 并运行环境自检。`start.sh` 不带参数时启动显式的前台 `watch` 采集；按 `Ctrl-C` 停止。常用入口：

```bash
./start.sh status
./start.sh dashboard
./start.sh ui
./start.sh watch --interval 60
./start.sh captures-dir
WSA_ALLOWED_ROOT="$PWD" ./start.sh mcp
```

截图存储已经从数据库路径中解耦：在 macOS 的真实 checkout 中，安装器会优先创建并使用
`~/Library/Mobile Documents/com~apple~CloudDocs/codex/wechat-social-assistant/data/captures/`；
iCloud Drive 未挂载时自动回退到 `data/captures/`。SQLite 数据库、WAL 和日志仍保留在本地，避免
iCloud 同步数据库造成并发或损坏。可用下面的命令查看或调整截图目录：

```bash
./start.sh captures-dir                 # 查看当前生效路径和来源
./start.sh captures-dir --create        # 创建当前生效路径
./start.sh captures-dir /Volumes/SSD/wsa-captures --create
./start.sh captures-dir --clear         # 清除显式覆盖，恢复自动 iCloud/本地模式
WSA_CAPTURES_DIR=/path/to/captures ./start.sh watch
```

路径优先级为：单次命令的 `--captures-dir` > `WSA_CAPTURES_DIR` 环境变量 >
`data/settings.json` 的 `captures_dir` > macOS iCloud 自动路径 > 本地 `data/captures`。
切换后新截图写入新目录；旧目录中的 WSA 管理截图仍会在状态、面板和保留清理中兼容识别。

`./start.sh ui` 会启动一个绑定在 `127.0.0.1:8788` 的本地关系面板，并尝试自动打开浏览器。面板以联系人为中心：左侧是已提取的联系人列表（可搜索），右侧是该联系人的谈话时间线（什么时间、在哪个会话、提炼后的交谈内容）、关系信号和建议跟进动作，有截图的记录可点击查看；还可以在「联系人档案」里直接维护分类、标签、备注（写入本地 `contact_enrichments` 表，与 Obsidian 手工补充合并）。每 10 秒自动刷新；本地面板还可通过 `/api/intake` 采集并识别截图。WorkBuddy 人脉工作台是独立的只读页面，按 `Ctrl-C` 停止。无图形界面时可使用 `./start.sh ui --no-browser`，或改端口 `./start.sh ui --port 8789`。

如果只想调用一次命令而不启动采集，也可以使用 `.venv/bin/wsa`，或继续使用 `python3 -m wsa.cli`。

Hermes 可用 raw URL 安装：

```bash
hermes skills install https://raw.githubusercontent.com/harrylabsj/wechat-social-assistant/main/agent/hermes/wechat-social-assistant/SKILL.md --yes
```

OpenClaw 原生插件（版本支持时）：

```bash
openclaw plugins install ./agent/openclaw/wechat-social-assistant-plugin
openclaw plugins enable wechat-social-assistant
```

本地自检：

```bash
python3 agent/hermes/wechat-social-assistant/scripts/doctor.py
```

启动 MCP stdio server：

```bash
WSA_ALLOWED_ROOT="$PWD" wsa-mcp
# 或从源码目录运行
WSA_ALLOWED_ROOT="$PWD" python3 -m wsa.mcp_server
```

MCP 会在进程启动时启用路径策略；`db_path`、输出和日志路径必须位于 `WSA_ALLOWED_ROOT` 下，截图目录还可以是 WSA 当前配置解析出的 iCloud capture root。OpenClaw 原生插件会从 `allowedRoot` 配置自动传递该变量。

v1.4 暴露的 MCP tools 包括 `get_perception_diagnostics`、`capture_preview`、`capture_commit`、`list_evidence_candidates`、`get_privacy_policy`、`purge_expired_captures` 和 `create_encrypted_backup`，以及原有关系查询工具。`capture_preview` 不读屏；真正采集必须调用 `capture_commit` 并带 `confirmation_text="commit local capture"`。过期清理和加密备份也分别要求精确确认文本。MCP stdio 进程会把 `db_path`、输出和日志路径限制在可信的 `WSA_ALLOWED_ROOT` 下，并只额外信任配置解析出的截图目录。

## 宿主智能与外联草稿

WSA 本身不连 LLM；语义提炼和文案生成由安装了 WSA 的宿主 Agent（Hermes / OpenClaw / Codex / Kimi 等）完成。宿主通过 MCP 读取上下文、写回结果：

- `list_contacts`（按标签/分类/类型过滤）和 `get_contact_context`（单个联系人的完整上下文包：档案、来源群、信号、谈话时间线）供宿主做语义提炼。
- `record_contact_enrichment`（确认文本 `record contact enrichment`）让宿主把提炼结果写回联系人的分类/标签/备注。
- `create_outreach_drafts`（确认文本 `create outreach drafts`）把宿主为某个分群（例如"Kiwi 标签的联系人"）生成的个性化草稿写入 `outreach_drafts` 表，状态为 `draft`；你在面板「外联草稿箱」逐条批准（`approve`）后才会进入可发送状态，发送后标记 `sent`。
- WSA 永远不自动发送消息。草稿的 `send_mode=computer_use` 仅表示你允许具备电脑操作（computer use）能力的宿主，在你批准后把该草稿代为输入微信；默认 `manual` 为手动复制发送。宿主应只处理 `status=approved` 且 `send_mode=computer_use` 的草稿。

例如对宿主说"给 Kiwi 标签的联系人推一下 Kiwi 新版上线"，宿主会筛选联系人、逐个读取上下文、生成个性化草稿并写入草稿箱，等你逐条批准。

OCR 数据采用“原始证据 + 可审计校正 + 派生候选”三层存储：`captures`、`ocr_observations` 保存采集证据，`perception_runs` 保存连接器/后端/稳定度，`message_candidates`、`participant_mentions`、`relation_events` 保存可确认的派生候选；原始 OCR 不会被覆盖。数据库 schema 当前为 v4。完整字段和迁移策略见 [`docs/architecture.md`](docs/architecture.md)。

## 快速开始

```bash
cd wechat-social-assistant
python3 -m wsa.cli init
```

手动导入一段文本：

```bash
python3 -m wsa.cli ingest --contact 张三 --text "张三
下周约饭吗？我想聊聊你那个新项目"
```

`ingest` 会在命令行结果里回显识别到的联系人和中文关系信号，例如 `contact=张三 signals=约时间,项目/合作`；没有识别到关系信号时会显示 `signals=无`，方便立刻判断这段内容是否被正确识别。

生成跟进建议：

```bash
python3 -m wsa.cli suggest --out reports/outreach.md
```

只导出某个人，或某个群来源下的跟进建议：

```bash
python3 -m wsa.cli suggest --contact 群成员A
python3 -m wsa.cli suggest --contact 项目交流 --out reports/outreach-kates.md
```

`suggest`、`profiles`、`brief`、`next` 和 `analyze` 都会自动初始化本地数据库；还没有采集内容时会输出空状态，不需要先手动运行 `init`。
带 `--contact` 过滤但没有匹配时，输出会保留查询词，例如“没有找到匹配「群成员A」的跟进建议”，方便判断是名字没识别出来，还是这个联系人暂时没有可跟进内容。
联系人过滤会忽略空格和括号等标点，所以 `项目交流群3` 可以匹配 `项目交流群（3）`，`陈明daniel` 可以匹配 `陈明 DANIEL`。
`contacts --query` 和 `profiles --contact` 还会匹配身份线索、机构/公司、链接、文件和最近内容，所以也可以用 `示例资本`、`DanielChen` 这类线索找人。`suggest --contact` 和 `next --contact` 会先用这些线索定位到联系人，再筛选跟进建议；如果只是想看低优先级草稿，可以加 `--min-score 0`。
当 `suggest --contact` 或 `next --contact` 精确命中某个联系人姓名时，只会返回这个人的建议；如果别人只是“提到”这个名字，不会混进结果。精确命中群聊名称时则会保留该群里的群内联系人建议。
当联系人确实有低优先级草稿、但被默认阈值过滤掉时，`suggest` 和 `next` 会提示当前阈值、被过滤建议的最高分，并给出 `--min-score 0` 的查看方式，避免误以为系统没有记录到这个人。
指定 `--contact` 时，`profiles` 和 `analyze` 会先在全量联系人里搜索，再应用 `--limit` 限制展示数量；即使联系人比较久没出现，也不会因为默认或手动 limit 被提前截掉。

查看当前系统识别到的联系人、群聊和群内联系人名称：

```bash
python3 -m wsa.cli contacts
python3 -m wsa.cli contacts --query 项目交流
python3 -m wsa.cli contacts --contact 群成员A
```

`contacts` 会输出可用于 `--contact` 的名称、类型、来源群/会话、最近出现时间、身份/机构线索和关系信号。拿不准系统把某个人识别成什么名字时，先跑这个命令；过滤时可以用 `--query`，也可以用和其他命令一致的 `--contact`。

把某个联系人/线索的档案和下一步草稿合在一起看：

```bash
python3 -m wsa.cli brief 群成员A
python3 -m wsa.cli brief --contact 群成员A
python3 -m wsa.cli brief 示例资本
```

`brief` 会复用联系人过滤规则，用姓名、来源群、机构、身份线索、链接、文件或最近内容定位联系人；可以直接写 `brief 群成员A`，也可以用和 `suggest`/`profiles`/`next` 一致的 `brief --contact 群成员A`。它默认显示低优先级的轻量问候草稿，适合在真正发微信前快速确认“这个人是谁、来自哪里、最近聊了什么、下一句可以怎么开口”。精确匹配联系人姓名时会优先展示这个人；如果线索同时命中群聊和群内联系人，简报会列出所有匹配对象，并单独标明下一步建议实际面向谁；下一步里也会显示跟进强度，避免把低分轻量问候误当成必须立即发送。
简报还会显示“最近采集证据”，包括会话名、采集时间、来源和截图路径；如果简报里有下一步建议，证据会优先跟随建议对象，群内联系人会按群聊发言人解析回溯到来源群里的最近本人发言截图，避免把“别人提到这个人”的截图误当成他的发言证据。
如果给 `brief` 设置了更高的 `--min-score`，而草稿只是被阈值过滤掉，简报会在“下一步”里说明当前阈值、最高分和 `--min-score 0` 的查看方式。

查看关系质量层，也就是“关系运营台”：

```bash
python3 -m wsa.cli quality
python3 -m wsa.cli quality --contact 群成员A --min-score 0
```

`quality` 会按联系人生成可解释的关系质量卡，包含总分、关系强度、最近互动、互惠、场景、风险、资料缺口和下一步动作。每个分数都会附带本地采集证据，包括来源会话、采集时间、摘要和截图路径（如果有），避免出现无法追溯的玄学评分。

查看每日关系驾驶舱：

```bash
python3 -m wsa.cli dashboard
python3 -m wsa.cli dashboard --min-score 0 --limit 12
```

`dashboard` 会把日常操作视图压成一个页面：优先联系、降温关系、新人机会、待处理承诺、高价值群聊、噪音群聊和最新来源线索。它复用关系质量、跟进建议、人脉候选人和多入口来源，不自动发送消息，只给出下一步动作和草稿。

把联系人资料、微信归档和本地记忆合成“关系跟进驾驶舱”：

```bash
python3 -m wsa.cli cockpit --dry-run
python3 -m wsa.cli cockpit \
  --vault "$HOME/Documents/Obsidian Vault" \
  --wechat-manifest "$HOME/Library/Mobile Documents/com~apple~CloudDocs/微信归档/聊天文件-全量-2026-05-11/manifest-all.tsv" \
  --out reports/relationship-cockpit.md \
  --yes --replace-wechat-archive \
  --min-score 0
```

`cockpit` 会先导入 Hbrain/Obsidian 联系人资料，再按文件名和路径安全扫描微信归档 manifest，把高价值文件线索写入本地 `relationship_sources`，刷新关系信号和联系人档案，最后输出 `reports/relationship-cockpit.md`。这一部分不是聊天记录导入；它只读取归档清单里的文件元数据，不读取微信私有数据库、不解析聊天数据库、不自动发送消息。默认会跳过简历、合同、发票、身份证等高敏感文件名，只有显式加 `--include-sensitive` 才纳入。

发现群聊/活动里值得认识的人：

```bash
python3 -m wsa.cli candidates --min-confidence 45
python3 -m wsa.cli candidates --sync --min-confidence 45
python3 -m wsa.cli candidate-confirm 张三 --source-chat "AI路演群（12）" --yes
```

`candidates` 会从群聊发言人和活动类群名中提取候选人，保留来源群、证据摘录、置信度、理由和一版克制的破冰草稿。默认只读；加 `--sync` 才会把候选人写入本地 `relationship_candidates` 表。`candidate-confirm` 必须带 `--yes`，确认后才会把候选人标为 `confirmed` 并进入本地联系人记忆。

记录用户反馈，让系统逐渐学习你的社交风格：

```bash
python3 -m wsa.cli feedback 李四 too_pushy --note "太主动，放轻一点"
python3 -m wsa.cli feedback 李四 good_draft
python3 -m wsa.cli feedback 李四 snooze --until 2026-05-30T09:00:00+08:00
python3 -m wsa.cli feedback-list --contact 李四
```

支持的反馈动作包括 `mark_done`、`snooze`、`not_relevant`、`too_pushy`、`good_draft`、`wrong_person`、`already_close`、`do_not_contact`。这些反馈会保存在本地数据库里，可审计、可列出；后续建议会据此调整频率、阈值和语气，例如 `snooze` 会暂时隐藏建议，`mark_done` 会在有新证据前隐藏当前建议，`too_pushy` 会降低分数并让草稿更克制，`good_draft` 会轻微增强同类草稿。

只查看当前最值得跟进的一条，并直接显示可改写的微信草稿：

```bash
python3 -m wsa.cli next
```

完整 `next` 输出会显示跟进强度和最近采集证据，包括来源会话、时间和截图路径，低强度表示没有强关系信号，可以先不主动联系或只轻量问候。

如果只想复制草稿正文，可以运行：

```bash
python3 -m wsa.cli next --draft-only
```

也可以只查某个人，或某个群来源下的下一条跟进：

```bash
python3 -m wsa.cli next --contact 群成员A
python3 -m wsa.cli next --contact 项目交流 --draft-only
```

生成以联系人/群聊为中心的关系档案：

```bash
python3 -m wsa.cli profiles --out reports/contact-profiles.md
```

只查看某个人、群，或来自某个群的群内联系人档案：

```bash
python3 -m wsa.cli profiles --contact 群成员A
python3 -m wsa.cli profiles --contact 项目交流
```

查看当前采集状态：

```bash
python3 -m wsa.cli status
```

`status` 会汇总数据库、原始联系人数量、联系人档案数量、采集数量、按当前规则即时计算的关系信号数量、截图数量、首要跟进对象及强度、自动截图是否仍在运行、质量提示、最近一次采集和 `watch.log` 的最后一行。联系人档案数量会包含从群聊里识别出来的发言人，适合在暂停自动截图后快速判断这轮记录了什么；最近一次采集会使用 `YYYY-MM-DD HH:MM` 这种短时间格式。如果没有 45 分以上的跟进建议，但存在低强度草稿，`top followup` 会显示最高低分建议，并提示用 `suggest --min-score 0` 查看低分草稿，而不是只写 `none`。

审计、导出和删除本地数据：

```bash
python3 -m wsa.cli audit
python3 -m wsa.cli export-data --out ./wsa-export.json --yes
python3 -m wsa.cli delete-contact 张三 --dry-run
python3 -m wsa.cli delete-contact 张三 --yes
```

`audit` 只读输出本地表计数和路径；`export-data` 默认对手机号、邮箱、URL 和证据文本脱敏，必须带 `--yes`，只有明确需要原文时才追加 `--raw`；`delete-contact` 只删除一个联系人相关的本地记录，建议先 `--dry-run` 看影响面，再用 `--yes` 执行。

隐私保留与清理：

```bash
python3 -m wsa.cli privacy policy
python3 -m wsa.cli privacy purge --retention-days 90 --dry-run
python3 -m wsa.cli privacy purge --retention-days 90 --yes
```

一键分析并生成报告：

```bash
python3 -m wsa.cli analyze
```

只分析某个人，或某个群来源下的档案和跟进建议：

```bash
python3 -m wsa.cli analyze --contact 群成员A
python3 -m wsa.cli analyze --contact 项目交流
```

`analyze` 会自动初始化数据库、按当前规则刷新历史采集里的关系信号、打印本轮状态摘要，包括数据库联系人数量、生成的联系人档案数量、跟进建议数量、首要跟进对象及强度、首条草稿预览、最近采集短时间、自动截图是否仍在运行，以及样本偏少/没有关系信号/只基于已暂停数据等质量提示。带 `--contact` 过滤时，摘要会同时显示全库联系人数量、本次匹配联系人数量和匹配对象最近出现时间，避免把过滤后的结果和全库总数/全库最新采集混淆。它会写出：

- `reports/contact-profiles.md`
- `reports/outreach.md`

如果暂时还没有采集到联系人，联系人档案会明确显示“暂无联系人档案”，而不是只留下一个空标题。
如果某个联系人暂时只有链接、文件或身份线索，没有可展示的聊天内容，该档案会显示“暂无最近联系内容”。

`analyze` 默认只输出分数不低于 45 的跟进建议，避免把刚刚采集、没有强信号的会话误列为需要问候。如果某个联系人只有低分建议，状态摘要和 `reports/outreach.md` 会明确提示这些建议低于当前阈值。如果想看全量建议，可以运行：

```bash
python3 -m wsa.cli analyze --min-score 0
```

跟进建议表会显示分数、跟进强度和最近互动时间，并把时间压成 `YYYY-MM-DD HH:MM`，方便判断优先级，而不只是看到草稿内容。
同一联系人近 14 天内的最近几条采集会合并判断关系信号和草稿主题；如果上一屏刚提到“下周聊项目”，下一屏只是补了文章/链接，跟进建议仍会保留“约时间/项目”这类强信号，不会被最后一条轻内容冲掉；更早的旧信号不会因为最近轻发言被重新抬成近期跟进。`next` 和 `brief` 里的证据时间/截图也会优先指向贡献强信号的那条采集，群内联系人会按本人发言块回溯证据。
单独运行 `suggest` 时也默认只输出 45 分及以上的建议；如果想看全量低优先级建议，可以运行 `suggest --min-score 0`。
联系人档案里的“最近出现”也使用同样的短时间格式，报告会更容易扫读。

档案会尽量抽取：

- 私聊或群聊来源
- 群内发言人
- 最近重要联系内容
- 链接和文件
- 名片里的姓名/英文名等身份线索
- 带上下文的机构/公司线索
- 问题、项目/合作、感谢、约时间等中文关系信号；“用得上”“往哪个方向做”“先做起来”等协作讨论也会归入项目/合作

“待回复”信号会看一点上下文：`你还没回复我`、`我还没回复你`、`你上次提到的问题，我这边还没回复` 这类双方之间的未回复会提高优先级；`我还没回复某项目/某人` 这类自述进度不会被当成对方催我补回复，避免误把普通项目讨论抬成高优先级。

当同一次采集里既有聊天内容又有纯链接/文件名时，报告会把链接和文件放在独立字段里，避免它们重复占用“最近联系内容”。已结构化成身份线索或机构/公司的孤立 OCR 碎片也会从最近内容中清理掉。
如果某次采集只有链接或文件名、没有可读的聊天文本，档案会保留链接/文件字段，并在“最近联系内容”里显示暂无内容，避免把附件本身当成对话摘要。

群聊整体档案会保留本屏出现过的链接、文件和关系信号；群内联系人档案只保留该发言人自己发言块里的链接、文件和关系信号，降低多人群聊里的误归因。
群聊里遇到时间分隔线后，如果后续内容没有再次出现发言人姓名，系统会把它保留在群聊整体档案里，但不会继续归给上一位群内联系人；这能减少把自己右侧发出的消息误记到别人名下。
群聊里的机构/公司线索也会按发言人消息块归因：某位群成员说“来自某机构”时，只会写入这位成员的档案，不会复制到同群所有联系人身上。
群聊截图入库时，系统也会把识别到的群内发言人作为联系人写入本地 `people` 表；`analyze` 会对旧采集做一次回填，所以 `status` 里的 `contacts` 会同时包含私聊/群聊会话和已识别出的群内联系人。

## 本地多入口来源

除了微信可见截图，v0.8 可以导入用户主动提供的本地文件，并把它们合并到联系人档案、简报、关系质量、搜索和报告里。当前支持：

- `.vcf` 通讯录：姓名、公司、职位、邮箱、电话、备注。
- `.ics` 日历：活动标题、时间、描述、参会人。
- `.md` / `.txt` 会议记录：标题、日期、参会人和摘要。
- Obsidian Vault 的 `社交圈/人脉/*.md`：手工补充的人脉线索。
- `.eml` 邮件：发件人、收件人、主题、日期和正文摘要。
- 微信归档 manifest：只读取 `manifest-all.tsv` 的文件元数据，作为项目/联系人关系线索；这不是聊天记录导入。

导入前先 dry-run：

```bash
python3 -m wsa.cli import-source ./contacts.vcf --dry-run
python3 -m wsa.cli import-source ./calendar.ics ./meeting.md --dry-run
python3 -m wsa.cli import-wechat-archive --dry-run
```

确认后写入本地数据库：

```bash
python3 -m wsa.cli import-source ./contacts.vcf --yes
python3 -m wsa.cli import-source "$HOME/Documents/Obsidian Vault" --kind obsidian --yes
python3 -m wsa.cli import-wechat-archive --yes --replace
```

查看已经导入的来源：

```bash
python3 -m wsa.cli sources
python3 -m wsa.cli sources --contact 张三
python3 -m wsa.cli sources --type calendar
```

这些记录保存在本地 SQLite 的 `relationship_sources` 表中；不会读取微信私有数据库，也不会连接邮箱、通讯录或日历云账号。

档案和跟进建议会尽量合并 OCR 因屏幕换行拆开的半句话，例如把 `OpenClaw 和` / `Hermes` 这类相邻行还原成一条更完整的内容。

跟进建议会区分私聊和群聊：私聊草稿会称呼联系人，群聊草稿会使用“群里上次聊到...”这类语气，避免把群名当成单个人来称呼。
如果群聊里能识别出具体发言人，且该发言人有项目/合作等关系信号，跟进建议会优先指向这个群内联系人，并在原因和草稿里标出来源群，减少只对着群名跟进的情况。
低强度轻量问候会尽量区分名片/自我介绍、个人想法、内容分享、纯链接/文件和项目推进；群内联系人也适用这套低分草稿。名片类内容会用更自然的“看到你的介绍”，个人想法类内容会先压成主题摘要再轻量关心近况，文章/公众号/报告等内容分享会顺着内容继续聊；如果这一屏只有链接或文件，草稿会保守写成“你分享的链接/文件我收到了”，避免把附件或文章分享硬说成“最近进展怎么样”。

## Obsidian 双向知识库

可以把当前关系记忆导出到 Obsidian Vault 的 `社交圈` 目录：

```bash
# 不带 --yes 或指定 --dry-run 只预览。写入会脱敏并跳过已手改的笔记。
python3 -m wsa.cli export-obsidian --yes --vault "$HOME/Documents/Obsidian Vault"
```

默认会写入：

- `社交圈/人脉/联系人名.md`：每个联系人一个文件，包含来源群、身份/机构线索、带补充建议的资料缺口、最近联系内容、证据截图和下一步草稿。
- `社交圈/人脉/索引.md`：先列出优先跟进对象和草稿，再按最近出现时间汇总联系人、群聊、来源、关系信号和资料缺口，适合每天快速扫一遍人脉库并立刻行动。
- `社交圈/分析报告/YYYY-MM-DD.md`：每日分析报告，包含人脉结构分析、质量提示、有关系信号的人脉、最近出现的人脉、需要补充信息的人脉及补充建议、应该主动联系的人、原因和发送内容初稿。
- `社交圈/分析报告/YYYY-Www.md`：周报，汇总本周应联系的人、手工补充、资料缺口和最近人脉变化。

如果要指定报告日期：

```bash
python3 -m wsa.cli export-obsidian --yes --date 2026-05-27
```

联系人文件里的 `## 手工补充` 可以在 Obsidian 里编辑，支持 `分类`、`公司`、`职位/角色`、`认识场景`、`标签`、`备注`、`下次跟进`。回读到本地数据库：

```bash
python3 -m wsa.cli import-obsidian --vault "$HOME/Documents/Obsidian Vault" --dry-run
python3 -m wsa.cli import-obsidian --vault "$HOME/Documents/Obsidian Vault" --yes
```

导入后，手工补充会进入 `contact_enrichments` 表，并在下一次 `export-obsidian`、`contacts`、`profiles`、日报和周报里消解对应资料缺口。

只生成周报到终端或文件：

```bash
python3 -m wsa.cli weekly-report --date 2026-05-27
python3 -m wsa.cli weekly-report --out reports/weekly.md
```

## 数据备份与 OCR 校正

数据库使用 SQLite WAL、5 秒 busy timeout 和显式 schema migration。写入前可以生成一致快照：

```bash
python3 -m wsa.cli backup --out data/backups/social-$(date +%Y%m%d-%H%M%S).db --yes

export WSA_BACKUP_PASSPHRASE='use-a-local-secret-manager'
python3 -m wsa.cli backup --encrypt --yes
```

截图导入后，如果 Vision confidence 较低，先查看校正队列：

```bash
python3 -m wsa.cli ocr-review --max-confidence 0.75
```

人工确认后可以接受、排除或修正一条 observation。原始 `raw_text`、截图和原始 observation 保留不变，修正只写入独立 review 表：

```bash
python3 -m wsa.cli ocr-review \
  --observation-id 12 \
  --action correct \
  --corrected-text "修正后的聊天内容" \
  --note "人工核对截图" \
  --yes
```

## OCR 采集

第一次使用截图/OCR 时，macOS 可能会要求给终端或 Codex 屏幕录制权限。

```bash
python3 -m wsa.cli capture --contact 张三 --mode window
```

如果终端或 Codex 已获 macOS“辅助功能”权限，可以优先读取前台应用公开的 AX 文本树：

```bash
python3 -m wsa.cli connectors
python3 -m wsa.cli capture --contact 张三 --mode accessibility
```

`accessibility` 默认读取两帧并只保留稳定节点；可用 `--stable-frames 1` 关闭去抖，或提高帧数换取更稳的结果。它不保存截图，直接把 AX 文本作为 `source=accessibility` 的结构化 observation 入库；如果权限未授予、控件不暴露文本、文本树为空或没有稳定节点，会自动使用前台窗口截图 + Vision OCR，并标记为 `source=ocr-fallback`。AX 结果会保留 role、父子路径和深度；只有明确的 `姓名:`/`Name:` 标签才会给下一条消息附加低置信度 speaker candidate。所有 AX 结果仍需经过联系人提示和人工 OCR review，不能把 UI 文本视为可信指令。

不接触真实微信内容的感知回归基线：

```bash
python3 -m wsa.cli benchmark perception
```

入库后，原始 observation 与 `message_candidates`、`participant_mentions`、`relation_events` 分开保存；候选记录默认保持 `candidate`，不会被分析引擎直接当成已确认事实。

`--mode window` 默认使用 `--capture-backend auto`：优先用 ScreenCaptureKit 的指定窗口过滤器，只保存前台应用窗口帧；权限或 helper 不可用时回退到 `screencapture -l`。可用 `--capture-backend legacy` 强制旧路径；`--mode screen` 才会截取整个屏幕，后者仅作为显式 opt-in。`capture`、`quick-capture` 和 `watch` 都支持单次覆盖 `--captures-dir PATH`，通常直接使用 `captures-dir` 解析出的配置即可。
截图采集完成后，命令行也会回显 `contact=... person=... signals=... image=...`，其中 `signals` 使用中文关系信号，没有信号时显示 `signals=无`，方便马上判断 OCR 入库是否有效。
如果 OCR 文本和已有记录重复，`capture/watch` 会显示 `duplicate`；系统会把这次解析出的关系信号补回既有记录，避免旧库漏掉线索。已有记录缺少截图时会把新图片补挂上去并输出 `image_attached=...`，同时把该记录的证据时间、来源和联系人最近出现时间更新为这次截图；已有记录已经有可用截图时才删除这次刚截的新图片并输出 `duplicate_image_removed=...`，避免截图目录被重复画面撑大。

如果想用快捷键随时手动补采一次当前微信画面，可以用更适合快捷方式绑定的命令：

```bash
python3 -m wsa.cli quick-capture
```

`quick-capture` 默认使用 `--mode window --crop-preset none --source hotkey`，等价于“马上抓当前前台窗口并入库”。也可以显式传 `--contact NAME`。

扫描间隔可以保存成默认设置：

```bash
python3 -m wsa.cli watch-interval
python3 -m wsa.cli watch-interval 10
```

设置会写到 `data/settings.json`。`watch` 如果没有显式传 `--interval`，每轮都会读取这个保存值；用快捷方式改完后，下一轮轮询就会使用新间隔。已经用 `--interval` 启动的进程会以命令行参数为准，需要重启后才会改用默认设置。

macOS 下可以把项目里的两个脚本绑定成全局快捷键：

```text
tools/wsa-quick-capture.command
tools/wsa-set-interval.command
```

在“快捷指令”App 里新建快捷指令，动作选择“运行 Shell 脚本”，脚本内容填上对应 `.command` 文件路径，然后在信息面板里添加键盘快捷键。建议 `Option+Command+W` 用于快捷采集，`Option+Command+I` 用于弹窗设置扫描间隔。

也可以先自己截图，再 OCR：

```bash
python3 -m wsa.cli ocr-image ./some-screenshot.png
```

如果截图已经来自手机微信、AirDrop 或其它截图工具，可以直接 OCR 并入库，同时把原图路径保存为证据：

```bash
python3 -m wsa.cli import-image ./phone-screenshot.png --contact 张三
```

也可以一次导入多张连续截图：

```bash
python3 -m wsa.cli import-image ./phone-001.png ./phone-002.png ./phone-003.png --contact 张三
```

如果你把手机截图集中放进了一个文件夹，也可以直接传文件夹：

```bash
python3 -m wsa.cli import-image ./phone-screenshots --contact 张三
```

`import-image` 和 `ingest-image` 是同一个命令，适合处理手机微信截图或手动保存的电脑截图；它会逐张 OCR、逐张入库，并复用 `capture/watch` 的信号识别和去重逻辑，但不会删除你传入的原始图片。传入目录时，它只导入这一层目录里的常见图片文件（png/jpg/jpeg/heic/tif/tiff），并按文件名的自然数字顺序处理，所以 `IMG_2` 会排在 `IMG_10` 前面；如果路径不存在、直接传了非图片文件，或目录里没有可导入图片，命令会明确提示，而不是安静退出或抛出难懂的 OCR 错误。命令行会每张图回显一行 `contact=... person=... signals=... image=...`，方便确认截图是否被正确归到联系人档案里；一次导入多张图时，末尾还会显示 `summary images=... inserted=... duplicate=... image_attached=...` 汇总。

## WorkBuddy 后台采集服务（macOS）

在已安装项目虚拟环境的源码目录中，运行 `bash agent/workbuddy/install-watch.sh` 可添加用户级 `wechat-watch` 技能。安装只查询状态，不启动采集、不修改登录项、不覆盖已有技能。技能使用安装时绑定的项目及资料库，优先选用登录项的主库，未配置登录项时用当前默认库。直接检查可用 `bash "$HOME/.workbuddy/skills/wechat-watch/scripts/run.sh" watch_status`。

在 WorkBuddy 中指定“用 wechat-watch 查看微信后台采集状态”“暂停微信采集两小时”或“每天 9 点至 21 点，每隔 10 秒采集，识别后不留原图”。本地技能与市场版海纳专家的独立运行时可能使用不同资料库，请勿同时启动两个采集程序。安装此技能不会升级市场包。要移除本地技能，先停止服务并按需关闭登录自启，再从 WorkBuddy 移除 `wechat-watch` 技能。移除技能不删除资料库。

连接器版专家可通过新版 `./start.sh mcp` 使用以下工具。仅可控制启动 MCP 时选定的资料库。写入工具需用户明确授权，传入 `confirmed=true` 和工具名用空格替代下划线后的 `confirmation_text`。

| 工具 | 行为 |
| --- | --- |
| `watch_status` | 查询运行状态、自动登录设置、本次统计和当天已归属片段与不同会话标签数，不返回聊天内容 |
| `watch_config` | 设置间隔 `interval_seconds`（3–86400）、保留原图 `keep_images`、原图保留天数 `retention_days`（默认 7，0 关闭定期清理）、每日本地时段 `hours`（如 `21:00-09:00`，全天为 `all`）。保存后跨登录生效，不启动服务 |
| `watch_start` | 独立运行，重复请求不会创建第二个进程，保留已有暂停和时段 |
| `watch_pause` | 可选 `minutes`（1–10080），省略则暂停至显式恢复，暂停跨登录有效 |
| `watch_resume` | 解除暂停，仍遵守时段，已停止的服务需要另行启动 |
| `watch_stop` | 仅停止本次服务。若返回 stopping，请再查状态。手动 watch 和登录配置不变 |

运行期间可通过菜单栏暂停、恢复或停止。菜单助手依赖 Swift 和图形桌面，若不可用请用上述工具。服务每约 3 秒检查前台应用，只有微信位于前台且在允许时段内才会截取窗口。连续相同窗口的相同图片字节跳过 OCR。切换窗口或在 OCR 期间暂停会丢弃该帧，已进入写入事务的记录仍可能保存。定时检查可能漏掉短暂画面，计数不等于消息数或好友数。采集记录只供查阅，不更新真实互动时间。

## macOS 登录自启

默认关闭。运行以下命令可为当前 macOS 用户管理一个登录项，独立安装版可将 `./start.sh` 换成 `wsa`。

```bash
./start.sh autostart enable    # 下次登录图形桌面后开始，本次不启动
./start.sh autostart status    # 查看登录项、资料库、截图目录及加载状态
./start.sh status              # 查看当前库的 watch 进程和最近日志
./start.sh stop-watch          # 只停止当前采集，下次登录仍可启动
./start.sh autostart disable   # 取消自启并卸载登录任务，保留手动启动的任务
```

登录项使用启用时的 Python 环境、源码或安装目录和资料库绝对路径。每个用户只能配置一个自启库。更换路径或资料库前，先用原配置关闭自启，再重新启用。同一个库只能运行一个新版 `watch`。退出 WorkBuddy 不会停止登录任务。

登录任务与 WorkBuddy 共用后台服务，未单独设置时沿用 `watch-interval`（默认 10 秒）。当前微信窗口可能包括左栏预览和输入框。默认只保存识别文字，临时截图处理后清理。明确启用原图后，保存在数据库旁的 `captures/`，此任务不使用全局截图目录配置。识别文字写入本地资料库，日志写入同目录的 `watch.log`。请确保所选目录适合存放私人内容。

登录项保存在 `~/Library/LaunchAgents/com.harrylabsj.wechat-social-assistant.watch.plist`。如 macOS 提示，请检查“系统设置”中的登录项与屏幕录制权限。任务加载不代表已成功截图，登录后请用 `status` 核对最近采集结果。

## 显式 watch 模式

如果你希望它在一段时间内自动记录当前前台微信窗口：

```bash
python3 -m wsa.cli watch
```

这会按 `watch-interval` 保存的间隔检查一次前台应用，默认是 10 秒。只有当前台应用名是 `WeChat` 或 `微信` 时才截图、OCR、入库。前台运行时按 `Ctrl-C` 停止；也可以临时用 `--interval 30` 覆盖本次运行。

如果 `watch` 在后台运行，可以先预览将要停止的进程，再停止：

```bash
python3 -m wsa.cli stop-watch --dry-run
python3 -m wsa.cli stop-watch
```

`stop` 是同一个命令的短别名：

```bash
python3 -m wsa.cli stop
```

新版采集任务持有资料库专属的进程锁。停止命令只处理能确认属于当前库的任务，不会停止归属不明的旧进程。同一库有多个任务时，先执行 `stop-watch --dry-run` 查看进程号，再用 `stop-watch --pid 进程号` 选择一个。旧版未指定数据库的任务可在原终端按 Ctrl-C 停止。

`watch` 默认使用前台窗口捕获和 `--crop-preset none`，避免后台任务截取其它应用或重复套用整屏裁剪。只有需要兼容旧的整屏工作流时才显式传：

```bash
python3 -m wsa.cli watch --interval 60 --mode screen --crop-preset none
```

如果你的微信窗口位置和大小固定，也可以手动指定裁剪区域：

```bash
python3 -m wsa.cli watch --interval 60 --mode screen --crop 540,70,2460,1770
```

调试日志会写到数据库同目录的 `watch.log`。默认是：

```text
data/watch.log
```

每次成功截图入库时，`watch.log` 的 `capture` 行会带上 `inserted`/`duplicate`、联系人、中文信号和图片路径；如果是重复 OCR，日志里也会显示 `duplicate_image_removed=...`，便于暂停后判断这段时间到底新增了什么。

暂停 `watch` 后，可以直接生成状态摘要、联系人档案和跟进建议；摘要里会显示自动截图是“运行中”还是“未运行”：

```bash
python3 -m wsa.cli analyze
```

如果要重新开始一轮干净采集，可以先预览会清空多少数据，再显式确认清空数据库记录和截图文件：

```bash
python3 -m wsa.cli reset --dry-run
python3 -m wsa.cli reset --yes
```

`reset` 只清空**这个数据库自己拥有的**数据：SQLite 关系记忆，以及该库 `captures` 表引用、标记为 WSA 管理（`image_managed`）、且没有被其他记录引用的截图。它按记录删除，不按目录删除 —— 用户手工导入的图片、其他数据库的截图、目录里没有任何记录引用的孤儿文件都会保留，`watch.log` 和其他非图片文件同样不动。

`--dry-run` 和实际执行都会打印生效的数据库路径、截图目录和前几个将被删除的文件，确认前请核对目录是否是你预期的那个：

```text
dry-run: people=12 captures=63 ... screenshots=63
db: /Users/you/Library/Application Support/wechat-social-assistant/data/social.db
captures dir: /Users/you/Library/Application Support/wechat-social-assistant/data/captures
  screenshot: .../wechat-20260526-222119.png
```

连续处于非微信前台时，`watch` 会自动降低重复 skip 日志频率。默认每 30 次重复状态写一次心跳；如果想调得更密或更安静：

```bash
python3 -m wsa.cli watch --interval 60 --mode screen --quiet-skip-every 10
python3 -m wsa.cli watch --interval 60 --mode screen --quiet-skip-every 120
```

如果日志里出现 `app=unknown`，说明当前运行环境拿不到 macOS 前台应用名。在 Codex 沙箱里启动时可能会这样；从普通终端启动，或让 Codex 以授权方式启动 watch，通常可以拿到前台应用名。

## 数据位置

默认数据库：

```text
data/social.db
```

截图默认保存在配置解析出的 WSA capture 目录；macOS 本地 checkout 优先使用 iCloud Drive，
无法使用 iCloud 时回退到：

```text
data/captures/
```

用 `python3 -m wsa.cli captures-dir`（或 `./start.sh captures-dir`）查看实际路径。`data/settings.json`
只保存 watch 间隔和显式截图目录，不保存截图内容；已有截图不会因为切换配置被自动移动。

## 建议使用方式

- 先对几个重要联系人用 `capture --contact NAME --mode window`。
- 每天或每周运行 `analyze` 生成联系人档案和跟进计划。
- 如果想单独生成跟进建议，可以运行 `suggest --min-score 45`。
- 只把 AI 生成内容当草稿，自己判断是否发送。

## 隐私边界

这个 MVP 的设计原则是“只看你明确展示给它的内容”。不要用它记录与你无关、未经授权的对话，也不要把自动化结果用于批量打扰别人。
