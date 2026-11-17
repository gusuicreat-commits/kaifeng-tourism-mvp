# 新后端（S1、S2）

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
