#!/usr/bin/env python3
"""旧的“自动学习”入口。

它以前只是把句子写进本地 sqlite，并不改变交易规则，也不能产生真实盈亏。
现在改为提示真正的命令，避免再被当成自进化交易系统。
"""


def main() -> int:
    print("auto_learn 已停用：它不会优化策略，也不会下单。")
    print("回测: python -m jadebot backtest")
    print("模拟盘: python -m jadebot paper")
    print("检查: python -m jadebot check")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
