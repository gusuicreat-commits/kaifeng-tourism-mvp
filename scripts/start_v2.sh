#!/bin/zsh
set -euo pipefail

ROOT=${0:A:h:h}
runtime="$ROOT/.runtime"
python="$ROOT/.venv/bin/python"
pg_bin=${PG_BIN:-/opt/homebrew/opt/postgresql@16/bin}

for port in 8027 5178; do
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    print -u2 -- "$port 端口已被占用（可能演示环境已在运行）"
    exit 1
  fi
done

mkdir -p "$runtime"
if ! "$pg_bin/pg_isready" -q -h 127.0.0.1 -p 5433; then
  mkdir -p "$runtime/pgsock"
  "$pg_bin/pg_ctl" -D "$runtime/pgdata" -l "$runtime/pg.log" \
    -o "-p 5433 -k '$runtime/pgsock' -c listen_addresses=127.0.0.1" -w start
fi

(
  if [[ -f "$ROOT/.env" ]]; then
    set -a
    if ! source "$ROOT/.env" >/dev/null 2>&1; then
      print -u2 -- '读取启动配置失败'
      exit 1
    fi
    set +a
  fi
  export BL_DATABASE_URL="${BL_DATABASE_URL:-postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_demo}"
  # 账号：本机演示走 HTTP，用 development（Cookie 不带 Secure）；防跨站只认下面这个前端地址，请从它打开。
  export BL_AUTH_ENV="${BL_AUTH_ENV:-development}"
  # 演示环境默认关闭注册（用户 11-29 要求）；要开放时启动前设 BL_REGISTRATION=open。
  export BL_REGISTRATION="${BL_REGISTRATION:-closed}"
  # 局域网分享：BL_LAN_HOST=本机局域网 IP 时前端对局域网开放（后端仍只听本机，经前端代理），
  # 防跨站与邮件链接都改用这个地址，本机也请从它打开。不设时与原来一样只在本机可用。
  lan_host="${BL_LAN_HOST:-}"
  # BL_LAN_HOST=auto：自动用当前网络的 IP（换网络后重启即可，不用手动查）；另放行本机固定局域网名 <电脑名>.local，
  # 换网络时这个名字不变（校园网通常屏蔽局域网广播，用不了，就用 IP）。
  lan_name=""
  if [[ "$lan_host" == auto ]]; then
    lan_host="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)"
    [[ -n "$lan_host" ]] || { print -u2 -- "没找到局域网 IP，请确认已连上 Wi-Fi 或热点"; exit 1; }
    lan_name="${(L)$(scutil --get LocalHostName 2>/dev/null || true)}"
    # 换网络后 IP 会变：放行同端口的内网 IP 与 .local（仅 HTTP 演示），服务不用重启，换成新地址打开即可。
    # tunnel：临时公网测试用 Cloudflare Quick Tunnel（cloudflared tunnel --url http://localhost:5178）时放行它的 https 地址。
  export BL_EXTRA_ORIGINS="${BL_EXTRA_ORIGINS:-lan,tunnel}"
  fi
  # 局域网分享用打包后的前端（vite preview，同样代理 /api/v2）：开发模式要逐个下载几十个未压缩的源文件，走校园网很卡。
  # 改了前端要重启（重新打包）才生效。
  frontend_cmd=(npm run dev)
  if [[ -n "$lan_host" ]]; then
    export BL_PUBLIC_BASE_URL="${BL_PUBLIC_BASE_URL:-http://$lan_host:5178}"
    if ! (cd "$ROOT/frontend" && npm run build >"$runtime/start-frontend-build.log" 2>&1); then
      print -u2 -- "前端打包失败，请查看 $runtime/start-frontend-build.log"
      exit 1
    fi
    frontend_cmd=(npx vite preview --host :: --port 5178 --strictPort --configLoader runner)
  fi
  export BL_PUBLIC_BASE_URL="${BL_PUBLIC_BASE_URL:-http://127.0.0.1:5178}"

  service_pids=()
  cleanup() {
    for pid in "${service_pids[@]}"; do
      kill -TERM -- "-$pid" 2>/dev/null || kill -TERM -- "$pid" 2>/dev/null || true
    done
    wait "${service_pids[@]}" 2>/dev/null || true
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM

  start_service() {
    local name=$1 directory=$2
    shift 2
    (
      cd "$directory"
      exec "$python" -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$@"
    ) >"$runtime/start-$name.log" 2>&1 &
    service_pids+=("$!")
  }

  services_running() {
    for pid in "${service_pids[@]}"; do
      kill -0 -- "$pid" 2>/dev/null || return 1
    done
  }

  wait_for_url() {
    local url=$1 log=$2
    local deadline=$(( SECONDS + 30 ))
    while services_running && (( SECONDS < deadline )); do
      if curl --noproxy '*' -fsS --max-time 2 "$url" >/dev/null 2>&1; then
        return 0
      fi
      sleep 1
    done
    print -u2 -- "启动失败，请查看 $runtime/start-$log.log 和其他启动日志。"
    return 1
  }

  start_service api "$ROOT/server" "$python" -m uvicorn bianliang.main:app --host 127.0.0.1 --port 8027
  start_service worker "$ROOT/server" "$python" -m bianliang.jobs.worker --worker-id local
  start_service frontend "$ROOT/frontend" env FRONTEND_PORT=5178 BACKEND_V2_PORT=8027 "${frontend_cmd[@]}"
  wait_for_url http://127.0.0.1:8027/api/v2/health api
  wait_for_url http://127.0.0.1:5178/ frontend
  print -- "打开 $BL_PUBLIC_BASE_URL/"
  [[ -n "$lan_name" ]] && print -- "热点或家里 Wi-Fi 上也可以用固定名字（校园网通常不行）：http://$lan_name.local:5178/"

  while services_running; do
    sleep 1
  done
  print -u2 -- "服务已退出，请查看 $runtime/start-*.log。"
  exit 1
)
