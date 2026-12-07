#!/usr/bin/env bash
# 新服务器一次性准备（Ubuntu 22.04 x86_64，腾讯云国内机房）。可重复执行。
# 用法：ssh <服务器> 'sudo BL_SITE=<公网IP或已备案域名> bash -s' < deploy/server_setup.sh
# 云控制台的防火墙也要放行 TCP 22、80、443。
set -euo pipefail
: "${BL_SITE:?需要 BL_SITE=服务器公网 IP 或域名}"
export DEBIAN_FRONTEND=noninteractive
NODE_VERSION=v22.12.0
APP=/srv/bianliang

# 2GB 内存的小机器：加 2GB 交换空间，避免安装依赖或多人同时排行程时内存耗尽。
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# PostgreSQL 16 用腾讯云的 PostgreSQL 官方源镜像；Python 3.13 用 deadsnakes；Caddy 负责 HTTPS 证书。
install -d /usr/share/postgresql-common/pgdg
curl -fsSL https://mirrors.cloud.tencent.com/postgresql/repos/apt/ACCC4CF8.asc \
  -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc
echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://mirrors.cloud.tencent.com/postgresql/repos/apt jammy-pgdg main" \
  > /etc/apt/sources.list.d/pgdg.list
curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
apt-get update -q
apt-get install -y -q software-properties-common
add-apt-repository -y ppa:deadsnakes/ppa
apt-get update -q
apt-get install -y -q postgresql-16 python3.13 python3.13-venv caddy rsync

# 酒店推荐（飞猪官方命令行工具）需要 Node。
if [[ "$(/opt/node/bin/node --version 2>/dev/null || true)" != "$NODE_VERSION" ]]; then
  curl -fsSL "https://registry.npmmirror.com/-/binary/node/$NODE_VERSION/node-$NODE_VERSION-linux-x64.tar.xz" -o /tmp/node.tar.xz
  rm -rf /opt/node && mkdir -p /opt/node && tar -xJf /tmp/node.tar.xz -C /opt/node --strip-components=1 && rm /tmp/node.tar.xz
fi
ln -sf /opt/node/bin/node /usr/local/bin/node

# 目录与权限：发布目录和虚拟环境运行账号不可写；运行账号只能写 runtime；备份只有运行账号能读。
#   /srv/bianliang/releases/<版本>   代码（ubuntu 同步）     /srv/bianliang/current → 当前版本
#   /srv/bianliang/venv              Python 依赖（root）      /srv/bianliang/runtime   飞猪工具、邮件发件箱
#   /etc/bianliang/server.env        配置与密钥              /var/backups/bianliang   数据库备份
id bianliang >/dev/null 2>&1 || useradd --system --home "$APP/runtime" --shell /usr/sbin/nologin bianliang
usermod -d "$APP/runtime" bianliang
install -d -m 755 -o root -g root "$APP"
install -d -m 755 -o ubuntu -g ubuntu "$APP/releases"
install -d -m 750 -o bianliang -g bianliang "$APP/runtime"
install -d -m 700 -o bianliang -g bianliang /var/backups/bianliang
install -d -m 750 -o root -g bianliang /etc/bianliang
[[ -d "$APP/current" && ! -L "$APP/current" ]] && rmdir "$APP/current"

# 数据库只听本机；应用用同名系统账号免密连接（peer）。
sudo -u postgres psql -tAc "select 1 from pg_roles where rolname='bianliang'" | grep -q 1 \
  || sudo -u postgres createuser bianliang
sudo -u postgres psql -tAc "select 1 from pg_database where datname='bianliang'" | grep -q 1 \
  || sudo -u postgres createdb -O bianliang bianliang

# Caddy 读站点地址。
echo "BL_SITE=$BL_SITE" > /etc/caddy/site.env
install -d /etc/systemd/system/caddy.service.d
printf '[Service]\nEnvironmentFile=/etc/caddy/site.env\n' > /etc/systemd/system/caddy.service.d/site.conf
systemctl daemon-reload

# 本机防火墙：只开登录（22）和网页（80、443）。
ufw allow 22/tcp >/dev/null && ufw allow 80/tcp >/dev/null && ufw allow 443/tcp >/dev/null
ufw --force enable >/dev/null

echo "setup done: $(psql --version), $(python3.13 --version), node $(node --version), caddy $(caddy version | cut -d' ' -f1)"
