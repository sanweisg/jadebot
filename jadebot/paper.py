"""Forward paper session.

The first run does not replay history. It records a signal on the latest
closed bar and fills that signal on a later poll, at that later bar's open.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from jadebot.engine import CostRisk, attach_signals, equity_at, new_state, queue_signals, step_bar, to_iso
from jadebot.strategies import get_strategy


def _path(root: Path, cfg: dict, key: str) -> Path:
    return Path(root) / cfg["paths"][key]


def _log(path: Path, message: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = pd.Timestamp.now(tz="UTC").isoformat()
    line = f"{stamp} {message}"
    print(line, flush=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def _append_trades(path: Path, trades: list[dict]) -> None:
    if not trades:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for trade in trades:
            handle.write(json.dumps(trade, ensure_ascii=False) + "\n")


def _json_ready(state: dict) -> dict:
    skip = {"events"}
    payload = {}
    for key, value in state.items():
        if key in skip:
            continue
        payload[key] = value
    return payload


def load_state(path: Path, cash: float) -> dict:
    if not path.exists():
        return new_state(cash)
    data = json.loads(path.read_text(encoding="utf-8"))
    state = new_state(cash)
    state.update(data)
    state["events"] = []
    state["live_orders_sent"] = False
    return state


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_json_ready(state), ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )


def _prepare(frames: dict[str, pd.DataFrame], strategy_fn, symbols: tuple[str, ...]) -> tuple[pd.DatetimeIndex, dict[str, pd.DataFrame]]:
    prepared = {symbol: attach_signals(frames[symbol], strategy_fn) for symbol in symbols}
    index = None
    for symbol in symbols:
        index = prepared[symbol].index if index is None else index.intersection(prepared[symbol].index)
    if index is None or len(index) == 0:
        raise RuntimeError("没有对齐的 K 线")
    return index.sort_values(), prepared


def _rows(prepared: dict[str, pd.DataFrame], symbols: tuple[str, ...], ts) -> dict[str, dict]:
    rows = {}
    for symbol in symbols:
        bar = prepared[symbol].loc[ts]
        rows[symbol] = {
            "open": float(bar["open"]),
            "high": float(bar["high"]),
            "low": float(bar["low"]),
            "close": float(bar["close"]),
            "desired": bool(bar["desired"]),
        }
    return rows


def run_once(root: Path, cfg: dict, *, strategy_fn=None, strategy_name: str | None = None) -> dict:
    root = Path(root)
    params = CostRisk.from_config(cfg)
    name = strategy_name or cfg["strategy"]
    fn = strategy_fn or get_strategy(name)
    from jadebot.data import load_local_klines

    frames = load_local_klines(root, cfg)
    index, prepared = _prepare(frames, fn, params.symbols)
    latest = index[-1]
    state_path = _path(root, cfg, "state_file")
    log_path = _path(root, cfg, "agent_log")
    trade_path = _path(root, cfg, "trade_log")
    state = load_state(state_path, params.start_balance)
    state["events"] = []
    state["live_orders_sent"] = False
    if cfg.get("live", {}).get("enabled", False):
        _log(log_path, "配置里 live.enabled 为 true，本进程仍只做模拟盘，不会发单。")

    new_trades: list[dict] = []
    if not state.get("initialized"):
        rows = _rows(prepared, params.symbols, latest)
        state["initialized"] = True
        state["strategy"] = name if strategy_fn is None else "custom"
        queue_signals(state, latest, rows, params)
        state["last_processed"] = to_iso(latest)
        state["last_equity"] = equity_at(state, {s: rows[s]["close"] for s in rows})
        _log(
            log_path,
            f"模拟盘开始 strategy={state['strategy']} bar={state['last_processed']} "
            "不回放历史。有信号也要等下一根开盘才记纸面成交。",
        )
    else:
        last = pd.Timestamp(state["last_processed"])
        if last.tzinfo is None:
            last = last.tz_localize("UTC")
        fresh = [ts for ts in index if ts > last]
        if not fresh:
            _log(log_path, f"无新K线 last={state['last_processed']}")
        before = len(state["trades"])
        for ts in fresh:
            step_bar(state, ts, _rows(prepared, params.symbols, ts), params, allow_signals=True)
        new_trades = state["trades"][before:]
        for event in state["events"]:
            if event["type"] == "open":
                _log(
                    log_path,
                    f"纸面开仓 {event['symbol']} qty={event['qty']:.8f} "
                    f"price={event['price']:.4f} fee={event['fee']:.4f}",
                )
            elif event["type"] == "close":
                _log(
                    log_path,
                    f"纸面平仓 {event['symbol']} reason={event['reason']} "
                    f"pnl={event['pnl']:.4f} price={event['exit_price']:.4f}",
                )
        if state["halted"]:
            _log(log_path, f"已停机 {state['halt_reason']} equity={state['last_equity']:.4f}")
        _append_trades(trade_path, new_trades)

    state["events"] = []
    save_state(state_path, state)
    return {
        "state": state,
        "new_trades": new_trades,
        "latest_bar": to_iso(latest),
        "live_orders_sent": False,
    }
