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

## 公网服务器

服务器（Ubuntu 22.04，ssh 别名 `bianliang-server`）上 Caddy 负责 HTTPS 证书（自动申请、续期）、提供打包好的前端并把 `/api/v2` 转给本机后端；后端和规划任务进程由 systemd 常驻（`bianliang-api`、`bianliang-worker`），数据库是同机 PostgreSQL 16 的 `bianliang` 库。每天 4 点备份数据库到 `/var/backups/bianliang`、清理不活跃游客（`bianliang-daily.timer`），备份留 14 天。

- 新服务器：
  1. 云控制台防火墙放行 TCP 22、80、443；`ssh <服务器> 'sudo BL_SITE=<公网IP或已备案域名> bash -s' < deploy/server_setup.sh`。
  2. 按 `deploy/server.env.example` 放好 `/etc/bianliang/server.env`（root:bianliang，640）；把本机 `.runtime/flyai/` 复制到服务器 `/srv/bianliang/runtime/flyai/`。
  3. 导入资料：本机 `pg_dump -Fc` 导出运行库，服务器上 `sudo -u bianliang pg_restore --no-owner --role=bianliang -d bianliang <文件>`。这是整库导入，本机走查留下的账号、游客行程和对话也会一起过去；只想要公共资料时先在本机副本里清掉这些再导出。空库发布时自检会报“资料目录为空”。
- 发布当前提交：`deploy/deploy.sh`。新版本放进独立目录，依赖安装、发布前备份、数据库迁移都成功后才切换；切换后自检不过会自动切回原版本。`deploy/deploy.sh --rollback` 切回上一个发布成功的版本（不回退数据库）。所有版本共用一个 Python 依赖环境，依赖有变化时回退不会还原依赖。
- 没有域名时用服务器 IP 的短期证书（约 6 天自动续一次），HTTPS 正常、定位和语音可用。账号环境暂为 `development`（正式模式要求真实发信邮箱），但网址是 HTTPS，登录凭证同样只走加密连接；注册关闭，游客照常使用。绑定已备案域名后改 `/etc/caddy/site.env` 和 `BL_PUBLIC_BASE_URL`。
- 给队友开不限次数的测试账号（登录名用收不到邮件的保留域名，如 `zhangsan@bianliang.test`）：`ssh bianliang-server` 后执行 `sudo -u bianliang bash -c 'set -a; . /etc/bianliang/server.env; cd /srv/bianliang/current/server && exec /srv/bianliang/venv/bin/python -m bianliang.accounts.team "$@"' _ add <登录名>...`，会打印初始密码；队友忘记密码时把 `add` 换成 `reset`，查看用 `list`。
