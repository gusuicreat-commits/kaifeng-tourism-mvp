# 来源路线登记

来源路线是**下次去哪查、查到什么才算数**的索引。正式资料仍以数据库的发布记录、`sources`、`fact_evidence` 和资料包原文为准。曾经查到同一对象的资料不表示目标日期仍有效，也不表示官方或人工核实。

## `routes.json` 字段

| 字段 | 用法 |
| --- | --- |
| `schema_version` / `routes` / `unbound_failures` | 格式版本、可定位到对象及事实的路线、无法可靠定位的失败。仅在最后一类找到明确对象和事实后再绑路线，勿把搜索接口、图片响应或访问失败当作事实。 |
| `route_id` | `route_` 加对象类型、编号、事实类别和地址的哈希前缀。同一网址对多个对象或事实分别登记。 |
| `object.type/id/name` | `place`、`vendor`、`food`、`program` 的库编号及名称。未取得名称才为 `null`。 |
| `fact_type` | `opening` 营业、`admission` 票价、`per_capita` 人均、`supply` 供应、`session` 逐日场次、`regular_session` 常规场次、`coordinates` 坐标、`business_status` 营业状态。 |
| `channel` / `priority` | 优先级从 1 至 6。官方、政府文旅、售票平台、地图点评、攻略、其它或待人工识别。优先级数字越小越优先。 |
| `address` | 公开网址，或人工确认参数后使用 `{YYYY-MM-DD}` 等占位模板。自动初始化不猜日期参数。读页时保存实际地址和观测时刻。 |
| `extraction` | `keywords` 关键词，`selector` 选择器，`json_path` JSON 路径，`format` 要取出的字段和格式。没找到指定位置留 `null`。 |
| `proves` / `does_not_prove` | 对象、日期、字段和渠道的证据边界。例如人均不证明菜价，常规节目单不证明某天没有临时调整。 |
| `review` / `check_before_holidays` | 按事实给初始复查频率。逐日及常规场次每周，营业、价格、供应和状态每月，坐标每季。节假日前另查。 |
| `last_success` / `last_failure` / `observations` | 最近结果及历史依据，含 `date`、`observed_at`、`outcome`、`result`、`reason`、`source_id` 和 `evidence`。旧档缺观测时间留空，不用资料包日期代替。成功指已有对应字段证据，未证明现在可访问或本周可用。 |
| `consecutive_failures` / `status` | 自最近有日期的成功后，按独立观测累计失败。满 3 次为 `inactive`，新成功后重新计数。缺日期的旧档不当作连续失败。 |
| `backup_route_ids` / `related_route_ids` | 同对象同事实的有效备选，和同一地址上的其它对象路线。备选按渠道优先级排序，关联路线不自动相互替代。 |
| `first_bundle` / `source_ids` | 首个能回指的资料包和原始来源编号。仅数据库有证据、未找到创建包时 `first_bundle` 为 `null`。 |
| `coordinate_scopes` | `point` 为主体或门店点，`entrance` 为明确关联的入口。主体点来源不自动成为入口路线。 |
| `needs_review` | 初始填充为 `true`。人工补实取值位置、证据边界、复查频率和优先级后改为 `false`。增量合并不会覆盖这些手工字段。 |

`schema.json` 是脚本运行时所用 Pydantic 模型导出的 JSON Schema。`launch_scope.json` 是报告临时演出名单，景点、门店、菜品取已发布目录。D27 名单确认后替换 `program_ids`、`status`、`note`。`include_ticketed` 控制是否另纳入已有正价规则关联到的演出，不改变规划准入。

## 离线命令

从仓库根目录执行。`init` 重建路线表，日常只用 `merge`，避免重建覆盖人工复核后的字段。

```sh
cd server
../.venv/bin/python -m scripts.source_routes init --database bianliang_demo
../.venv/bin/python -m scripts.source_routes merge ../data/v2-patches/<新资料包目录> --database bianliang_demo
../.venv/bin/python -m scripts.make_bundle /path/to/facts.yaml ../data/v2-patches/<新资料包目录>
../.venv/bin/python -m scripts.weekly_freshness --database bianliang_demo --as-of 2026-11-27
```

路线表用 `--routes` 指定替代位置。`init --patches` 可切换资料包根目录，`--reports` 可指定 D19–D25 的历史报告目录，缺档时仍使用已有的原文清单和库证据。报告用 `--scope` 切换演出名单，默认输出到 `out/freshness`，可用 `--output-dir` 改位置。数据库只用 127.0.0.1:5433，事务设置为只读。

### 已有路线复查

资料包或本周复查目录可附 `route_attempts.json`，也是顶层 `route_attempts` 清单的原样输出。没有事实变化时只合并复查记录，不生成空资料包，不导入数据库。

```json
[
  {
    "route_id": "route_替换为已登记编号",
    "observed_at": "2026-11-27T10:15:00+08:00",
    "outcome": "failure",
    "result": "当日售票页返回 403，没有取得成人票价",
    "reason": "http_403",
    "path": "raw/ticket-blocked.txt"
  }
]
```

成功写 `outcome: success`、实得结果和原文位置。失败填原因。重复合并相同观测不重复计数。新网址与原文在新资料包中由具体事实和来源建立关联，不为没有对象或事实的尝试造一条成功路线。

### 生成器清单

JSON 和 YAML 接受相同字段。下面是字段示例，不是实际资料。`value` 使用对应导入对象的字段和单位。门票、人均金额写分。`validity` 可另给有效期，它不能覆盖 `value` 里不同的值。归档原文按清单目录解析相对路径。

```yaml
task: DXX
title: 景点票价复查
prefixes: {price_rule: price}
records:
  - object: {type: place, id: 要查的库中编号}
    fact: admission
    abbreviation: scenic
    value:
      amount_minor: 3500
      audience: adult
      unit: person
      currency: CNY
      planning_status: candidate
    validity: {effective_to: 2026-12-27T23:59:00+08:00}
    source: https://example.test/admission
    observed_at: 2026-11-27T10:15:00+08:00
    raw_file: collected/ticket.html
    note: 仅该渠道普通成人票。没有核对优惠票。
```

- `source` 可以是路线编号、网址或已有来源编号。多个来源用 `sources` 数组，也可写 `{reference, url, source_id, raw_file}` 各自归档。路线模板要给实际 `url`。提供新网址时，生成器根据观测时刻及原文新建来源，不借旧观测日期。已有来源编号只引用，不重建。需要逐字段保留已有来源时，用顶层 `sources` 映射，键为来源编号，值为 `{value: {...}, raw_file: ...}`。
- 通常按事实推断文件类型。用 `record_type` 区分需要特殊落位的记录，例如 `place_entrance` 或关联常规营业段的 `price_rule`。新增独立事实默认 `<类型>_<任务>_<简写>_<序号>`，可传 `prefixes`、`abbreviation`、`record_id`。对已有对象操作时写 `operation: update` 或 `withdraw`，提供记录编号和 `base_revision`。更新只写变动字段。
- 缺省的新事实保持 `candidate`、`unverified`、`internal_only`、`unknown`。确认某字段允许作为规划参考时，在输入中明确写 `planning_status: reference`，不会因此变成 `verified`。不能把未知值填为免费、停业或正常营业。
- 输出包含导入 JSON、原文及文件 SHA-256、取舍索引、README 和只读 `verify.py`。本地生成调用导入器解析、记录结构和可单独检查的日期校验。跨表引用、基线修订、冲突和来源许可仍须在演示库副本走生产校验。常规场次仅保留路线类型，待 S35 后再生成导入记录。
- 从仓库根目录执行 `PYTHONPATH=server .venv/bin/python <资料包目录>/verify.py <数据库名> <已发布变更集 UUID>`，复核哈希、发布内容、当前修订和来源链接。同一时刻的 `Z`、`+00:00`、`+08:00` 等时区表现差异会单列，不算值变化。
