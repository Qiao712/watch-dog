#!/usr/bin/env bash
# 在远程服务器上安装并启动 WatchDog 服务端（需要 root）。
# Install & start the WatchDog server on the remote host (run as root).
set -euo pipefail

APP_DIR="${APP_DIR:-/root/watch-dog}"
UNIT_PATH="/etc/systemd/system/watch-dog-server.service"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请使用 root 运行 / run as root" >&2
  exit 1
fi
if [[ ! -f "$APP_DIR/.env" ]]; then
  echo "缺少 $APP_DIR/.env，请先根据 server/.env.example 创建。" >&2
  exit 1
fi

if systemctl is-active --quiet watch-dog-server.service; then
  :
elif ss -ltnp 2>/dev/null | grep -q ':8000 '; then
  echo "端口 8000 已被其他进程占用，请先停止：" >&2
  ss -ltnp 2>/dev/null | grep ':8000 ' >&2 || true
  exit 1
fi

sed "s|/root/watch-dog|$APP_DIR|g" \
  "$APP_DIR/deploy/watch-dog-server.service" > "$UNIT_PATH"
chmod 0644 "$UNIT_PATH"

systemctl daemon-reload
systemctl enable watch-dog-server.service >/dev/null
systemctl restart watch-dog-server.service
sleep 2
systemctl --no-pager --lines=20 status watch-dog-server.service
