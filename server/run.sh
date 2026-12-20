#!/usr/bin/env bash
# 本地启动服务端（开发用）/ run the server locally for development.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
exec python3 -m uvicorn app:app \
  --host "${WD_HOST:-0.0.0.0}" \
  --port "${WD_PORT:-8000}" \
  --log-level info
