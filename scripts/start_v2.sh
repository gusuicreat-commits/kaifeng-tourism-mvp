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
  start_service frontend "$ROOT/frontend" env FRONTEND_PORT=5178 BACKEND_V2_PORT=8027 npm run dev
  wait_for_url http://127.0.0.1:8027/api/v2/health api
  wait_for_url http://127.0.0.1:5178/ frontend
  print -- '打开 http://127.0.0.1:5178/'

  while services_running; do
    sleep 1
  done
  print -u2 -- "服务已退出，请查看 $runtime/start-*.log。"
  exit 1
)
