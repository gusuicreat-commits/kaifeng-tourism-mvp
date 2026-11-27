# D29 · 首发规划范围

## 范围与取舍

- `program.json`：625 条
- `vendor.json`：1 条

按 2026-11-27 确认名单，保留 15 个主要演出的原有规划准入。名单之外的 625 条已发布节目（含 5 条无园区）和 1 条福兴斋食品厂门店记录仅将 `planning_status` 改为 `candidate`，不撤回，不改营业状态，不删除历史场次。

更新带副本核对过的 `base_revision`，不能覆盖已发生的新修订。`raw/manifest.json` 可核对名单决策与 D26 食品生产监督公示的原件归档。维护校验的 `candidate_not_plannable` 警告符合本包用途。候选仍可由公开目录搜索和对象详情读取，关联园区的节目仍列在园内节目中。

## 验收

先在演示库副本走生产导入、校验、发布，再从仓库根目录执行：

```sh
PYTHONPATH=server .venv/bin/python <资料包目录>/verify.py <数据库名> <发布变更集 UUID>
```

