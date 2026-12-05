#!/usr/bin/env bash
# 只安装本仓库模拟盘需要的 Python 包。不克隆 Cognee / Reflexio。
set -euo pipefail
cd "$(dirname "$0")"
python3 -m pip install -r requirements.txt
echo "安装完成。下一步:"
echo "  python3 -m jadebot check"
echo "  python3 -m jadebot backtest"
echo "  python3 -m jadebot paper --once"
