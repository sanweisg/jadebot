"""Run the fixed rules on one window and on walk-forward folds."""

from __future__ import annotations

import hashlib
import json
import statistics
from pathlib import Path

import pandas as pd

from jadebot.data import ensure_klines
from jadebot.engine import CostRisk, attach_signals, buy_and_hold, run_window, to_iso
from jadebot.strategies import STRATEGIES, get_strategy, public_params, rules_zh


def _utc(value) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        return stamp.tz_localize("UTC")
    return stamp.tz_convert("UTC")


def iter_folds(start, end, warmup_days: int, fold_days: int) -> list[tuple[int, pd.Timestamp, pd.Timestamp]]:
    cursor = _utc(start) + pd.Timedelta(days=int(warmup_days))
    end = _utc(end)
    folds = []
    number = 0
    while cursor < end:
        fold_end = min(cursor + pd.Timedelta(days=int(fold_days)), end)
        if fold_end > cursor:
            folds.append((number, cursor, fold_end))
        cursor = fold_end
        number += 1
    return folds


def walk_forward_stats(folds: list[dict]) -> dict:
    returns = [float(item["return_pct"]) for item in folds]
    drawdowns = [float(item["max_drawdown_pct"]) for item in folds]
    count = len(folds)
    return {
        "folds": count,
        "mean_fold_return_pct": (sum(returns) / count) if count else 0.0,
        "median_fold_return_pct": statistics.median(returns) if returns else 0.0,
        "folds_positive": sum(1 for value in returns if value > 0),
        "mean_fold_max_dd_pct": (sum(drawdowns) / count) if count else 0.0,
        "worst_fold_max_dd_pct": max(drawdowns) if drawdowns else 0.0,
        "total_oos_trades": int(sum(int(item["trades"]) for item in folds)),
    }


def evaluate_gates(stats: dict, gates: dict) -> tuple[bool, list[str]]:
    reasons = []
    count = int(stats.get("folds") or 0)
    if count <= 0:
        return False, ["没有样本外折段"]
    mean_return = float(stats["mean_fold_return_pct"])
    minimum_mean = float(gates["min_mean_fold_return"])
    if not mean_return > minimum_mean:
        reasons.append(
            f"样本外平均折段收益 {mean_return:.6f} 没有高于 {minimum_mean:.6f}"
        )
    positive = int(stats["folds_positive"])
    ratio = positive / count
    minimum_ratio = float(gates["min_positive_fold_ratio"])
    if ratio < minimum_ratio:
        reasons.append(
            f"正收益折段 {positive}/{count}，比例 {ratio:.3f} 低于 {minimum_ratio:.3f}"
        )
    trades = int(stats["total_oos_trades"])
    minimum_trades = int(gates["min_oos_trades"])
    if trades < minimum_trades:
        reasons.append(f"样本外交易 {trades} 笔，少于 {minimum_trades}")
    worst = float(stats["worst_fold_max_dd_pct"])
    maximum_dd = float(gates["max_worst_fold_drawdown"])
    if worst > maximum_dd:
        reasons.append(f"最差折段回撤 {worst:.6f} 超过 {maximum_dd:.6f}")
    return (not reasons), reasons


def _public_period(summary: dict) -> dict:
    return {key: summary[key] for key in (
        "start_balance",
        "end_balance",
        "return_pct",
        "max_drawdown_pct",
        "trades",
        "win_rate",
        "avg_trade_pnl",
        "total_fees",
        "halted",
        "halt_reason",
    )}


def _fingerprint(frames: dict[str, pd.DataFrame], symbols: list[str], start, end) -> str:
    digest = hashlib.sha256()
    start = _utc(start)
    end = _utc(end)
    for symbol in symbols:
        frame = frames[symbol]
        window = frame.loc[(frame.index >= start) & (frame.index < end)]
        digest.update(symbol.encode())
        digest.update(str(len(window)).encode())
        digest.update(str(window.index[0]).encode())
        digest.update(str(window.index[-1]).encode())
        digest.update(f"{float(window['close'].iloc[0]):.8f}".encode())
        digest.update(f"{float(window['close'].iloc[-1]):.8f}".encode())
        digest.update(f"{float(window['close'].sum()):.4f}".encode())
    return digest.hexdigest()[:16]


def run_backtest(root: Path, cfg: dict, *, refresh: bool = False, allow_network: bool = True) -> dict:
    root = Path(root)
    params = CostRisk.from_config(cfg)
    start = _utc(cfg["backtest"]["start"])
    end = _utc(cfg["backtest"]["end"])
    raw_frames = ensure_klines(
        root, cfg, start, end, refresh=refresh, allow_network=allow_network
    )
    folds = iter_folds(
        start,
        end,
        int(cfg["backtest"]["warmup_days"]),
        int(cfg["backtest"]["fold_days"]),
    )
    names = list(cfg.get("strategies_to_test") or STRATEGIES)
    strategies = {}
    trade_dir = root / cfg["paths"]["report_dir"]
    trade_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        print(f"回测 {name}", flush=True)
        fn = get_strategy(name)
        frames = {symbol: attach_signals(frame, fn) for symbol, frame in raw_frames.items()}
        full = run_window(frames, params, start, end)
        fold_rows = []
        for number, fold_start, fold_end in folds:
            summary = run_window(frames, params, fold_start, fold_end)
            public = _public_period(summary)
            public.update({
                "fold": number,
                "test_start": to_iso(fold_start),
                "test_end": to_iso(fold_end),
            })
            fold_rows.append(public)
        stats = walk_forward_stats(fold_rows)
        passed, reasons = evaluate_gates(stats, cfg["gates"])
        trades_path = trade_dir / f"trades_{name}_full.json"
        trades_path.write_text(
            json.dumps(full["trade_list"], ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        strategies[name] = {
            "full_period": _public_period(full),
            "walk_forward": stats,
            "folds": fold_rows,
            "passed_gates": passed,
            "gate_reasons": reasons,
            "full_trades_file": str(trades_path.relative_to(root)),
        }
    benchmark = buy_and_hold(raw_frames, params, start, end)
    passed_names = [name for name, item in strategies.items() if item["passed_gates"]]
    if not passed_names:
        chosen = None
        reason = (
            "没有策略通过样本外门槛（样本外平均收益大于 0、至少一半折段为正、"
            "样本外交易数达到门槛、最差折段回撤不超过上限）。不要实盘。"
        )
    else:
        chosen = max(
            passed_names,
            key=lambda name: strategies[name]["walk_forward"]["mean_fold_return_pct"],
        )
        reason = (
            f"{chosen} 通过了本次样本外门槛。这不是实盘许可。"
            "本仓库的下单传输仍然关闭。"
        )
    window = raw_frames[params.symbols[0]]
    window = window.loc[(window.index >= start) & (window.index < end)]
    return {
        "generated_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "symbols": list(params.symbols),
        "timeframe": cfg["timeframe"],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "bars": int(len(window)),
        "first_bar": to_iso(window.index[0]),
        "last_bar": to_iso(window.index[-1]),
        "data_fingerprint": _fingerprint(raw_frames, list(params.symbols), start, end),
        "costs": {
            "fee_rate": params.fee_rate,
            "slippage_rate": params.slippage_rate,
            "note": "单边手续费 + 单边滑点。买入价乘 (1+滑点)，卖出价乘 (1-滑点)。信号用收盘，下一根开盘成交。",
        },
        "risk": {
            "position_cap": params.position_cap,
            "max_open_positions": params.max_open_positions,
            "stop_loss": params.stop_loss,
            "max_drawdown": params.max_drawdown,
            "start_balance": params.start_balance,
        },
        "gates": cfg["gates"],
        "rules": rules_zh(),
        "params": public_params(),
        "warmup_days": int(cfg["backtest"]["warmup_days"]),
        "fold_days": int(cfg["backtest"]["fold_days"]),
        "buy_hold": benchmark,
        "strategies": strategies,
        "selection": {"chosen": chosen, "reason": reason},
    }
