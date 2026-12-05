#!/usr/bin/env bash
# 以前这个脚本会安装 Reflexio、改 crontab。那些步骤已去掉。
set -euo pipefail
cd "$(dirname "$0")"
echo "永久自学习安装已停用。不会改 crontab，也不会启动 Cognee / Reflexio。"
echo "改为前台运行模拟盘。停止: Ctrl+C"
exec python3 -m jadebot paper
