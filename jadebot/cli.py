"""Command line: backtest, paper, check."""

from __future__ import annotations

import argparse
import sys
import time
import unittest
from pathlib import Path

import pandas as pd

from jadebot import __version__


def load_config(path: Path) -> dict:
    import json

    cfg = json.loads(path.read_text(encoding="utf-8"))
    if cfg.get("timeframe") != "1h":
        raise ValueError("目前只支持 timeframe=1h")
    if not cfg.get("symbols"):
        raise ValueError("symbols 不能为空")
    live = cfg.setdefault("live", {})
    live.setdefault("enabled", False)
    live.setdefault("oos_gate_passed", False)
    live.setdefault("transmission_enabled", False)
    fee = float(cfg["costs"]["fee_rate"])
    slip = float(cfg["costs"]["slippage_rate"])
    if fee < 0 or slip < 0:
        raise ValueError("手续费和滑点不能为负")
    cap = float(cfg["risk"]["position_cap"])
    stop = float(cfg["risk"]["stop_loss"])
    drawdown = float(cfg["risk"]["max_drawdown"])
    if not 0 < cap <= 1 or not 0 < stop < 1 or not 0 < drawdown < 1:
        raise ValueError("仓位上限、止损、最大回撤必须在 (0, 1) 内，仓位上限可以等于 1")
    return cfg


def resolve(argv_root: str | None, argv_config: str | None) -> tuple[Path, Path]:
    root = Path(argv_root).resolve() if argv_root else Path.cwd()
    if argv_config:
        config = Path(argv_config)
        if not config.is_absolute():
            config = root / config
    else:
        config = root / "config" / "paper.json"
    if not config.is_file():
        raise FileNotFoundError(f"找不到配置 {config}")
    return root, config


def _print_result(result: dict) -> None:
    print(result["selection"]["reason"])
    print(
        f"区间 {result['start']} → {result['end']}  "
        f"K线 {result['bars']}  指纹 {result['data_fingerprint']}"
    )
    for name, item in result["strategies"].items():
        full = item["full_period"]
        walk = item["walk_forward"]
        print(
            f"{name}: 全样本 {full['return_pct'] * 100:.2f}% "
            f"回撤 {full['max_drawdown_pct'] * 100:.2f}% "
            f"交易 {full['trades']} "
            f"样本外平均 {walk['mean_fold_return_pct'] * 100:.2f}% "
            f"正折段 {walk['folds_positive']}/{walk['folds']} "
            f"通过={item['passed_gates']}"
        )
    hold = result["buy_hold"]
    print(
        f"等权买入持有（扣成本）{hold['return_pct'] * 100:.2f}% "
        f"终值 {hold['end_balance']:.2f}"
    )


def cmd_backtest(args) -> int:
    from jadebot.backtest import run_backtest
    from jadebot.report_zh import write_reports

    root, config_path = resolve(args.root, args.config)
    cfg = load_config(config_path)
    result = run_backtest(
        root,
        cfg,
        refresh=args.refresh,
        allow_network=not args.offline,
    )
    md_path, json_path = write_reports(root, cfg, result)
    _print_result(result)
    print(f"报告 {md_path}")
    print(f"摘要 {json_path}")
    return 0


def cmd_paper(args) -> int:
    from jadebot.data import update_klines
    from jadebot.paper import run_once

    root, config_path = resolve(args.root, args.config)
    cfg = load_config(config_path)
    if cfg.get("mode") != "paper" or cfg.get("live", {}).get("enabled"):
        print("本命令只做模拟盘。配置里的实盘开关不会发单。")
    poll = max(5, int(cfg.get("paper", {}).get("poll_seconds", 300)))
    while True:
        if not args.offline:
            start = pd.Timestamp(cfg["backtest"]["start"], tz="UTC")
            end = pd.Timestamp.now(tz="UTC") + pd.Timedelta(hours=1)
            update_klines(root, cfg, start, end, allow_network=True)
        run_once(root, cfg)
        if args.once:
            return 0
        time.sleep(poll)


def cmd_check(_args) -> int:
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    suite = unittest.defaultTestLoader.discover(str(root / "tests"))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jadebot",
        description=f"JadeBot {__version__} 模拟盘与回测。默认不发送实盘订单。",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    backtest = sub.add_parser("backtest", help="拉公开K线并做全样本与样本外回测")
    backtest.add_argument("--root", default=None)
    backtest.add_argument("--config", default=None)
    backtest.add_argument("--offline", action="store_true", help="只用本地 K 线")
    backtest.add_argument("--refresh", action="store_true", help="忽略缓存，重新下载")
    backtest.set_defaults(func=cmd_backtest)

    paper = sub.add_parser("paper", help="模拟盘：轮询已收盘K线并记录纸面成交")
    paper.add_argument("--root", default=None)
    paper.add_argument("--config", default=None)
    paper.add_argument("--once", action="store_true", help="只处理一轮然后退出")
    paper.add_argument("--offline", action="store_true", help="不访问网络")
    paper.set_defaults(func=cmd_paper)

    check = sub.add_parser("check", help="跑自动检查：模拟盘能跑，且默认不发实盘单")
    check.set_defaults(func=cmd_check)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\n已停止")
        return 0
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
