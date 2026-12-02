#!/usr/bin/env bash
# Start the bike-rack CA API and worker against the userspace PG/Redis.
# Reproducible entry point for the task workflow.
set -euo pipefail

RUNTIME=/home/node/runtime
PY=/opt/solo2611/python/bin/python
BACKEND=/workspace/backend
LOGDIR="$RUNTIME/logs"
mkdir -p "$LOGDIR"

# Load app environment (JWT secret, demo password, DATABASE_URL, REDIS_URL).
set -a
# shellcheck disable=SC1091
source /workspace/.env
set +a

export PATH="/opt/solo2611/python/bin:$PATH"

# Ensure infra is running (idempotent).
if ! /usr/bin/redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
  "$RUNTIME/bin/redis-server" "$RUNTIME/redis.conf"
  sleep 1
fi
PGBIN="$RUNTIME/root-pg/usr/lib/postgresql/15/bin"
if ! "$PGBIN/pg_ctl" -D "$RUNTIME/pgdata" status >/dev/null 2>&1; then
  "$PGBIN/pg_ctl" -D "$RUNTIME/pgdata" -l "$RUNTIME/pg.log" -w start
  sleep 1
fi

# API on the documented direct port 19304 and the gateway port 18304.
# (No nginx/docker in this container; a second uvicorn on 18304 serves the
# same app so the README's gateway curl examples work unchanged.)
start_api() {
  local port="$1" pidfile="$2"
  if [ ! -f "$RUNTIME/$pidfile" ] || ! kill -0 "$(cat "$RUNTIME/$pidfile")" 2>/dev/null; then
    cd "$BACKEND"
    nohup "$PY" -m uvicorn src.app:app --host 127.0.0.1 --port "$port" \
      > "$LOGDIR/api-$port.log" 2>&1 &
    echo $! > "$RUNTIME/$pidfile"
    echo "api :$port pid $(cat "$RUNTIME/$pidfile")"
  fi
}
start_api 19304 api.pid
start_api 18304 api-18304.pid

# Background worker.
if [ ! -f "$RUNTIME/worker.pid" ] || ! kill -0 "$(cat "$RUNTIME/worker.pid")" 2>/dev/null; then
  cd "$BACKEND"
  nohup "$PY" -m src.worker > "$LOGDIR/worker.log" 2>&1 &
  echo $! > "$RUNTIME/worker.pid"
  echo "worker pid $(cat "$RUNTIME/worker.pid")"
fi

echo "waiting for API health..."
for i in $(seq 1 60); do
  if curl -fsS -m 2 http://127.0.0.1:19304/healthz >/dev/null 2>&1; then
    curl -fsS http://127.0.0.1:19304/healthz; echo
    exit 0
  fi
  sleep 1
done
echo "API did not become healthy; tail of api.log:" >&2
tail -40 "$LOGDIR/api.log" >&2
exit 1
