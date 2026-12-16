#!/usr/bin/env bash
# 把当前提交发布到公网服务器。新版本先放进独立目录，依赖、备份、迁移都成功后才切换；
# 切换后自检不过，自动切回原版本。
# 用法（仓库根目录）：deploy/deploy.sh             服务器默认用 ssh 别名 bianliang-server，可用 DEPLOY_HOST 指定。
# 回退到上一个发布成功的版本：deploy/deploy.sh --rollback    （只切代码，不回退数据库）
# 服务器第一次使用前：deploy/server_setup.sh、/etc/bianliang/server.env（见 deploy/server.env.example）、导入资料（见 HANDOFF.md）。
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
HOST=${DEPLOY_HOST:-bianliang-server}
APP=/srv/bianliang
cd "$ROOT"

# 以下远端脚本整段在服务器上执行（带引号的 heredoc，本机不展开任何变量）。
# 公共部分：切换到某个版本、重启并自检；自检通过返回 0。
read -r -d '' REMOTE_LIB <<'EOF' || true
set -euo pipefail
APP=/srv/bianliang
run_app() { sudo -u bianliang bash -c 'set -a; . /etc/bianliang/server.env; set +a; cd "$0" && exec "$@"' "$@"; }
switch_to() { ln -sfn "$1" "$APP/current.next" && mv -T "$APP/current.next" "$APP/current"; }
# 数据库可能比目标版本新（回退，或新版本迁移后自检失败切回）：第二个参数给出认得当前数据库版本的版本目录。
restart_and_check() {
  local release=$1 newest=${2:-$1}
  systemctl daemon-reload
  systemctl restart bianliang-api bianliang-worker
  for i in $(seq 1 30); do curl -fsS -m 2 http://127.0.0.1:8027/api/v2/health >/dev/null 2>&1 && break; sleep 1; done
  sleep 5
  for unit in bianliang-api bianliang-worker caddy postgresql; do
    systemctl is-active --quiet "$unit" || { echo "$unit 没有在运行" >&2; return 1; }
  done
  for unit in bianliang-api bianliang-worker; do
    [[ "$(systemctl show -p NRestarts --value "$unit")" == 0 ]] || { echo "$unit 启动后反复重启" >&2; return 1; }
  done
  curl -fsS -m 5 http://127.0.0.1:8027/api/v2/health >/dev/null || { echo "后端健康检查失败" >&2; return 1; }
  local heads now items
  heads=$(run_app "$release/server" "$APP/venv/bin/python" -m alembic heads | awk '{print $1}')
  now=$(run_app "$release/server" "$APP/venv/bin/python" -m alembic current 2>/dev/null | awk '{print $1}') \
    || now=$(run_app "$newest/server" "$APP/venv/bin/python" -m alembic current 2>/dev/null | awk '{print $1}') || true
  if [[ "$now" != "$heads" ]]; then
    # 只接受数据库比代码新、且代码的版本是数据库版本的前序（回退只切代码，不回退数据库）。
    run_app "$newest/server" "$APP/venv/bin/python" -c 'import sys
from alembic.config import Config
from alembic.script import ScriptDirectory
script = ScriptDirectory.from_config(Config("alembic.ini"))
sys.exit(sys.argv[1] not in {r.revision for r in script.iterate_revisions(sys.argv[2], "base")})' "$heads" "$now" 2>/dev/null \
      || { echo "数据库版本 ${now:-未知} 与代码 $heads 不一致" >&2; return 1; }
    echo "数据库版本 $now 比这个版本的代码（$heads）新，只切换了代码"
  fi
  items=$(curl -fsS -m 10 'http://127.0.0.1:8027/api/v2/catalog?limit=1' | python3 -c 'import json,sys; print(json.load(sys.stdin)["total"])')
  (( items > 0 )) || { echo "资料目录为空：先导入资料（见 HANDOFF.md）" >&2; return 1; }
  echo "数据库 $now，资料 $items 条，服务均在运行"
}
EOF

if [[ "${1:-}" == "--rollback" ]]; then
  ssh "$HOST" "sudo bash -s" <<EOF
$REMOTE_LIB
previous=\$(cat "\$APP/previous-good" 2>/dev/null || true)
[[ -n "\$previous" && -d "\$previous" ]] || { echo "没有记录上一个发布成功的版本" >&2; exit 1; }
current=\$(readlink -f "\$APP/current")
switch_to "\$previous"
restart_and_check "\$previous" "\$current"
echo "\$current" > "\$APP/previous-good"
echo "已回退到 \$(cat "\$APP/current/REVISION")"
EOF
  exit 0
fi

if [[ -n "$(git status --porcelain -- server frontend deploy)" ]]; then
  echo "server/、frontend/ 或 deploy/ 有未提交的改动，先提交再发布。" >&2
  exit 1
fi
revision=$(git rev-parse --short HEAD)
release="$APP/releases/$(date +%Y%m%d-%H%M%S)-${revision}"

echo "== 打包前端（${revision}）"
(cd frontend && npm run build >/dev/null)

echo "== 上传新版本到 ${HOST}:${release}"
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
ssh "$HOST" "sudo bash -s -- $release" <<EOF
$REMOTE_LIB
release=\$1
[[ -f /etc/bianliang/server.env ]] || { echo "缺少 /etc/bianliang/server.env" >&2; exit 1; }

[[ -x "\$APP/venv/bin/python" ]] || python3.13 -m venv "\$APP/venv"
"\$APP/venv/bin/pip" install -q --disable-pip-version-check -i https://mirrors.cloud.tencent.com/pypi/simple -r "\$release/server/requirements.txt"

sudo -u bianliang bash -c 'umask 077; pg_dump -Fc -d bianliang -f /var/backups/bianliang/before-deploy-\$(date +%Y%m%d-%H%M%S).dump'
run_app "\$release/server" "\$APP/venv/bin/python" -m alembic upgrade head

install -m 644 "\$release"/deploy/bianliang-{api,worker,daily,routes}.service "\$release"/deploy/bianliang-{daily,routes}.timer /etc/systemd/system/
install -m 644 "\$release/deploy/Caddyfile" /etc/caddy/Caddyfile
( set -a; . /etc/caddy/site.env; set +a
  out=\$(caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1) || { echo "\$out" >&2; exit 1; } )

previous=\$(readlink -f "\$APP/current" 2>/dev/null || true)
switch_to "\$release"
systemctl enable -q bianliang-api bianliang-worker bianliang-daily.timer bianliang-routes.timer caddy
systemctl start bianliang-daily.timer
systemctl start bianliang-routes.timer
systemctl reload-or-restart caddy
if ! restart_and_check "\$release"; then
  if [[ -n "\$previous" && -d "\$previous" ]]; then
    echo "新版本自检没通过，切回原版本 \$(cat "\$previous/REVISION" 2>/dev/null)" >&2
    switch_to "\$previous"
    restart_and_check "\$previous" "\$release" || echo "原版本也没有通过自检，请登录服务器查看" >&2
  fi
  exit 1
fi
[[ -n "\$previous" && "\$previous" != "\$release" ]] && echo "\$previous" > "\$APP/previous-good"

# 只保留最近 3 个版本，且不删上一个发布成功的版本。
keep=\$(cat "\$APP/previous-good" 2>/dev/null || true)
ls -1dt "\$APP"/releases/*/ | sed 's#/\$##' | tail -n +4 | { grep -vx "\$keep" || true; } | xargs -r rm -rf
EOF
echo "== 已发布 ${revision}"
