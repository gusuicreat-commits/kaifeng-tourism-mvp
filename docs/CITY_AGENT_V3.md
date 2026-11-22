# 小汴梁 V3 实施与验收

> **旧版文档（2026-11-22 旧版已下线）**：本文描述已删除的 `backend/` 与旧前端，仅作历史参考；当前架构见 `server/README.md` 与 `docs/rewrite/PLAN.md`。

## A13 景区参考资料查询（2026-10-28，本地候选）

地点文字问答用 `facts.gaps` 检查当天营业规则和来源，不再递归要求地点坐标齐全；规划/导航的 ready 判断保持原规则。看点同样检查公开可见性及来源，按 sort_order 和 ID 排序取前五项。回复标注参考资料、未现场核验；没有价格时明确缺失，不用模型补价。演出分支保持原行为。

V2 对明确地点引用的普通问句使用 reference；V3 无模型回退也读取这个带引用的 purpose，避免因为纯文本 purpose 为 trip 而阻断本地查询。有模型路径仍只使用经过校验的语义 action，未改提示词或契约。回归入口为 `test_city_assistant.py` 及 `test_city_agent.py`，覆盖无坐标、时段边界、价格缺失、来源不可用、私有/旧地点、看点排序和 V3 无正式路线时查询；V3 的“模型可用”用例使用替身，不是真实模型请求。

旧断言两处按新文案更新：餐厅有效规则由“营业时段”改为“现在在开放时段内”；规则过期由“缺少当前有效”改为 needs_data 及明确暂无资料。讲稿回放断言未修改。后端全量 2976 passed / 9 skipped，专项 103 passed；尚未合并到 main 或加载运行服务。

离线复验命令：`.venv/bin/python -m pytest backend/tests -q -p no:cacheprovider`；前端本地 `vue-tsc --noEmit`、`vite build --configLoader runner`；Playwright 六组配置 `agent / 默认 / services / reference / weather / multi-day`。浏览器共 136 passed / 1 skipped（真实 SDK）；扩展后的素材篮连续闭环用例再以 `--grep 'basket planning uses' --repeat-each 10` 运行，10 passed。原 worktree 输出目录受限，构建及浏览器在 `/tmp` 的源码隔离副本执行，使用同一份源码与共享已安装依赖，未联网安装依赖。到达状态通过测试服务器独有的 `/api/e2e/clock` 及状态 API 准备；该时钟接口不属于生产应用入口。

> 本页保留V3各轮实现与验收。2026-10-23主版本已合并地点搜索和参考问路；总体状态及未通过项见 [PROJECT_STATUS](PROJECT_STATUS.md)，最新主版本记录见 [MAIN_REFERENCE_MERGE_ACCEPTANCE](MAIN_REFERENCE_MERGE_ACCEPTANCE.md)。下文各日期的测试数、BLOCKED或待接通项仅适用于对应轮次。

2026-10-21。依据用户提供的 [V3 设计稿](reference/ASSISTANT_V3_DESIGN.md)，在 V2 上增量实现。**V3.4已在隔离合成数据中完成一次真实Kimi有限ReAct与显式确认闭环；真实开封业务与游客效果尚未验收。**

V3.3 已补充限流诊断、真实执行来源和受控请求预算；本轮重跑后端 390 项、浏览器 4 项通过。真实 Kimi 返回组织级 `max RPM: 3`，4 次请求后停止，最终 **BLOCKED**；详见 [V3.3 真实联调验收](archive/stages-20261020-23/AGENT_V3_LIVE_ACCEPTANCE.md)。下文 V3 的 374 项及 9 次在线请求为历史基线。

2026-10-22最新结果：共享进程内请求调度已接入，游客默认45秒、独立低频验收240秒；11次真实请求均HTTP200，主场景PASS，对照因工具预算停止。详见 [V3.4调度与真实验收](AGENT_V3_RATE_LIMIT_AND_LIVE_ACCEPTANCE.md)。下文旧轮次的BLOCKED、374/390项及9/4次请求均为历史记录。

2026-10-22 对话规划修复：城市聊天现统一经过后端需求理解，`Understanding` 新增带原文依据的可选 `planning` 字段，路由增加 `planning` 分支；前端语句匹配入口已移除。LLM 提取旅行城市、日期、时段等条件，服务端验证和合并后交给原 exploration workflow，确认仍使用原接口。相关后端 98 项、浏览器 24 项（分批）及生产构建通过；固定测试句的一次真实 Kimi 解析与临时库保存闭环通过。详细变更、首次失败和验证边界见[交互修复记录](archive/stages-20261020-23/FRONTEND_TASK_SIMPLIFICATION.md#统一需求理解与规划衔接替代前端语句匹配修复)。下述未升级运行服务的描述属于旧轮次记录。

2026-10-23 连续对话修复：新增只读 `conversation` 分支，最近对话与已合并条件进入模型上下文，区分用户缺项与产品缺资料；首次理解可在45秒内等待本地调用许可，连接失败不再误报为理解失败。真实四轮合成对话通过，未提交路线；具体改动、失败记录与验证范围见[修复报告](reports/agent-conversation-repair-20261023.md)。下方 V3/V3.4 架构和运行状态是对应轮次的历史记录。

## 2026-10-27 A10.2 核对层降级

`understand.parse` 在原归一化后按 actions、constraints、corrections 及各 typed branch 独立解析，规划与服务字段逐条校验；未知枚举不补默认值。酒店字段仍挪回 `service_query`，重复项在容量检查前精确去重，真超限整轮追问，不截断硬条件。空聊天移除，过长聊天只保留上限内的完整句子；没有完整句子时移除聊天分支。`continue` 携带条件按 update 处理，原 continue 授权门保持。

所有丢弃写入 `interpretation.dropped`（path、category=A/B/C、reason，可含 quote），旧 `dropped_fields` 保持兼容；服务端统一在终态回复点名未覆盖的原话，额外字段、重复索引和聊天噪声只留元数据。规划同字段先核对证据，再将仍有效的不同值列为澄清问题；其余有效字段可保存，澄清前不计算新路线。状态操作的重复索引可归并，独立只读查询与聊天可并存；另有写入时保留查询并追问先做哪项。

Provider 只恢复唯一完整 JSON 对象的代码围栏或说明文字；多个对象、残缺、截断、原生 tool_calls、错包及预算停止边界保持。输出格式错误单独归因。演出日期解析异常返回该查询的日期追问。契约字段与提示词未改；回放见 `backend/tests/test_agent_output_tolerance.py`，覆盖真实走样形状与拒绝反例，真实模型、外部服务、浏览器和现场未在本轮验收。

## 2026-10-27 D4 途中修改

`state_request.operation` 增加 `delay / extend / rest / skip_replan`，共用原话 `quote`、分钟数 `minutes` 和目标名称；`next_stop=true` 表示明确指向下一站，服务端按当前进度解析，不替游客选地点。时长按中文数词、小时/分钟/刻钟语法核对；缺时长统一追问，不默认。延误按服务端当前时刻重排已确认位置之后的剩余行程，不重复累加已经过去的延误；多待保留当前站原剩余时长再延长，休息固定在当前位置/正在进行活动之后，不推断座椅设施。

四类均走原引擎预览与显式确认，新 `ReplanRequest.skipped_goal_ids` 仅允许一项今天剩余目标，确认新路线时才记录跳过；必去项先提示影响。已完成历史保持，未明确跳过的必去/固定场次仍受原保护。预览回显时间变化、未排入项及结束时刻，赶不上演出时提示查下一场或明确放弃，不自动换场。契约见 [Agent](contracts/city-agent-v3.schema.json)、[引擎](contracts/city-engine-v1.schema.json)；合成事实与模型替身用例见 `backend/tests/test_agent_in_trip_changes.py`，真实模型与浏览器由 Claude 验收。

## 2026-10-27 A8 理解缺口修正

`travel-intent/3.6` 新增 `MaterialChoice.priority_stated=false`；已有素材只有本轮明确声明优先级才提议改变，3.1–3.5 回放按 false 读取，新加入项仍沿用模型 priority。候补与正式路线修改继续走原确认门。模型字段说明补齐 pace/objective、预算分单位与每人口径、泛指餐饮 target=null 以及出发前素材取舍；A7 保留原句不变。

否定门以动词后的程度补语区分“不要排得太满”和停止操作；near=true 缺少动作 quote/本轮位置证据时降为 false 并记录 dropped。泛指餐饮直接列有供应证据的清单；每人预算先解释且不保存，总预算仍核对金额。起终点精确匹配失败后仅对门口、门前、大门口、大门、正门、入口做一次去后缀唯一匹配，并回显归一结果；对面、旁边、附近及方向入口不回退。长输入最后裁剪可选旅行服务能力介绍，保留本轮原文与权威条件以满足 12000 字符预算。仅模型替身与隔离事实验证；真实模型、外部服务及浏览器未在本轮调用。

## 2026-10-24 服务端红队加固

本轮按失败反例修复任务跨会话同编号覆盖、修改证据过弱、异常输入/约束截断、终态隐私、时段污染、否定食物、跨轮硬限制与动态时效等问题，并对常见无依据完成/实时断言增加可审计回复门。专用54项、全后端679项、最终浏览器7项通过；无新增真实模型或高德请求，不能当作语言质量和模型攻击成功率验收。详见[完整根因与回测](AI_REDTEAM_20261024.md)。

`task_id`现在由服务端独立生成，`request_id`保留为原会话幂等键；不要假设两者相等。留存关闭时当前step交付回复后清除终态原文及回答副本，后续GET使用`history_not_retained`占位，正式状态仍从原接口读取。`result.response_guard`仅在确定性回复门替换无依据断言时返回；不代表通用事实校验器。输入DTO不变，原工具、确认和事务门继续有效。

## 阶段状态

| 阶段 | 本次结果 |
| --- | --- |
| 0：审计与基线 | 已完成；原后端 331 项通过；复用 Kimi、V2 Context、M7、城市事实与 CP-SAT 引擎 |
| 1：V3.1 理解 | 已实现多意图、硬/软/可放弃/未知约束、局部纠正、补问及跨轮续接；可单独调用理解接口 |
| 2：有限 ReAct | 已实现动态行动选择、白名单、前置条件、预算、重复停止、有限修正、取消及版本检查；合成/替身测试通过 |
| 3：餐饮＋演出＋交通 | 已接通有供应证据的餐饮搜索、演出查询、方向交通核验、完整规划预览及差异比较；仅合成资料验收 |
| 4：必要前端接入 | 已接城市助手入口、阶段状态、问题、候选、差异、确认与取消；返回现有行程页读取同一正式状态。没有重构 JourneyPage、地图或视觉体系 |
| 5：真实业务/用户 | 未完成；需要核验后的开封商家、供应、场次、道路及交通资料，现场走查与独立游客样本 |

当前 8017 服务没有重启，`frontend/dist` 没有替换；新界面构建在独立测试目录，浏览器使用 8021 临时服务和临时合成库。因此“测试界面能运行”不能解释为“用户当前 8017 已升级”。期间检测到 `App.vue` 和 `journey.css` 的并行修改，保留原样；没有用备份覆盖它们。

## 2026-10-26 A3 对话素材篮确认

`planning.choices` 中尚未入篮的名称先调用 `facts.place_by_name`，能唯一确定规范地点时直接采用；否则匹配地点、Food 的名称/别名，无精确匹配时地点可按唯一短名匹配。仍有歧义时返回 `basket_choices`，最多3项，查不到不补造事实。前端显示名称、已知地址及选择按钮，游客选定后仍需确认加入。菜品提案的 `kind='food'`，由现有引擎按供应关系选择用餐地点。

A8b 仅放宽已有素材的候补或明确优先级变更：choice 的全名/事实别名不在 quote 时，对 quote 与篮中每项名称、别名扫描两字连续窗口（等价于公共子串长度至少 2），按素材项目计数；唯一命中以篮中全名提案，多项命中返回全部候选（素材篮最多40项），零命中仍丢弃为 `choice_not_in_quote`。原话必须来自本轮，问句等证据门保持；新增地点不使用此回退。`interpretation.short_name_matches` 记录 `common_substring` 和素材 key。篮中歧义卡携带 `operation` 与 `priority_stated`，前端选定后保留候补操作及未明确变更的原优先级，再等待确认；资料中新对象歧义仍最多3项。Action.kind 的 cancel 只取消待确认修改/方案，地点“不去了/算了”用 `planning.choices(status=standby)`。回归入口为 `test_planning_understanding.py` 的 `short_name` 用例、`test_agent_prompt_schema.py` 和 `test_agent_context_budget.py`；均用隔离数据/模型替身，真实模型与浏览器由 Claude 验收。

A3-fix2 按证据范围核对优先级/状态：从 choice.quote 去掉对象名、别名及素材篮名称后没有表态文字，或整个 quote 被同轮 planning field.quote 包含时，已有素材视为回显，不提案、不阻断日期时间规划；新素材只提议以 `want/pending` 加入。有表态文字且原话核对通过时采用模型 priority/status，仍由确认卡决定是否生效。提示词要求 choices.quote 包含意愿、优先级或不去的整段原话；没有增加语义关键词表。

任务结果的 `basket_proposal={items:[{operation,kind,object_id,name,priority,quote}],basket_version}` 是待确认意向，`operation` 为 `put` 或 `standby`。模型输出 state_request.skip 时，在严格状态名称核对之前，先匹配素材篮名称/事实名/别名；目标唯一且不在已确认正式路线中、quote 含该对象名称的至少两字连续片段时，转为候补提案并保留原优先级；多项匹配则列名澄清。正式路线目标仍走原 grounded_state 与跳过预览/确认流程，不放宽名称核对。A3-fix3 将事实名称/别名读取统一为安全函数，Vendor 取关联 Place 的名称/别名，关联缺失时保留篮中名称。已有项的优先级变更也可与日期时间同行：先保存条件，确认卡显示可编辑的优先级，确认后接着规划；改回原优先级也使用游客确认值继续。无证据回显和无变化的 choice 不提案。

A3-fix3 提示词明确 `must` 为游客明确表示非去不可、`want` 为一般想去及默认、`optional` 为有空/顺路再去，没有明确表态用 `want`；没有增加语义关键词表。同步修正模型替身中一般“想去/想吃”的人造优先级，真实模型历史原始回复保留。规划说明压缩重复表达，最长输入仍遵守原 12000 字符预算。

后端只在原旅行、素材篮、条件及服务版本守卫下保存日期时间等规划条件，不在待确认阶段求解或写入素材篮。`CityAgentChat` 显示 `aria-label="待确认的素材篮变更"`，游客确认后通过 `basketApi.change(source='assistant')` 顺序提交，每项携带最新返回版本；起始版本或写入冲突时停止、刷新，不覆盖并发变更，若前几项已写入则明确告知。全部写入后 `loadBasket + planningRevision++ + showPlanning=true`，`BasketPlanning` 从保存条件接着出预览，正式行程仍通过原确认方案接口提交。“不用了”不写素材篮。

A3-fix3 合成验证：`.venv/bin/python -m pytest backend/tests -q -p no:cacheprovider` 为 2031 passed / 9 skipped；四份契约 `--check`、`npx vue-tsc --noEmit`、`npx vite build --configLoader runner` 通过（默认构建尝试写入只读共享 node_modules 的临时目录而失败）。新增回归覆盖 Vendor/Food/Place 的部分名称、全称与别名候补（planning/state 两种模型输出）、Vendor 缺关联地点的安全降级、三档优先级提示词、已有优先级变更与日期时间同行、仅变更、确认时改回原值并继续预览。原有顺带提及、歧义、正式路线核对及最长输入预算回归通过；模型历史回放中只有地名的 quote 仍预期为 `want`。未调用真实模型、外部 Provider 或修改正式资料库，浏览器 e2e 与真实模型隐藏说法由 Claude 验收。

## 实际架构

保留单个助手，不新增 Agent 框架、向量库或长期记忆。

1. `city.agent.understand` 把当前文本解析为 `travel-intent/3.2`。每个动作和约束有原文 `quote`；同轮可有多个有界子请求，服务端逐项校验引用、时间、步行秒数。明确的规则约束不能被模型删除或降级。
2. 复用 `city.assistant.context`，从正式城市状态、路线、进度、位置、待确认事项及事实快照构造上下文。聊天只能提供指代和未确认意愿。
3. 路由到 `direct`、`workflow`、`clarify`、`react`、专用只读分支或 `compound`。路由根据是否需要探索决定，不根据句子长短。
4. `city.agent.service` 逐步执行。真实模型通过受限 JSON 选择下一行动，服务端按当前观察结果列出 `eligible_actions`，再次验证参数和前置条件。工具内容不能授权或提交。
5. `toolbelt` 复用事实、交通与规划服务。所有完整方案仍由同一 OR-Tools 求解器和独立校验器核验；Agent 工具表中没有正式提交工具。
6. 游客确认调用 V2 `/assistant/confirm`，复用版本、事实指纹、时效、属主、独立校验及事务提交。

没有验证供应商原生 function calling；当前使用已真实联调的 JSON 输出协议，Pydantic 校验后由服务端选择工具。不是模型直接执行函数或 SQL。

## V3.1 理解与执行适配

结构化输出包括动作数组、约束数组、纠正及不明确事项。约束涵盖菜品、保留演出、步行秒数、返程截止、用餐时刻、游览时刻、优化偏好和节奏。未明确的“晚上别太晚”不会被转成具体时间；“四点，算了还是五点”只保留最终时刻。局部反悔不会删除此前无关的硬约束。

同一句中的查询和修改分别处理：查询结果放在 `answers`，修改仍统一生成候选，不能独立提交互相冲突的修改。不能解析或不能可靠消歧的活动，返回澄清；首版不承诺任意开放式语言都能精确落地。

2026-10-24 R4：查询动作使用独立证据门，服务字段须位于有效当前查询中；礼貌查询不复用修改问句限制。正式修改与确认接口保持，离线查询也应用查询门。见[证据分层](AGENT_ARTICLE_REVIEW_MAPPING_20261024.md#r4查询与需求更新证据分层)。

2026-10-24 R3：`requirement_context`提供统一只读条件投影，模型理解和规划提案共用有效规划字段；显式null保留，缺省字段继承原状态。规划旧回执与页面恢复共用读取器，服务缺项由当前条件重算；`state_versions`标注本旅行各域版本，已选候选仅以意向名称进入上下文。原字段白名单、历史开关、旅行隔离和12000字符总预算保持。细节与图见[审查映射](AGENT_ARTICLE_REVIEW_MAPPING_20261024.md#r3统一条件读取实施)。

2026-10-24 R2：`conversation`、只读查询、旅行服务候选和一个规划提案可在同一轮输出，服务端以 `compound.items` 返回每个子请求的状态。查询候选只写服务工作区，规划仍返回预览/提案，正式路线确认接口不变；非法子请求不会触发其他分支的Provider调用。

待澄清意愿复用 `city_proposals`，操作名为 `assistant_v3_intent`，15 分钟失效。后续回答会合并到同旅行、同版本且有效的意愿。V2 和城市状态确认入口都拒绝把此类意愿直接当作正式修改提交。普通只读查询不会覆盖这些意愿。

V2 接口继续保留，新能力通过 `/agent` 显式启用。无模型时语言理解走有限规则，复杂任务执行器使用确定性降级；此时即使路由名为 `react`，也不能把其结果当作真实模型动态选择的证据。

## 有限探索与工具

开放行动只有：

- `search_dining`：查询服务端许可、有效的餐饮地点、营业规则、商家及菜品供应证据；不能根据店名推断菜单。
- `query_shows`：读取当前旅行相关场次，核对日期、开始/结束及有效性。
- `verify_travel`：核对当前手动位置到餐饮、餐饮到下一保护演出的方向交通、用餐时段、入场截止与步行限制。
- `preview_plan`：调用现有首次/剩余行程引擎，完整核对所有目标、后续演出与返程，再展示差异。
- `finish` / `clarify`：停止探索或要求用户取舍。

每一步只把当前合法行动交给模型。没有有效商家不能选该商家核交通；没有演出资料不能验证衔接；没有匹配的交通核验不能生成餐饮候选预览。模型提前请求预览会被拒绝，最多一次参数修正，随后停止。

只有明确为软偏好或可放弃的菜品要求可以放宽搜索；硬要求不能放宽。额外搜索仍消耗行动预算，预算不足时返回未完成，不伪装成功。当前餐饮工具优先处理一次待调整用餐，多次用餐要求先消歧。

交通核验只证明“当前地点—餐饮—下一保护演出”的局部衔接；最终 `preview_plan` 再检查全程，包括其他必选目标和返程。现有用餐时间窗不会因为选商家而丢失。默认用餐 2700 秒、演出缓冲及确认缓冲均为规划参数，不是现场排队或实测保证。

明确的硬步行上限新增为引擎 `Requirements.max_walking_seconds`，表示本次规划区间全部步行段的保守秒数之和；求解器约束及确认时独立校验均覆盖。它不是单段上限，也不修改已执行历史。如果游客表达的上限范围不清，应先澄清。软步行限制只影响偏好，结果不保证满足该数值。

## 预算、取消、版本与隐私

默认单任务最多 4 个工具行动、6 次模型请求、45 秒总墙钟时间、1 次参数修正。理解生成上限 1400 token，行动选择每次上限 200 token；每次注入不超过 12000 字符，单次网络超时不超过 12 秒。模型 401/429、网络故障、关键资料缺失和硬冲突不会自动重试。价格缺少已核对快照时不估算人民币费用，记录供应商返回的 token 用量，费用为 `null`。

任务采用 start / step / get / cancel，无后台工作流。每次 step 执行一步，之前及之后重新检查会话、旅行版本、路线版本和事实指纹；同一任务只允许一个步骤运行。页面改变状态、数据修订或时间预算到期后停止。取消后不发起后续工具；计算中晚返回的候选会被消费，不能确认。已发出的模型请求无法保证撤销供应商计费。

临时探索仅保存在当前进程内存，15 分钟后不可恢复，最多 128 份任务、每会话最多 3 份运行任务。重启或切换到另一进程后返回任务不可用，不假称具备跨进程恢复；正式城市状态不受影响。当前部署是单进程适配，分布式部署前须实现共享任务租约/取消与恢复语义。

启用留存时，复用 M7 消息及 `city_receipts` 保存最小审计：工具名、参数摘要、结果状态、来源 ID、停止原因、耗时及 token 用量；不保存模型完整内部推理。导出覆盖这些回执和待确认意愿。关闭留存清除任务、意愿、候选及派生回执内容；关闭时的新任务只保留执行必要的临时数据，完成后清除输入、结构化意愿和观察。会话删除和 TTL 清理同时清理任务。没有新增长期画像或连续 GPS。

## API 与前端

前缀：`/api/city/v1/trips/{trip_id}/agent`。沿用 M7 cookie、同源边界和对象授权。

| 方法/路径 | 契约 |
| --- | --- |
| POST `/understand` | `StartTask`；独立理解、路由与补问，不保存旅行修改 |
| POST `/tasks` | `StartTask`；检查 `expected_version`、`expected_route_version`，创建幂等临时任务 |
| GET `/tasks/{task_id}` | 当前步骤、模式、阶段、受控审计及结果 |
| POST `/tasks/{task_id}/step` | `AdvanceTask`：`request_id` 和 `expected_step`；一步推进，重复请求不会重复工具 |
| POST `/tasks/{task_id}/cancel` | 停止当前任务并使其未提交候选不可确认 |

正式修改继续使用 `/assistant/confirm`，没有自然语言自动确认接口。机器契约见 [city-agent-v3.schema.json](contracts/city-agent-v3.schema.json)。

前端新增 `CityAgentChat.vue` 与 `cityAgentApi.ts`，在 `/assistant?city_trip=...` 或已有当前旅行的 `/assistant?context=trip` 接入。确认后读取服务端最新状态并更新现有 `journey.trip`，返回行程页再读取最新版本。旧 `/assistant` 单景区入口继续可用。未把城市地图改造为全程核验导航，也没有新增虚构路线几何。

## 验收与效果边界

最终后端全量：**374 passed**，其中本次新增 **43** 项；现有 Starlette TestClient/httpx 弃用警告仍存在。覆盖多意图、纠正、指代歧义、澄清续接、查询＋修改、步行约束、时间窗、预算、循环、不同合法查询顺序、取消与晚候选、版本/事实变化、权限、CSRF、幂等、关闭留存、导出与删除，以及供应商异常。

TypeScript 检查及独立目录 Vite 构建通过。4 项浏览器用例使用真实 HTTP、Chrome、临时合成库：完整预览→确认→返回现有行程页、放弃候选、模糊时间澄清、缺供应资料；检查确认前正式状态不变及 375px 无横向溢出。截图 [合成候选手机页](screenshots/agent-v3-synthetic-preview-mobile.png) 已目视检查。本机未安装 `agent-browser` CLI，浏览器验证使用项目已有 Playwright；没有为此安装新依赖。

80 条语料是开发期构造的口语回归用例，不是真实游客日志或独立人工标注。当前字段覆盖检查 A=20/80、B=80/80；B 路由符合预期 80/80。C 复用 B 的理解，不另造一个理解准确率。对一个相同合成搜索任务，A 停在意愿、B 固定流程要求明确商家、C 确定性降级执行器产生候选。这些只是回归和功能对照，不证明 ReAct 的普遍收益。

真实 Kimi 联调在合成情境中完成 9 次网络请求，7 次取得可解析输出及用量；3 条独立理解样例通过原文/Schema 校验。完整任务遇到提前预览（被拦截）及 HTTP 429，因此报告明确为 **failed / partial**。根据该发现补充了逐步合法行动枚举及回归测试；最终源码尚未完成真实模型全链复验。没有自动无限重试，也没有把后续确定性降级成功记作在线 Agent 成功。

在线证据保留为 [首次联调](reports/agent-v3-live-attempt1-20261021.json)、[后续联调](reports/agent-v3-live-20261021.json)；离线报告为 [80 条回归与任务对照](reports/agent-v3-offline-20261021.json)。来源缺失、工具失败等任务不能用合成结果评价成真实业务成功。

## 运行与复验

```bash
cd /Users/mac/Desktop/大挑/kaifeng-tourism-mvp
.venv/bin/pytest -q
.venv/bin/python scripts/export_agent_contracts.py --check
.venv/bin/python scripts/export_engine_contracts.py --check
.venv/bin/python scripts/export_city_assistant_contracts.py --check
.venv/bin/python scripts/evaluate_agent_v3.py --output docs/reports/agent-v3-offline-20261021.json

# 独立目录构建，不替换当前 frontend/dist
cd frontend
./node_modules/.bin/vue-tsc --noEmit
./node_modules/.bin/vite build --outDir ../.test-results/agent-v3-dist
./node_modules/.bin/playwright test -c playwright.agent.config.ts
```

模型联调必须显式启用，会产生供应商调用：

```bash
cd /Users/mac/Desktop/大挑/kaifeng-tourism-mvp
.venv/bin/python scripts/evaluate_agent_v3.py --live --request-cap 12 \
  --output docs/reports/agent-v3-live-new-run.json
```

脚本默认禁用真实 Key，`--live` 仅发送合成资料并限制调用；不输出密钥，不导入运行库。当前 429 问题须在可用配额/限流条件下复验，不声称已经解决。

## 后续验收项

1. 在供应商允许的请求频率下完成最终源码的真实 Kimi 全链、多轮和故障复验，记录成功率、停止原因、时间和 token；现有 45 秒配置不是最优参数结论。
2. 增加独立人工标注及游客表达，使用相同任务、事实、硬目标比较 A/B/C；理解、工具选择和任务完成分开计分。当前没有完整三组真实样本实验或显著性结论。
3. 导入并核验一条有限真实城市链，验证菜单供应、演出日期/时长、营业、出入口、道路和交通；进行实走及用户体验测试。
4. 完成地图对正式城市路线的展示适配。现在只有状态/版本同步，没有真实城市导航验收。
5. 用户前端编辑完成后按既有启动方式构建并重启运行服务；不能用恢复旧数据库的方式上线，也不能回退独立删除台账。

## 2026-10-24 R1统一语义入口

模型可用时全部合法自由文本先理解，天气/问路/往返/状态命令不再提前分流；按钮与表单仍走原确定性接口，无模型时保留有界降级。模型失败不执行关键词候选。方法映射、保留边界和验收见[文章与12项人工审查](AGENT_ARTICLE_REVIEW_MAPPING_20261024.md)。R2组合请求、R4查询证据分层等尚未因本项改动而完成。
