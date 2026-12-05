#!/usr/bin/env bash
# 模拟盘 / 回测菜单。不启动多 Agent 随机模拟，也不发实盘单。
set -euo pipefail
cd "$(dirname "$0")"

echo "JadeBot"
echo "1. 自动检查（模拟盘能跑、默认不发实盘单）"
echo "2. 回测"
echo "3. 模拟盘跑一轮"
echo "4. 模拟盘循环（Ctrl+C 停止）"
echo "0. 退出"
read -r -p "选项: " choice

case "$choice" in
  1) python3 -m jadebot check ;;
  2) python3 -m jadebot backtest ;;
  3) python3 -m jadebot paper --once ;;
  4) python3 -m jadebot paper ;;
  0) exit 0 ;;
  *) echo "无效选项" ; exit 1 ;;
esac
