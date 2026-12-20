#!/usr/bin/env bash
# 一键部署：本地推送 GitHub -> 远程 git pull -> 重启服务 -> 健康检查。
# One-command deploy: push to GitHub, pull on server, restart, health check.
set -euo pipefail

REMOTE="${REMOTE:-root@47.93.124.173}"
APP_DIR="${APP_DIR:-/root/watch-dog}"
BRANCH="${BRANCH:-main}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cd "$ROOT_DIR"

echo "==> 语法检查 / syntax check"
python3 -m py_compile server/app.py server/settings.py server/store.py \
  server/notifier.py server/monitor.py client/watchdog.py

echo "==> 推送到 GitHub / push to GitHub"
git push origin "$BRANCH"

echo "==> 远程拉取代码 / git pull on server"
ssh "$REMOTE" "set -e; cd '$APP_DIR'; git pull --ff-only origin '$BRANCH'"

echo "==> 重启服务 / restart service"
ssh "$REMOTE" "set -e; systemctl restart watch-dog-server.service; sleep 1; systemctl is-active watch-dog-server.service"

echo "==> 健康检查 / health check"
ssh "$REMOTE" "curl -fsS http://127.0.0.1:8000/api/health"
echo

echo "部署完成 / deploy finished"
