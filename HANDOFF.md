# 本机开发与验收

## macOS 启动

准备 Python 3.13、Node.js 22.12+（含 npm）和 PostgreSQL 16。依赖环境使用仓库根目录 `.venv` 和 `frontend/node_modules`。需要搭建依赖环境时，从仓库根目录执行：

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r server/requirements.txt
npm ci --prefix frontend
```

启动前准备已初始化的本地 PostgreSQL 16（`127.0.0.1:5433`）。启动器会复用正在监听的服务，或者从 `.runtime/pgdata` 启动已初始化的实例。PostgreSQL 工具默认取 Homebrew 的 `/opt/homebrew/opt/postgresql@16/bin`，可用 `PG_BIN` 指定本机路径。`BL_DATABASE_URL` 默认连接本地 `bianliang_demo`，应由接手人提供已迁移的运行库。空库迁移命令见 [后端说明](server/README.md)，公共资料按维护流程导入和审核。

```sh
./start.sh
```

前端 `http://127.0.0.1:5178/`，API `http://127.0.0.1:8027/api/v2/health`。启动器一起运行 API、规划 worker 和前端，日志在 `.runtime/start-*.log`，按 Ctrl+C 停止这三个进程。

## 测试

```sh
(cd server && ../.venv/bin/python -m pytest -q -p no:cacheprovider)
(cd frontend && npm run build)
(cd frontend && npm run test:e2e)
```

后端和浏览器测试在本地 PostgreSQL 创建并迁移各自的临时库，结束后清理。浏览器运行方式见 [v2 前端](server/README.md#v2-前端f1)。

## 维护入口

后端位于 `server/`，前端位于 `frontend/src/v2/`。从网页 `/admin/catalog` 管理公共资料，导入、校验、发布及权限见 [资料维护](server/README.md#资料维护与补齐续接s11)。当前进度见 [重写任务表](docs/rewrite/PLAN.md)，旧版验收记录见 [2026-10-23 交接验收](docs/reports/team-handoff-20261023.md)。
