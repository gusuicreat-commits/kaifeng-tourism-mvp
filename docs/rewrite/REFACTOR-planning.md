# 规划链路整理（RF 系列）：每条规则只归一个模块管

2026-11-21 起。用户要求：“必须给我整理的有条理而不是越来越乱”。本系列**只整理结构、不改变行为**；验收看全量测试、浏览器用例和 RF0 基准是否逐项一致。

## 1. 为什么要做

11-20 至 11-21 两天内，用餐、门票、园区时长连续返工：S20-fix2 至 fix5、F17-fix、F17-fix2、F18。原因不是哪一个模块写错，而是同一条规则写在好几处，改了一处，另一处没跟着改。

| 规则 | 现在写在哪 | 因此出的问题 |
|---|---|---|
| 活动身份（“这是哪个活动”） | `prepare.py` 里 6 处各自拼编号字符串；`replan.py` `protect_and_rename` 按活动类型逐个比字段，认出旧活动；编号重复时再补 `@日期`（`replan.py`）；F18 在 `prepare.py` 又补了 `:日期` | S20-fix5、F18、F17 重排沿用编号，都是改了编号的组成，匹配那边没跟上 |
| 门票怎么算 | 方案费用：`costs.py` `TicketCosts`，按首次使用日开窗，精确；求解器：`scoring.py` `known_cost`，按行程第一天分组，近似 | 两边算出的票价可能不同，求解器按一个价选方案，页面显示另一个价 |
| 园区停留怎么拆 | 求解器：`solver.py` `nested_projects` 的占用 / 空等；展示：`presentation.py` `park_duration`；`park_durations.py` `park_estimate` | F17 只改了一处口径，页面显示“等候 415 分钟”；F17-fix2 两处都得改 |
| 是不是“园内就餐” | `costs.py` `is_in_park_meal`；`scoring.py`、`replan.py` 各自写“用餐且挂在园区下”；`prepare.py` 编号里带 `:in_park:` | 靠暗约定，新增园内活动时容易漏判 |
| 用餐 | `meal` 出现在 18 个文件里；候选生成在 `prepare.py`（约 170 行），匹配在 `replan.py`，校验在 `review.py`，约束在 `solver.py` / `scoring.py` | 每加一条用餐规则要动 6 至 9 个文件 |

## 2. 整理后的归属表

| 规则 | 唯一归属 | 其他模块怎么用 |
|---|---|---|
| 活动身份与编号 | `planning/identity.py`：每类活动一个编号构造函数（字符串与整理前逐字相同）；“新候选对应哪个旧活动”的逐类比较规则（`previous_match`）、`#r` 改名、`@日期` 区分；文件头列出全部 32 处编号使用者 | `prepare.py` 只调构造函数；`replan.py` 只调 `previous_activity_ids` / `distinguish_duplicate_ids` |
| 是不是园内就餐 | `planner/contract.py`：`Activity.is_in_park_meal()`，dict 行用 `is_in_park_meal_row` | `solver` / `scoring` / `costs` / `presentation` 都调它（`replan.py` 的匹配已在 `identity.py`） |
| 园区停留拆分 | 新模块 `planner/park_time.py`（`planner/` 不能导入 `planning/`，所以放在求解层）：一个纯函数，算出入园、自由游览、项目、转场、等候 | `presentation.py`、`park_durations.py` 调它；求解器的约束写法须与它一致，由一致性测试保证 |
| 门票覆盖、有效期、已持有 | `planning/costs.py` `ticket_candidates`（每个活动的门票候选只整理一次） | `planner_costs`（给求解器）和 `TicketCosts`（方案费用）都调它；两边有意不同之处写在 `scoring.known_cost` 与 `TicketCosts` 的注释里，由 `test_ticket_consistency.py` 固定金额 |
| 用餐需求与候选 | `planning/meals.py` 解析餐次授权与有效时间，`planning/meal_candidates.py` 生成候选 | `prepare.py` 调用候选生成入口，活动编号由 `planning/identity.py` 生成 |
| 用餐约束与代价 | `planner/meals.py` 统一餐窗覆盖、餐次满足、同店同菜键和重复惩罚 | `solver.py` / `review.py` 共用覆盖规则，`scoring.py` 调用重复惩罚，`presentation.py` 共用同店同菜键 |

依赖方向不变：资料（`facts`）→ 准备（`prepare`）→ 求解（`planner`，只认 `contract.py`，不碰数据库）→ 复核 → 费用 → 展示；途中重排复用同一条链路。`planner/` 不得导入 `planning/`。

## 3. 步骤

每一步一个 Codex 任务，各自一个分支；改同一文件的任务不并行。

| 步骤 | 内容 | 主要文件 | 前置 |
|---|---|---|---|
| RF0 | 基准工具：固定一组场景，用演示库资料（只读）+ 固定交通时间 + 单线程求解，输出排程、餐次、费用、未排原因、园区说明的 JSON；提供 `record` / `compare` 两个命令 | `server/tools/baseline.py`（新）、`.runtime/baseline/` | F17-fix2 合并 |
| RF1 | 活动身份统一（含途中重排） | `identity.py`（新）、`prepare.py`、`replan.py`、`multiday.py` | RF0 |
| RF2 | 园区停留单一公式 + 园内就餐显式属性 | `planner/park_time.py`（新）、`presentation.py`、`park_durations.py`、`solver.py`、`contract.py`、`costs.py` 的判断函数 | RF0；与 RF1 不同文件，可并行 |
| RF3 | 门票：求解器与方案费用的一致性测试，统一票务数据的整理 | `costs.py`、`scoring.py` | RF2（同改 `costs.py`） |
| RF4 | ✅ a580c7f：`planner/meals.py` 统一餐窗覆盖、餐次满足、同店同菜与重复惩罚（求解器与复核共用）；候选生成整块移到 `planning/meal_candidates.py`，`prepare.py` 727→566 行；基准一致 |

## 4. 每一步的验收

1. 后端全量通过；浏览器全量通过。不并行跑，以免偶发失败。
2. `baseline.py compare` 与 RF0 录的基准逐项一致：排程时刻、餐次、费用金额、未排原因、说明文字。
   - 如有差异，必须是“同分的另一种排法”：评分各层分值相同。由 Codex 在汇报里逐条说明。
   - 其他差异一律算回归。
3. 不许删除、跳过现有用例；只为“文件搬了位置”改 import 的，可以改。
4. 汇报写明这一步收拢了哪些重复：删掉了哪几处、留下的唯一位置在哪。
5. 合并后更新本文件第 2 节的“现在写在哪”，标为已完成。

## 5. 进度

| 步骤 | 状态 |
|---|---|
| RF0 | ✅ c43be63 / aca43f6：`server/tools/baseline.py`，11 个场景；基准 `~/worktrees/kaifeng-tasks/baseline/rf0-main.json`（只读），连录两次逐字节一致 |
| RF1 | ✅ 6c7be87：`planning/identity.py` 统一 8 处编号拼接和重排匹配（含 `#r`、`@日期`），并列出 32 处编号使用者；`replan.py` 减少 75 行；基准一致 |
| RF2 | ✅ 9f35e32：`planner/park_time.py` 一份公式，求解器与两处展示共用；“园内就餐”判断统一为 `Activity.is_in_park_meal` / `is_in_park_meal_row`；基准一致。已知原有差异：园内只有用餐时，求解器空等记 0，页面按游览估算（保留，RF 之后再定） |
| RF3 | ✅ 30a20cd：`costs.py` `ticket_candidates` 一处整理门票候选（直接价、已持票、有效期、覆盖园内项目），求解器与方案费用共用；两边有意不同之处写进注释，并由 `test_ticket_consistency.py` 固定金额；基准一致 |
| RF4 | 待开始 |

## 6. 整理中发现、留待决定的行为问题

本系列不改行为，以下问题只记录、不修。**11-21 用户决定**：第 1–4 行按方案费用 / 页面口径统一，**已由 F19 + F19-fix 完成（dbb8038）**；第 5 行确认为有意设计，不改。此后基准改用 `~/worktrees/kaifeng-tasks/baseline/f19-main.json`。

| 来源 | 问题 | 数字例子 |
|---|---|---|
| RF2 | 园内只有用餐时，说明仍写“未选园内项目，参考游览时长按最多 4 小时安排”，实际逛园时间被用餐占去 → F19 改为如实拆分，不改排程 | S1：清园 240 分钟含午饭 60 → 应显示“自由游览 180（含入园）+ 用餐 60” |
| RF3 | 多日票有效期：求解器从行程第一天划窗口，方案费用从首次使用日算起 → 求解器可能高估 | ¥100 三日票在第 3、4 天使用：求解器计 ¥200，方案计 ¥100 |
| RF3 | 停售后已买的票：方案认为第 2 天仍可凭票入园，求解器改按直接价 | 第 1 天买 ¥100 票后停售，第 2 天：求解器 ¥220，方案 ¥100 |
| RF3 | 联票选择：求解器优先“覆盖园内项目最多”，方案优先“更便宜” | 求解器可能选 ¥150 联票，方案选 ¥80 入园 + ¥20 演出 |
| RF3 | 硬预算排除门票类别或已预付时，求解器按 ¥0 计，方案按估价显示（这一条属于有意设计，确认即可） | 方案 ¥100，求解器 ¥0 |
