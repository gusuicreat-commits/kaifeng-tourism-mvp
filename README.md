# 汴梁智游

面向开封自由行游客的城市旅游智能体。游客可以浏览景点、演出和美食资料，把想去的地方收进素材篮，和 AI 助手“小汴梁”说清出游条件，由规划引擎生成可执行的行程；出发后还能按实际进度调整剩下的安排。

## 主要功能

| 模块 | 说明 |
|---|---|
| 发现 | 景点、园区节目、美食与店铺资料，带营业时间、票价、场次和资料来源；场次以现场公告为准 |
| 素材篮 | 把想去的地方分成必去 / 想去 / 候补，作为规划的输入 |
| 小汴梁 | 对话助手：回答资料问题、记下出行条件和同行情况、理解“明天下午去龙亭”这类时间说法，并填写「帮我安排」卡 |
| 帮我安排（省力模式） | 一句话（如“后天有半天空，帮我安排安排”）就能预填日期、时长和偏好，推荐一组玩和吃的，确认后生成行程 |
| 行程规划 | 后台规划引擎按开放时间、演出场次、路程、用餐和预算排出单日或多日方案，给出冲突原因和取舍说明 |
| 此行地图 | 高德地图显示每站位置与路线，可跳转导航 |
| 途中调整 | 出发后告诉小汴梁“在包公祠想多待半小时”等，重排剩余行程 |
| 万岁山园区立体导览 | `/parks/wansui/`：Blender 制作的 2.5D 全园沙盘，八处景观可三维观景；细景里可把万岁山加入素材篮，并按舞台列出在这里演过的节目 |
| 账号 | 邮箱注册登录，换设备接上原行程（演示环境默认关闭注册） |

## 技术架构

- **前端**：Vue 3 + TypeScript + Vite（`frontend/src/v2/`）；园区立体导览是独立静态页（原生 JS + WebGL，无 WebGL 时退回预渲染图）。
- **后端**：FastAPI + SQLAlchemy + Alembic，数据库 PostgreSQL 16（`server/`），接口前缀 `/api/v2`。
- **规划 worker**：独立进程从任务队列取规划任务，求解后写回候选方案。
- **大模型**：兼容 OpenAI 接口的对话模型（`TOURISM_LLM_*` 配置）。模型只负责理解和摘录原话，日期、时段和规划规则由代码查表和计算，模型输出要逐项核对后才采用。
- **地图**：高德 JS API（前端地图）与 Web 服务 API（地点检索、路线）。

## 目录

```
frontend/            Vue 前端、浏览器测试（tests/v2）、路演源码（pitch/）
frontend/public/parks/wansui/   万岁山园区立体导览
server/              FastAPI 后端、规划引擎、资料维护、后端测试
data/v2-patches/     资料补丁包（来源、原始证据、校验脚本）
docs/                业务规则、设计文档与历史记录
scripts/             启动、构建、校验脚本
```

## 本地启动（macOS）

需要 Python 3.13（仓库根目录 `.venv`）、Node.js 22.12+、PostgreSQL 16（端口 5433）。

```sh
cp .env.example .env     # 填写大模型与高德的 Key，不要提交 .env
./start.sh
```

浏览器打开 `http://127.0.0.1:5178/`。启动器同时运行前端、后端 API（`127.0.0.1:8027`，健康检查 `GET /api/v2/health`）和规划 worker。数据库、日志位置和环境准备见 [HANDOFF.md](HANDOFF.md)。

**局域网演示**：同一网络的手机也要访问时，用

```sh
BL_LAN_HOST=auto ./start.sh
```

启动日志会打印可访问的地址（如 `http://10.x.x.x:5178/`）。换网络后重启即可。

## 配置

完整清单和说明见 [.env.example](.env.example)，常用项：

| 配置 | 作用 |
|---|---|
| `TOURISM_LLM_BASE_URL` / `TOURISM_LLM_MODEL` / Key | 小汴梁使用的对话模型 |
| `AMAP_JS_KEY` / `AMAP_JS_SECURITY_CODE` | 前端高德地图 |
| `AMAP_WEB_SERVICE_KEY` | 地点检索与路线 |
| `BL_SMTP_*` / `BL_MAIL_FROM` | 账号验证邮件 |

## 测试

```sh
(cd server && ../.venv/bin/python -m pytest -q -p no:cacheprovider)   # 后端
(cd frontend && npm run build)                                         # 类型检查 + 构建
(cd frontend && npm run test:e2e)                                      # 浏览器端到端（桌面 + 手机）
```

本地回归使用临时数据库和测试替身，不调用真实模型。真实模型的对话题库在 `server/bianliang/assistant/dialog_regression.yaml`，运行会产生模型费用。

## 文档

- [对话理解总纲 DIALOG_RULES](docs/DIALOG_RULES.md)：小汴梁该听懂什么、模型与代码怎么分工
- [规划规则 PLANNING_RULES](docs/PLANNING_RULES.md)：行程怎么排、取舍顺序
- [后端说明](server/README.md)：接口、迁移、资料导入与发布
- [文档导航](docs/README.md)：业务基线、设计与历史记录
- 路演：应用启动后打开 `/assets/pitch/index.html`（由 `scripts/build_pitch.py` 从 `frontend/pitch/` 生成）

## 资料说明

景点、节目与美食资料来自景区官方渠道、公开报道和实地核对，每条记录保留来源与采集日期。营业、票价和演出场次可能变化，出行前请以景区公告为准。
