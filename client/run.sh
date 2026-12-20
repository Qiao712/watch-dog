#!/usr/bin/env bash
# 本地启动客户端（开发用）/ run the client locally.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
CONFIG="${1:-config.json}"
exec python3 watchdog.py --config "$CONFIG"
