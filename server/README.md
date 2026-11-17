# 新后端（S1–S3）

使用仓库已有的 Python 3.13 虚拟环境。以下命令从仓库根目录进入 `server/` 后执行；不读取 `.env`。

```sh
cd server

# 本地 PostgreSQL 16（已初始化，端口 5433）
/opt/homebrew/opt/postgresql@16/bin/pg_ctl -D ../.runtime/pgdata -l ../.runtime/pg.log -o "-p 5433 -k ../.runtime/pgsock -c listen_addresses=127.0.0.1" start
# 停止数据库
/opt/homebrew/opt/postgresql@16/bin/pg_ctl -D ../.runtime/pgdata stop

# 默认连接 bianliang_dev；其他库通过 BL_DATABASE_URL 指定
../.venv/bin/python -m alembic upgrade head

# 默认只读检查旧库与媒体索引，不连接目标数据库
../.venv/bin/python -m bianliang.content.legacy_import
# 明确写入目标库：单事务、按主键重复导入
../.venv/bin/python -m bianliang.content.legacy_import --sqlite ../data/tourism.sqlite3 --frontend-data ../frontend/src/data --apply --report /tmp/bianliang-import.json

../.venv/bin/python -m uvicorn bianliang.main:app --port 8027
../.venv/bin/python -m pytest -q -p no:cacheprovider
```

接口为 `GET /api/v2/health`、`GET /api/v2/catalog?type=place&q=&limit=50&offset=0` 和 `GET /api/v2/catalog/place:<place_id>?date=YYYY-MM-DD`。节目、菜品、门店分别使用 `program:`、`food:`、`vendor:`。目录详情在顶层返回对象字段及 `status`、`sources`；日期默认上海当天，时间使用 `+08:00`。未发布目录项不开放浏览。

测试自动创建随机后缀的 `bianliang_test_*` 临时 PostgreSQL 库，通过迁移建表，逐测试回滚，结束删除临时库。完整测试包括 `realdata`；只有本地旧库不存在时才跳过该项。测试不修改 `bianliang_dev`、旧 SQLite 或媒体文件。

导入保留原始资料快照、历史修订、核验状态、未知值和缺失引用；跳过的资料也保留快照。普通营业文字和排期不展开成日期事实。媒体只保存能确定对应关系的索引，不检查文件是否存在；旧前端展示绑定优先于同地点的提供方 POI 绑定，其余未挂接绑定列入报告。门店名称取关联地点名称，缺少名称时仅用原始 ID 显示。旧示意路网标为 `is_simulated=true`、`is_demo=true`、`candidate/unverified`，模拟客流不导入。

媒体先按原编号匹配，再尝试 `pl_` → `pl_wb_`、`hl_` → `hl_wb_`。地点媒体归到本地点或最近的目录上级，后者保留 `attached_via=parent_place` 和原始模板编号 `original_target`；看点媒体存入 `place_highlights.media`，在景区详情的 `highlights[].media` 返回。媒体和列表封面完整保留版权、发布、核验状态、用途限制及来源等字段；按整数 `order`（空值在后）、`media_id` 排序。未挂接索引逐条报告 `unmatched_target` 或 `missing_path`。

`possible_duplicates` 按类型、规范化标题、事实记录中的 `place_id` 分组，每组列出 `item_id` 和各自的 `source_ids`；只报告，不合并或删除。标题只去首尾空白、将全角 ASCII 和空格转为半角、去掉《》；地点缺失不推断为已知地点，不从菜品供应关系推断所属地点。命令行打印总组数及各类型组数。

## 旅行工作区（S2）

正式认证暂缓（Q23）。旅行接口暂以开发期受信请求头 `X-BL-Owner` 提供归属上下文；它不是登录或认证机制。值须为非空字符串、至多 128 字符；缺失、空串或纯空白返回 `401 {"detail":"owner_required"}`，超长返回 422。不存在的旅行与其他归属的旅行统一返回 `404 {"detail":"trip_not_found"}`。

所有路径均以 `/api/v2` 开头：

| 方法与路径 | 请求与用途 |
| --- | --- |
| `POST /trips` | `{}` 或 `{"city":"kaifeng"}`；创建 draft 旅行，返回 201 |
| `GET /trips/{trip_id}` | 读取两组素材、当前快照摘要、未确认变化和 open 缺口数量 |
| `PUT /trips/{trip_id}/basket/items/{item_id}` | `{expected_revision, priority?, rank?, note?, expression?}`；加入或修改 |
| `DELETE /trips/{trip_id}/basket/items/{item_id}?expected_revision=n` | 软删除；再次加入会创建新的素材行 |
| `POST /trips/{trip_id}/interests/confirm` | `{expected_revision}`；生成不可变兴趣快照，同版本重复确认返回同一份 |
| `GET /trips/{trip_id}/interests/snapshots/{snapshot_id}` | 读取本旅行的历史快照；快照不存在或属于其他旅行时返回 404 |

客户端传入 `interest_group` 等未声明字段返回 422。分组只由目录类型推导：place/program 属于 play，food/vendor 属于 eat。默认 priority 为 want；改级时未同时给 rank 则清空顺位，同级重传不清空。rank 可以并列或为空，展示按 rank（空值在后）、added_revision 排序，不自动补排名。省略的字段保持原值，显式 `rank:null`、`note:null` 或 `expression:{}` 可清空对应值；没有实际变化的 PUT 不增加修订。表达依据支持 `channel: card/text/voice` 与可选 `quote`，未提供时保存 `{}`。

素材写入及兴趣确认在同一事务内锁定旅行行并校验 expected_revision。冲突返回 `409 {"detail":"revision_conflict","current_revision":n}`。仅含候补或空篮不能确认；快照仍保存候补，但只有含 must/want 的组列入 participating_groups。确认兴趣不生成行程，后续改素材也不改历史快照。迁移 `0002_workspace` 用数据库触发器禁止更新、删除兴趣快照。

事实缺口只提供内部函数，位于 `bianliang.workspace.fact_gaps`：`record_gap(session, trip_id, *, object_type, object_id, field, reason, requirement, job_ref=None, input_ref=None, target_date=None)`、`resolve_gap(session, trip_id, gap_id, *, status="resolved", resolution=None)`、`list_open_gaps(session, trip_id)`。resolve 状态只接受 resolved/not_applicable；没有解决依据时保留空值。服务只 flush，由调用方提交或回滚事务；不会改素材版本、启动规划或创建正式行程。

## 条件、问题卡片与费用（S3）

同样使用 `X-BL-Owner`；其他归属的旅行返回 `trip_not_found`，其他归属的问题返回 `question_not_found`。所有入口位于 `/api/v2`：

| 方法与路径 | 请求与用途 |
| --- | --- |
| `GET /trips/{trip_id}/requirements` | 全部注册字段、当前修订、八项关键条件缺口、open 问题及待复查字段 |
| `GET /trips/{trip_id}/requirements/revisions/{revision_no}` | 不可变修订全文，包含 document、changes 和 rejected |
| `PATCH /trips/{trip_id}/requirements` | `{expected_revision, changes:[{field,state,value?,strength?,provenance:{channel,quote?}}]}` |
| `GET /trips/{trip_id}/questions?status=open` | `{questions:[…]}`；也可查询 answered/superseded/cancelled |
| `POST /questions/{question_id}/answers` | `{expected_revision, answers:[{field,state,value?,strength?}]}`；服务端写 card 依据 |
| `POST /trips/{trip_id}/expenses` | `{expected_expense_revision,kind,amount_minor,currency,category,…,provenance}`；返回记录、费用版本和预算汇总 |
| `GET /trips/{trip_id}/expenses` | 全部追加记录，按费用版本递增；payment 另附更正后金额、累计退款与净已付 |
| `GET /trips/{trip_id}/budget-summary` | 当前预算口径、累计已付、范围外费用、尚欠、剩余额和未知项 |

条件注册表为 `bianliang.requirements.fields.FIELD_REGISTRY`，每项用 Pydantic 模型校验。三态为 unset（未设置）、unlimited（明确不限）和 value；前六项关键条件不允许 unlimited。`meal_authorizations.state=unlimited` 表示“一顿都不用系统安排”，不表示任意授权补餐。人数没有明细时 `breakdown=null`，不推断成人票；“轻松”只写 pace。固定软偏好在 value 状态保存 `strength=soft`，其他无强度字段及所有 unset/unlimited 状态的强度为 null；可硬可软的字段可明确给 hard/soft，未表达时保持 null。

PATCH 对最终同名项逐项校验，先采用 dates，再校验依赖日期的条件；有效项写入一份完整修订，无效项在 rejected 返回原因。全部被拒时 422 且不写；全部无变化时 200 且不增加版本，原字段依据和 updated_revision 保留。日期变动不删除旧 overrides 或餐次，越界字段列入 needs_recheck 和关键条件缺口。PATCH 的 card 渠道保留给答案入口。内部 `ask_question(session, trip_id, fields, card)` 返回 Question 或 AlreadyAnswered，不问已答字段，同一组 open 问题复用；服务只 flush，由调用方管理事务。答案与 PATCH 共用修订逻辑，其他来源补齐旧问题后将其标记为 superseded。

所有金额以人民币分计，默认预算类别是 tickets/food/local_transport/lodging。总额 cap 按人均、每日口径乘人数及天数；缺必要条件时 cap 和 remaining 为 null。total 模式从 cap 扣计入范围的净已付及已知尚欠；remaining 模式按任务约定从用户报告的 amount_minor 扣基准版本之后的净支出和新增尚欠，cap 仍单独展示口径乘数。基准由服务端写入，忽略客户端值；只在 budget 金额、口径或 mode 改变时重取，改变强度或其他字段不重置。基准之前的已付仍展示；其后更正或退款只影响相对基准的差额，不把原支付重复扣一遍。尚欠的统计同样只计预算范围内的类别。

更正直接指向原 payment，后续更正继续指向该 payment，以最大费用版本为准；省略的覆盖对象、日期、支付范围及尚欠沿用最近有效值，显式 null 可清除可空值。退款必须另写记录且累计不能超过更正后的支付额；更正也不能使支付额低于累计退款。退款按对应 payment 的有效类别核算，避免退款记录的类别造成漏扣。条件改变、删站或跳过均不推断退款。迁移 `0003_requirements_expenses` 用触发器禁止修改和删除条件修订及费用记录。

本阶段没有候选费用，estimated_pending 固定为 unknown/no_candidate，complete 与 can_claim_within_hard_budget 始终为 false；已记录支出不代表完整的历史消费。会话、住宿承诺、必要进入授权、首次覆盖例外及候选失效留给后续任务。
