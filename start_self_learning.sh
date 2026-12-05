#!/usr/bin/env bash
# 只启动模拟盘。不启动 Cognee / Reflexio，不改 crontab，不发实盘单。
set -euo pipefail
cd "$(dirname "$0")"
echo "JadeBot 模拟盘。实盘下单是关着的。"
echo "停止: Ctrl+C"
exec python3 -m jadebot paper
