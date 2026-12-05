#!/usr/bin/env python3
"""随机盈亏模拟已经删除。

直接运行本文件时，只做一轮模拟盘（公开 K 线、纸面成交、不发实盘单）。
回测请用 `python -m jadebot backtest`。
"""

from jadebot.cli import main

if __name__ == "__main__":
    print("随机盈亏模拟已移除。改为跑一轮模拟盘，不会向交易所发单。")
    raise SystemExit(main(["paper", "--once"]))
