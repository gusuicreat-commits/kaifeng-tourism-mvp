# 城市安排存储与事实入口

> **旧版文档（2026-11-22 旧版已下线）**：本文描述已删除的 `backend/` 与旧前端，仅作历史参考；当前架构见 `server/README.md` 与 `docs/rewrite/PLAN.md`。

存储契约基线为2026-10-21，入口与依赖于2026-10-23复核。总范围见 [PRD](PRD.md)，存储阶段证据见 [CITY_STORAGE_ACCEPTANCE.md](archive/stages-20261020-23/CITY_STORAGE_ACCEPTANCE.md)，当前完成度见 [PROJECT_STATUS](PROJECT_STATUS.md)。

## B2.1 多天模型与兼容读取

`CityDraftV2(city-draft/2)`、`DayDraft`、`CityTripV2(city-trip/2)` 与 HTTP `CityStateV2(city-state/2)` 增加日期范围、服务端导出的 day_count、按日期生成的 day_id、每日时窗/端点/停靠/状态及过夜快照。范围为连续 1–3 天；每日前缀单独校验，活动 ID 和场次全程唯一，每日最多 24 站。`MutateCityTripV2` 使用显式 `city-state/2`，完成/跳过/位置/闭日动作带 day_id；目前只定义并拒绝写入，未实现日进度提交。

`city/versions.py` 集中分派旧无 tag 草稿/路线、旧 `city-engine/1` 及显式 V2；未知 schema 返回 `SCHEMA_UNSUPPORTED`，不退回单天。旅行列表、当前旅行、指定旅行及导出调用同一状态读取；工作区和旧规划回执保留原始缺省/null，不写回或补默认值。素材篮只读遍历各日，V2 安排引用包含 day_id/stop_id。新对象嵌入原 trip JSON，继续使用原外键级联删除、72 小时终态留存和删除台账；没有新建旁路表。

V2 创建、保存/提议/确认状态、每日进度，以及旧助手/规划写工具遇 V2 时返回 HTTP 503、`status=unavailable`、`code=MULTI_DAY_UNAVAILABLE`。当前可读取的是完整快照，未接通多天写链路。契约由原 exporter 生成到 [city-trip-v2](contracts/city-trip-v2.schema.json)，实际 V2 草稿也纳入 assistant exporter；V1 文件保持旧模型生成。验收用例位于 `test_city_architecture.py`、`test_city_state.py`、`test_city_engine_api.py`，均使用隔离合成数据。

## 可以使用的功能

游客从“行程”进入 `/city-trip` 查看旅行；结构化管理入口为 `/city-trip/manage/:id?`，也可从记忆管理打开已保存安排。同一浏览器会话内刷新恢复服务端当前版本，日期、起终点、时间、兴趣、具体活动、餐饮目标和手动进度保持同一城市行程 ID。未录入真实地点时，可以先保存日期和起止时间；缺项明确提示。

此处保存的是**需求与用户自报进度**，草稿本身不提供路线可行性承诺。未确认引擎路线时 `route_version=0`；经独立校验和用户确认后路线版本递增。城市联合求解、剩余重规划及地图/助手共享状态已有独立接线，详见 [规划引擎](PLANNING_ENGINE_V1.md)。正式交通准入与真实资料仍待验收。旧单景区问答和路线不被自动迁移或覆盖。

## 数据流与模块

```mermaid
flowchart LR
  Evidence[原始证据与人工核验] --> CLI[维护 CLI：格式/关联/版本校验]
  CLI --> Catalog[city_facts 当前值与不可变修订]
  Catalog --> Query[公开许可事实查询与缺项状态]
  Query --> UI[城市安排编辑器]
  UI --> Gate[M7 会话 / CSRF / 属主 / 幂等 / 版本]
  Gate --> Preview[重要修改：预览影响并确认]
  Preview --> State[城市需求与进度事务保存]
  Gate --> State
  State --> Memory[恢复 / 导出 / 删除与留存]
```

事实由维护入口管理，游客不能声明事实已经核验。LLM 不参与当前城市状态写入；后续自然语言只能生成类型化候选，复用确认门禁。前端不能填写属主、事实版本或路线版本。

| 实现 | 职责 |
| --- | --- |
| `backend/app/city/facts.py` | 事实契约、关联校验、版本导入、依赖与日期有效性、公开许可过滤 |
| `city/storage.py` | 增量表、会话指针、城市对象留存 |
| `city/state_schema.py`、`state.py` | 草稿、手动进度、位置锚点、候选、确认及原子提交 |
| `city/api.py` | 只读事实查询与会话私有城市接口 |
| `frontend/src/cityApi.ts`、`pages/CityTrip.vue` | 编辑、冲突提示、确认、恢复、手动记录 |
| `memory/`、`pages/Memory.vue` | 共用身份、台账、删除、导出及记录入口 |

## 事实数据格式

空模板：[city-facts.template.json](../data/templates/city-facts.template.json)。完整字段及约束以 [JSON Schema](contracts/city-facts-v1.schema.json) 为准。模板没有示例道路、店名或演出时间；测试 fixture 仅在临时库使用，不能作为真实数据包。

| `kind` | 主字段与关系 |
| --- | --- |
| `source` | `fact_id`、名称、来源类型、发布者、URL 或文件页码等 `locator`、采集时刻、可选发布时间 |
| `place` | 名称、类型、可选上级地点、地址、成对经纬度和明确坐标系 |
| `entrance` | 所属地点、入口地点、入/出方向；入口端必须是 entrance 类型 |
| `open_rule` | 地点、业务日期、营业区间、停止入场、再入园、预约和票种范围 |
| `program` | 节目身份和名称，不替代独立日期场次 |
| `show_session` | 节目、独立舞台、业务日期、开始、可选结束及停止入场时刻 |
| `food` | 菜品身份和名称，不能直接作为餐饮停留地点 |
| `vendor` | 商家身份，关联 restaurant 类型地点 |
| `supply` | 商家、菜品、支持具体供应关系的证据说明及来源 |

所有记录使用稳定 `fact_id`、从 1 开始的 `version`，记录 `source_ids`、`validation_status`、`business_status`、`is_demo`、`rights_status` 及有效期。已核验还必须提供 `verified_at`、`reviewer`、`verification_method` 和完整有效区间。非来源实体的 verified 记录必须有来源；来源不能嵌套引用。时间必须带时区，当前业务日期以 Asia/Shanghai 为准，不支持跨日营业或演出区间，应拆分。

`unverified`、缺坐标、缺结束时刻、过期、取消、演示、许可未知均可作为显式候选保存。2026-10-24 新增独立的 `planning_status`：默认 `candidate` 仍不能进入规划；有来源、非演示且非禁止使用的资料，经维护导入可标为 `reference`，允许 MVP 参考规划，但仍保持 `unverified`，不伪造核验元数据。`reference + internal_only` 可用于内部规划及明确标注参考状态的展示；`prohibited`、演示资料和缺地点坐标仍不能据此生成路线。来源字段及核验声明仍需人工真实性审查，格式校验不是自动事实查证。

参考数据的高德 `provider_estimate` 会连同规划缓冲、报价有效期进入候选；过期需重新查询。营业、供应、入口及节目场次的不确定性仍按各自证据保留，`ready` 只证明这条事实满足当前入口的可用性检查，**不证明其关联整条路线已核验或保证现场执行**。团队与既有采集资料的正式 MVP 合并方式见 [MVP 数据接入清单](MVP_DATA_INVENTORY_20261024.md)。

同一 `(kind,fact_id)` 的变更必须逐版递增；完全相同的重试不产生新修订。不可静默删除事实，撤销用新版本 `business_status=cancelled` 表达。跨实体引用、类型错误、地点归属循环、重复 ID 或版本冲突使整批拒绝，原库保持不变。当前不提供多来源冲突裁决、审核后台、营业规则继承或道路 GeoJSON 导入；原始冲突证据应继续保留在采集包，解决后再升版。

## 导入步骤

先归一化真实证据，再使用实际目标库校验，可关联库内已有事实：

```bash
cd /Users/mac/Desktop/大挑/kaifeng-tourism-mvp
.venv/bin/python scripts/import_city_facts.py /absolute/path/to/facts.json \
  --database /Users/mac/Desktop/大挑/kaifeng-tourism-mvp/data/tourism.sqlite3
```

默认 dry-run，只在内存副本完整验证，不修改所选库；不传 `--database` 则按空库验证。检查返回的 changed、unchanged、ready 和 issues，原始证据、有效日期和公开使用许可仍需人工核验。确认正式数据后显式应用：

```bash
.venv/bin/python scripts/import_city_facts.py /absolute/path/to/facts.json \
  --database /Users/mac/Desktop/大挑/kaifeng-tourism-mvp/data/tourism.sqlite3 --apply
```

应用前再次验证数据库最新版本，事务内保存当前值和修订。维护 CLI 不启动应用、不调用网络、不读取收费密钥；只授权本机维护者使用，没有游客 HTTP 导入接口。单包最多 10MB、2000 条记录。

队员采集的带日期场次使用 [show_sessions.csv](data_templates/show_sessions.csv)（UTF-8 BOM，可用 Excel 打开）。列依次为景区、节目名称、舞台、演出日期、开演、结束、停止入场、来源说明、来源链接或截图文件名、采集人、采集日期；日期用 `YYYY-MM-DD`，时刻用北京时间 `HH:MM`，停止入场可留空，其余必填。来源说明为“示例，导入时跳过”的行不会导入。景区/节目/舞台须以名称或已有别名唯一匹配同一景区内的既有实体，不自动创建节目或地点。

```bash
.venv/bin/python scripts/import_show_sessions.py /absolute/path/to/show_sessions.csv --database /absolute/path/to/catalog.sqlite3 --dry-run
# 核对无误后去掉 --dry-run，整批写入已有目标库
```

格式、日历日期、结束晚于开演、停止入场不晚于开演、采集日期不在未来、同节目同开演时刻去重均通过才原子写入；错误逐行列出，任一行错误整批不写。重复导入不新增事实/修订，已有同时间场次内容冲突须另走升版流程。来源记录保留采集人、采集日期、说明及链接/截图文件名；场次和来源均为 `reference/unverified/internal_only`，不是人工核实。不会读取 `schedule_text` 推断日期。舞台等依赖的坐标、营业和交通仍由既有引擎另行检查。

开封府英武楼、明镜湖、天庆观、梅花堂、明礼院保留原 `poi` ID、类型和全部资料，演出用途由其下独立 `stage` 记录承接；普通 POI 仍不能关联场次。子舞台用“原地点名＋演出点”作登记名，避免同名歧义影响原 POI 查找；队员仍可填写原地点名/别名，导入器只在该 POI 有唯一有效子舞台时匹配，多个子舞台则退回澄清。[场地补充包](../data/mvp/show-venues-kaifengfu.json)引用原地点来源及 [历史归档](../data/mvp/source/historical-catalog-20261020.json) 中官方节目公告的场地依据（`src_hist_program_kf_notice_*`，官网 2026-10-08 公告图片），仅登记场地，不换日生成场次、不补坐标、不改变未核验状态。重建 MVP 清单时自动包含此包；维护现有库可单独使用现有事实导入器校验，核对后显式 `--apply`，再导入队员场次：

```bash
.venv/bin/python scripts/import_city_facts.py data/mvp/show-venues-kaifengfu.json --database /absolute/path/to/catalog.sqlite3
.venv/bin/python scripts/import_show_sessions.py docs/data_templates/show_program_reference.csv --database /absolute/path/to/catalog.sqlite3 --match-reference
```

`--match-reference` 只读核对名称，不读取公告时刻，不写场次；报告区分候选行、匹配数、逐行缺字段及失败原因。按归档清单在临时库重跑，景区和舞台均有值的 181 行由 171 行匹配提高到 179 行，开封府 5 点涉及的 8 行全部匹配。剩余 CSV 第 165 行“城北枪声”（景区西侧影视街区的描述）和第 180 行“王婆说媒”（景区水浒街王婆茶馆/王婆舞台的描述）无同名舞台地点；不能仅凭相近名称把“王婆台”映射过去，须核对场地身份。其余 243 行缺景区或舞台，逐行列入 `incomplete_rows`。实际场次导入的名称关联错误也带 CSV 行号、景区、节目、舞台、出错字段和原因码，区分找不到地点、非演出场所、景区不符及重名歧义；有错仍整批拒绝。

小汴梁复用 `actions[].kind=query,purpose=shows,target_name` 查询原话点名景区/节目（含别名）的当天场次；明确钟点复用现有时间语法作为查询下限，否则以服务器当前北京时间为准，按开演排序，仅列尚未开演的记录。没有日期场次如实提示节目介绍时间仅供参考；不会替换日期，也不会修改行程。指代已排行程中“那场”仍走原有引用查询。此链路由 `backend/tests/test_show_sessions.py` 的临时库、模型替身及原引擎节目目标测试覆盖，真实场次采集和现场验收另行完成。

契约更新后重新生成：

```bash
.venv/bin/python scripts/import_city_facts.py --schema > docs/contracts/city-facts-v1.schema.json
```

## 城市状态接口与门禁

餐厅口味参考资料可用 `.venv/bin/python scripts/import_restaurant_taste.py /path/to/restaurant_taste.csv --database /path/to/target.sqlite3 --dry-run` 校验，去掉 `--dry-run` 才写入；未指定数据库时使用应用默认库。列名和顺序沿用 `data_templates/restaurant_taste.csv`，多值以顿号分隔。店名必须精确匹配唯一已有商家地点名称或别名，整批校验通过才事务写入；空格子保留旧值，相同文件重导不增加版本。

`vendor` 增加 `cuisine`、`taste_tags`、`spiciness`（none/mild/hot）、`signature_dishes`、`meal_periods`。填写人均时更新 `price_band`（单金额或区间、最多两位小数），原值和来源保留在修订表；有新资料须填写来源说明、链接或截图、采集人及非未来日期，按 `unverified + reference` 导入，不声称人工核实，不新增商家或 supply。

餐饮动作的 `dining` 条件为 `taste`（规范口味标签，多项顿号分隔）、`spicy`（none/mild/hot）、`max_fen`（每人人均上限，分）、`period`（早餐/午餐/晚餐/夜宵），`dish=true` 表示问招牌菜；语义交给模型，金额复用原话金额核对。回复回显条件，只列全部符合且资料可查询的店；缺少任一条件资料的店不列出，无结果说明筛除原因；按人均筛选时使用区间上界并优先较低人均。招牌菜仅为商家参考资料，以店内为准；能精确对应已有菜品名称/别名时可关联 food_id，但不能据此形成供应关系或代替营业、交通校验。

| 方法与路径（前缀 `/api/city/v1`） | 行为 |
| --- | --- |
| `GET /capabilities` | 当前工程能力，含参考规划的实际接线状态 |
| `GET /facts?kind=place` | 返回 permitted 及可用于 MVP 的 reference/internal_only 记录，附 ready/issues；不包含游客状态 |
| `POST /trips` | 创建部分或完整草稿，服务端分配身份 |
| `GET /trips`、`GET /trips/current`、`GET /trips/{id}` | 仅当前会话可读，恢复权威版本 |
| `PATCH /trips/{id}` | 类型化保存、手动当前位置、完成、跳过或状态转换 |
| `POST /trips/{id}/changes` | 生成 15 分钟候选，包含影响说明，不修改当前安排 |
| `POST /trips/{id}/confirm` | 重查会话、版本、事实修订、候选时效及全部业务校验，再提交 |

写请求需要 `request_id`；更新另需 `expected_version`。请求 ID 绑定会话、操作和请求体；重复返回原结果，复用为其他内容拒绝。旧版本返回 409，不能覆盖新页面。事务将状态、最小事件和幂等回执一起写入；异常回滚。重要时间、起终点变更及影响未完成锁定活动的操作须预览并确认。

`DRAFT -> ACTIVE` 表示开始记录用户实际游玩，需要基本字段及活动齐全，不表示已规划或通过事实硬约束。之后可暂停、结束或取消；终态不可恢复游玩。仅 ACTIVE 可按下一活动顺序完成或跳过；完成时间不得来自未来或越过行程范围，已执行前缀不能通过保存草稿改写。手动锚点只接受当前有效、已核验、非演示地点，默认 15 分钟新鲜度，不接受连续 GPS。

## 留存、导出、删除与迁移

复用 M7 的 HttpOnly 会话、24 小时滑动 TTL、同源写入校验、属主核验与独立删除台账。新表全部通过会话和城市行程级联删除；已结束 72 小时不可读并清理，最小操作事件 30 天清理，过期候选清理。归档不会重新开始 72 小时计时。事实库是公共业务资料，不随游客删除。

`/api/v1/memory/export` 增加 `city_trips`，包含需求、当前手动锚点、有效候选、最小事件及幂等回执。回执中有状态快照，可能保留先前手动地点，属于同一私有会话的派生数据，随会话/行程删除；不写通用日志或发送给 LLM。关闭对话留存时清除城市候选，并清除对应候选回执内容，防止重试恢复旧候选；关闭聊天留存不等于删除用户选择保存的行程。删除广播清空其他标签页及迟到请求的界面状态。

迁移只新增 6 张表和 `conversation_sessions.active_city_trip_id`，不改变旧 `active_trip_id`，不自动认领旧路线。启动和恢复工具均幂等执行。运行库已增量建表；对迁移前备份的副本执行迁移后，逐表、逐旧字段比较全部旧行，并与运行库对照通过，见 [迁移检查](reports/city-migration-check-20261021.json)。

代码及迁移前库备份在 `.backups/city-storage-20261021/`，包含私人数据，不对外发布。恢复只能生成新的候选库并应用**当前**独立删除台账及 TTL，禁止直接覆盖运行库、禁止回滚删除台账；命令见 [M7_MEMORY.md](M7_MEMORY.md)。软件级重放已测试，不等于云备份或磁盘副本已物理擦除。

## 下一步依赖

先核验一条有限链：景区出入口与必要道路、目标日期完整场次、一处餐饮地点与真实供应关系、营业和再入园规则、返程点。城市联合求解、全程复核、剩余重规划及地图/助手共享状态已有软件接线。下一步是将核验交通资料接入正式引擎，完成真实数据与现场验收；高德参考问路的真实成功不能替代这一门槛。
