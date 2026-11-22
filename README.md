# 汴梁游记

面向开封自由行的城市旅游助手。浏览景点、演出和美食，收藏到素材篮，与小汴梁确认出游条件，再生成、预览和确认行程。途中可更新进度或调整剩余安排。

## macOS 启动

本机环境使用 Python 3.13（仓库根目录 `.venv`）、Node.js 22.12+、npm 和 PostgreSQL 16。已有运行环境时，在仓库根目录执行：

```sh
./start.sh
```

浏览器打开 `http://127.0.0.1:5178/`。启动器运行前端、后端 API 和规划 worker，使用本地 PostgreSQL `127.0.0.1:5433`。后端监听 `127.0.0.1:8027`，健康检查为 `GET /api/v2/health`。本机环境准备、数据库和日志位置见 [HANDOFF.md](HANDOFF.md)。

## 开发与维护

- `server/` 使用 FastAPI、SQLAlchemy、Alembic 和 PostgreSQL。安装清单为 `server/requirements.txt`，接口和迁移说明见 [server/README.md](server/README.md)。
- `frontend/src/v2/` 使用 Vue 3 和 TypeScript。公共资料维护入口为 `/admin/catalog`，导入、校验和发布契约见 [资料维护](server/README.md#资料维护与补齐续接s11)。
- [重写任务表](docs/rewrite/PLAN.md)记录实施和验收状态，[文档导航](docs/README.md)汇集业务基线与历史记录。
- 路演源码在 `frontend/pitch/`，前端启动和构建会生成离线 HTML，应用启动后可打开 `/assets/pitch/index.html`。

## 验证

```sh
(cd server && ../.venv/bin/python -m pytest -q -p no:cacheprovider)
(cd frontend && npm run build)
(cd frontend && npm run test:e2e)
```

本地回归使用临时数据库和测试替身。真实资料、实地路线和游客验收分别记录。
