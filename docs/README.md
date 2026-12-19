# 开发文档导航

## 当前版本

| 文档 | 用途 |
| --- | --- |
| [README](../README.md)、[HANDOFF](../HANDOFF.md) | macOS 启动、环境准备、测试与维护入口 |
| [server/README](../server/README.md) | 新版接口、PostgreSQL 迁移、规划 worker 与资料发布 |
| [重写任务表](rewrite/PLAN.md) | 阶段任务、已实现范围和验收记录 |
| [后端框架草案 v1.5](rewrite/后端框架草案_v1.5.txt)、[PRD](PRD.md) | 新版业务规则、产品范围与验收要求 |
| [项目 AGENTS](../AGENTS.md)、[数据要求](DATA_REQUIREMENTS.md) | 开发约束与证据核验要求 |
| [行程规划规则总纲](PLANNING_RULES.md) | 行程怎么排、冲突时先保谁的唯一总纲；改规划逻辑先改它并经用户同意 |
| [首版资料整理方案](DATA_PLAN.md) | 首发范围与合格标准、常规场次、来源路线登记、每周保鲜流程 |

万岁山排在发现页景点第一位、卡片标「立体地图」；万岁山详情与「此行地图」均可进入[园区立体导览](../frontend/public/parks/wansui/index.html)。在开发版打开 `/parks/wansui/index.html` 可验看 Blender 园区沙盘和城墙水系。全园图和三个片区共用同一投影，放大时按需加载高清切片。七景可点图中建筑或地名进入，银丝古建使用东门片区入口。八景均可环绕、俯视、平移和缩放。

## 历史记录

- [旧版项目快照](PROJECT_STATUS.md)、[旧版工程说明](PROJECT_GUIDE.md)、[最后一周收口规划](PLAN_FINAL_WEEK.md)保留当时的实现和验收结论。
- [规划和交互](PLANNING_ENGINE_V1.md)、[途中修改](PLANNING_WORKFLOW.md)、[城市事实](CITY_STORAGE_AND_FACTS.md)及[小汴梁 V3](CITY_AGENT_V3.md)保留旧版专项契约。
- [路演](PITCH_DECK.md)、[原始需求](reference/README.md)、[报告](reports/)、[截图](screenshots/)与[归档](archive/README.md)保存对应阶段的材料和证据。
