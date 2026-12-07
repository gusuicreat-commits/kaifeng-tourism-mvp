#!/usr/bin/env bash
# 把当前提交发布到公网服务器：本机打包前端 → 同步代码 → 装依赖 → 备份数据库 → 迁移 → 重启 → 自检。
# 用法（仓库根目录）：deploy/deploy.sh            服务器默认用 ssh 别名 bianliang-server，可用 DEPLOY_HOST 指定。
# 服务器第一次使用前先跑 deploy/server_setup.sh，并放好 /etc/bianliang/server.env（见 deploy/server.env.example）。
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
HOST=${DEPLOY_HOST:-bianliang-server}
APP=/srv/bianliang
cd "$ROOT"

if [[ -n "$(git status --porcelain -- server frontend deploy)" ]]; then
  echo "server/、frontend/ 或 deploy/ 有未提交的改动，先提交再发布。" >&2
  exit 1
fi
revision=$(git rev-parse --short HEAD)

echo "== 打包前端（$revision）"
(cd frontend && npm run build >/dev/null)

echo "== 同步到 $HOST"
rsync -az --delete --exclude '__pycache__' --exclude 'tests/' server/ "$HOST:$APP/current/server/"
rsync -az --delete frontend/dist/ "$HOST:$APP/current/frontend/dist/"
rsync -az deploy/ "$HOST:$APP/current/deploy/"
echo "$revision" | ssh "$HOST" "cat > $APP/current/REVISION"

echo "== 服务器上安装、迁移、重启"
ssh "$HOST" "sudo bash -s" <<EOF
set -euo pipefail
cd $APP/current
[[ -f /etc/bianliang/server.env ]] || { echo "缺少 /etc/bianliang/server.env" >&2; exit 1; }
[[ -x $APP/venv/bin/python ]] || python3.13 -m venv $APP/venv
$APP/venv/bin/pip install -q --disable-pip-version-check -i https://mirrors.cloud.tencent.com/pypi/simple -r server/requirements.txt
install -m 644 deploy/bianliang-api.service deploy/bianliang-worker.service deploy/bianliang-daily.service deploy/bianliang-daily.timer /etc/systemd/system/
install -m 644 deploy/nginx.conf /etc/nginx/sites-available/bianliang
ln -sf /etc/nginx/sites-available/bianliang /etc/nginx/sites-enabled/bianliang
rm -f /etc/nginx/sites-enabled/default
nginx -t -q
sudo -u bianliang pg_dump -Fc -d bianliang -f /var/backups/bianliang/before-deploy-\$(date +%Y%m%d-%H%M%S).dump
cd server && sudo -u bianliang env \$(grep -E '^BL_DATABASE_URL=' /etc/bianliang/server.env) $APP/venv/bin/python -m alembic upgrade head && cd ..
systemctl daemon-reload
systemctl enable -q bianliang-api bianliang-worker bianliang-daily.timer
systemctl restart bianliang-api bianliang-worker
systemctl start bianliang-daily.timer
systemctl reload nginx
for i in \$(seq 1 30); do curl -fsS -m 2 http://127.0.0.1/api/v2/health >/dev/null 2>&1 && break; sleep 1; done
curl -fsS -m 5 http://127.0.0.1/api/v2/health; echo
systemctl is-active bianliang-api bianliang-worker nginx postgresql
EOF
echo "== 已发布 $revision"
