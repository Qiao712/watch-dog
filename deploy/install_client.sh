#!/usr/bin/env bash
# 安装并启动 WatchDog 客户端（systemd 用户服务，无需 root）。
# Install & start the WatchDog client as a systemd user service.
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SERVICE_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_NAME="watch-dog-client.service"

if [[ ! -f "$APP_DIR/client/config.json" ]]; then
  echo "缺少 $APP_DIR/client/config.json" >&2
  echo "请先复制 client/config.example.json 为 client/config.json 并填写 token。" >&2
  exit 1
fi

mkdir -p "$SERVICE_DIR"
sed "s|%h/watch-dog|$APP_DIR|g" \
  "$APP_DIR/deploy/watch-dog-client.service" > "$SERVICE_DIR/$UNIT_NAME"

systemctl --user daemon-reload
systemctl --user enable "$UNIT_NAME" >/dev/null
systemctl --user restart "$UNIT_NAME"
sleep 2
systemctl --user --no-pager --lines=15 status "$UNIT_NAME"
