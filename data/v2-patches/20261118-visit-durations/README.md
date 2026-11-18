# 建议游览时长参考资料（2026-11-18）

`source.csv` 是补采交付中的 `12处景区建议游览时长.csv`，包含 12 个地点、14 条参考记录。保留来源网址、原话、原始文件路径和摘要。翰园碑林采用景区官网区间，天波杨府采用旅游平台区间，两处的游记范围一并保留。来源按官网、旅游平台、目录、游记先后取值。

`place.json` 可导入资料维护的 `/api/v2/admin/catalog/imports`（对象类型 `place`），通过现有变更集验证和发布。每条只更新 `suggested_stay_range`，来源的 `reference_range` 状态保留，地点原有核验状态、营业规则和固定场次继承原值。

包内 `base_revision` 来自仓库 `data/mvp/inventory-2026-10-25.json`，发布受当前资料版本守卫约束。若目标库有更新，使用目标库中同 ID、名称一致的地点清单（JSON 数组或 `records` 包装，字段 `place_id`、`name`、`revision`）重新生成。导入需先应用 `0017_visit_durations`。S16 单独运行时接 `0015_message_outcomes`，S14 合入后由合并者依主线调整迁移依赖。

```sh
.venv/bin/python data/v2-patches/20261118-visit-durations/build.py data/v2-patches/20261118-visit-durations/source.csv
.venv/bin/python data/v2-patches/20261118-visit-durations/build.py data/v2-patches/20261118-visit-durations/source.csv --places /path/to/reference-places.json --output /path/to/place.json
```
