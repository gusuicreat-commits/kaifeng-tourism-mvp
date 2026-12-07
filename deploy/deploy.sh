#!/usr/bin/env bash
# 把当前提交发布到公网服务器。新版本先放进独立目录，依赖、备份、迁移都成功后才切换；任何一步失败，线上仍是上一版。
# 用法（仓库根目录）：deploy/deploy.sh           服务器默认用 ssh 别名 bianliang-server，可用 DEPLOY_HOST 指定。
# 回退到上一版：deploy/deploy.sh --rollback      （只切代码，不回退数据库）
# 服务器第一次使用前：deploy/server_setup.sh、/etc/bianliang/server.env（见 deploy/server.env.example）、导入公共资料（见 HANDOFF.md）。
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
HOST=${DEPLOY_HOST:-bianliang-server}
APP=/srv/bianliang
cd "$ROOT"

if [[ "${1:-}" == "--rollback" ]]; then
  ssh "$HOST" "sudo bash -s" <<EOF
set -euo pipefail
current=\$(readlink -f $APP/current)
previous=\$(ls -1dt $APP/releases/*/ | sed 's#/\$##' | grep -vx "\$current" | head -1)
[[ -n "\$previous" ]] || { echo "没有上一版可回退" >&2; exit 1; }
ln -sfn "\$previous" $APP/current.next && mv -T $APP/current.next $APP/current
systemctl restart bianliang-api bianliang-worker
echo "已回退到 \$(cat $APP/current/REVISION)"
EOF
  exit 0
fi

if [[ -n "$(git status --porcelain -- server frontend deploy)" ]]; then
  echo "server/、frontend/ 或 deploy/ 有未提交的改动，先提交再发布。" >&2
  exit 1
fi
revision=$(git rev-parse --short HEAD)
release="$APP/releases/$(date +%Y%m%d-%H%M%S)-$revision"

echo "== 打包前端（${revision}）"
(cd frontend && npm run build >/dev/null)

echo "== 上传新版本到 $HOST:$release"
# 和当前版本相同的文件用硬链接，只传改动部分。
server_link=--checksum dist_link=--checksum
if ssh "$HOST" "test -d $APP/current"; then
  server_link="--link-dest=$APP/current/server/" dist_link="--link-dest=$APP/current/frontend/dist/"
fi
ssh "$HOST" "mkdir -p $release/server $release/frontend/dist $release/deploy"
rsync -az "$server_link" --exclude '__pycache__' --exclude 'tests/' server/ "$HOST:$release/server/"
rsync -az "$dist_link" frontend/dist/ "$HOST:$release/frontend/dist/"
rsync -az deploy/ "$HOST:$release/deploy/"
echo "$revision" | ssh "$HOST" "cat > $release/REVISION"

echo "== 安装依赖、备份、迁移、切换、重启"
ssh "$HOST" "sudo bash -s" <<EOF
set -euo pipefail
[[ -f /etc/bianliang/server.env ]] || { echo "缺少 /etc/bianliang/server.env" >&2; exit 1; }
run_app() { sudo -u bianliang bash -c 'set -a; . /etc/bianliang/server.env; set +a; cd "\$0" && exec "\$@"' "\$@"; }

[[ -x $APP/venv/bin/python ]] || python3.13 -m venv $APP/venv
$APP/venv/bin/pip install -q --disable-pip-version-check -i https://mirrors.cloud.tencent.com/pypi/simple -r $release/server/requirements.txt

sudo -u bianliang bash -c 'umask 077; pg_dump -Fc -d bianliang -f /var/backups/bianliang/before-deploy-\$(date +%Y%m%d-%H%M%S).dump'
run_app $release/server $APP/venv/bin/python -m alembic upgrade head

install -m 644 $release/deploy/bianliang-api.service $release/deploy/bianliang-worker.service \
  $release/deploy/bianliang-daily.service $release/deploy/bianliang-daily.timer /etc/systemd/system/
install -m 644 $release/deploy/Caddyfile /etc/caddy/Caddyfile
( set -a; . /etc/caddy/site.env; set +a; out=$(caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1) || { echo "\$out" >&2; exit 1; } )

ln -sfn $release $APP/current.next && mv -T $APP/current.next $APP/current
systemctl daemon-reload
systemctl enable -q bianliang-api bianliang-worker bianliang-daily.timer caddy
systemctl restart bianliang-api bianliang-worker
systemctl start bianliang-daily.timer
systemctl reload-or-restart caddy

for i in \$(seq 1 30); do curl -fsS -m 2 http://127.0.0.1:8027/api/v2/health >/dev/null 2>&1 && break; sleep 1; done
curl -fsS -m 5 http://127.0.0.1:8027/api/v2/health >/dev/null
heads=\$(run_app $release/server $APP/venv/bin/python -m alembic heads | awk '{print \$1}')
now=\$(run_app $release/server $APP/venv/bin/python -m alembic current 2>/dev/null | awk '{print \$1}')
[[ "\$now" == "\$heads" ]] || { echo "数据库版本 \$now 与代码 \$heads 不一致" >&2; exit 1; }
items=\$(curl -fsS -m 10 'http://127.0.0.1:8027/api/v2/catalog?limit=1' | python3 -c 'import json,sys; print(json.load(sys.stdin)["total"])')
(( items > 0 )) || { echo "资料目录为空：先导入公共资料（见 HANDOFF.md）" >&2; exit 1; }
systemctl is-active --quiet bianliang-api bianliang-worker caddy postgresql
echo "数据库 \${now}，资料 \$items 条，服务均在运行"

ls -1dt $APP/releases/*/ | tail -n +4 | xargs -r rm -rf
EOF
echo "== 已发布 $revision"
