"""Portfolio backtest and the shared fill model used by the paper agent.

Signal is known at the bar close. The fill happens at the next bar's open.
Stops use that next bar's low only after the open fill. Costs are charged
on every fill. Nothing here reads the future close to decide the fill price.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class CostRisk:
    fee_rate: float
    slippage_rate: float
    position_cap: float
    max_open_positions: int
    stop_loss: float
    max_drawdown: float
    start_balance: float
    symbols: tuple[str, ...]
    min_notional: float = 5.0

    @classmethod
    def from_config(cls, cfg: dict) -> "CostRisk":
        risk = cfg["risk"]
        return cls(
            fee_rate=float(cfg["costs"]["fee_rate"]),
            slippage_rate=float(cfg["costs"]["slippage_rate"]),
            position_cap=float(risk["position_cap"]),
            max_open_positions=int(risk["max_open_positions"]),
            stop_loss=float(risk["stop_loss"]),
            max_drawdown=float(risk["max_drawdown"]),
            start_balance=float(cfg["start_balance"]),
            symbols=tuple(cfg["symbols"]),
            min_notional=float(risk.get("min_notional", 5)),
        )


def to_iso(ts) -> str:
    if isinstance(ts, str):
        return ts
    stamp = pd.Timestamp(ts)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    else:
        stamp = stamp.tz_convert("UTC")
    return stamp.isoformat()


def new_state(cash: float) -> dict:
    cash = float(cash)
    return {
        "cash": cash,
        "positions": {},
        "pending": [],
        "peak_equity": cash,
        "halted": False,
        "halt_reason": "",
        "max_drawdown": 0.0,
        "fees": 0.0,
        "trades": [],
        "events": [],
        "last_processed": None,
        "initialized": False,
        "last_equity": cash,
        "live_orders_sent": False,
    }


def equity_at(state: dict, price_by_symbol: dict[str, float]) -> float:
    equity = float(state["cash"])
    for symbol, pos in state["positions"].items():
        equity += float(pos["qty"]) * float(price_by_symbol[symbol])
    return equity


def update_drawdown(state: dict, equity: float) -> float:
    if equity > float(state["peak_equity"]):
        state["peak_equity"] = float(equity)
    peak = float(state["peak_equity"])
    drawdown = (peak - equity) / peak if peak > 0 else 0.0
    if drawdown > float(state["max_drawdown"]):
        state["max_drawdown"] = float(drawdown)
    state["last_equity"] = float(equity)
    return drawdown


def _event(state: dict, payload: dict) -> None:
    state["events"].append(payload)


def open_position(state: dict, symbol: str, raw_open: float, ts, equity_snapshot: float, params: CostRisk) -> bool:
    if state["halted"] or symbol in state["positions"]:
        return False
    if len(state["positions"]) >= params.max_open_positions:
        return False
    raw_open = float(raw_open)
    if raw_open <= 0:
        return False
    px = raw_open * (1.0 + params.slippage_rate)
    budget = min(params.position_cap * float(equity_snapshot), float(state["cash"]))
    if budget < params.min_notional or px <= 0:
        return False
    notional = budget / (1.0 + params.fee_rate)
    fee = notional * params.fee_rate
    spent = notional + fee
    if spent > float(state["cash"]):
        scale = float(state["cash"]) / spent
        notional *= scale
        fee *= scale
        spent = float(state["cash"])
    qty = notional / px
    state["cash"] = float(state["cash"]) - spent
    state["fees"] = float(state["fees"]) + fee
    state["positions"][symbol] = {
        "qty": float(qty),
        "entry_price": float(px),
        "stop_price": float(px * (1.0 - params.stop_loss)),
        "entry_time": to_iso(ts),
        "entry_cost": float(spent),
        "entry_fee": float(fee),
    }
    _event(state, {
        "type": "open",
        "symbol": symbol,
        "time": to_iso(ts),
        "price": float(px),
        "qty": float(qty),
        "fee": float(fee),
    })
    return True


def close_position(state: dict, symbol: str, raw_price: float, ts, reason: str, params: CostRisk) -> dict | None:
    pos = state["positions"].pop(symbol, None)
    if pos is None:
        return None
    raw_price = float(raw_price)
    px = raw_price * (1.0 - params.slippage_rate)
    gross = float(pos["qty"]) * px
    fee = gross * params.fee_rate
    proceeds = gross - fee
    state["cash"] = float(state["cash"]) + proceeds
    state["fees"] = float(state["fees"]) + fee
    pnl = proceeds - float(pos["entry_cost"])
    trade = {
        "symbol": symbol,
        "entry_time": pos["entry_time"],
        "exit_time": to_iso(ts),
        "entry_price": float(pos["entry_price"]),
        "exit_price": float(px),
        "qty": float(pos["qty"]),
        "pnl": float(pnl),
        "fees": float(pos["entry_fee"]) + float(fee),
        "reason": reason,
    }
    state["trades"].append(trade)
    _event(state, {"type": "close", **trade})
    return trade


def queue_signals(state: dict, ts, rows: dict[str, dict], params: CostRisk) -> None:
    if state["halted"]:
        return
    prices = {symbol: float(row["close"]) for symbol, row in rows.items()}
    equity = equity_at(state, prices)
    queued = {(item["symbol"], item["side"]) for item in state["pending"]}
    for symbol in params.symbols:
        row = rows.get(symbol)
        if row is None:
            continue
        want = bool(row["desired"])
        held = symbol in state["positions"]
        if want and not held and (symbol, "buy") not in queued:
            state["pending"].append({
                "symbol": symbol,
                "side": "buy",
                "signal_time": to_iso(ts),
                "equity_snapshot": float(equity),
            })
        elif (not want) and held and (symbol, "sell") not in queued:
            state["pending"].append({
                "symbol": symbol,
                "side": "sell",
                "signal_time": to_iso(ts),
            })


def step_bar(state: dict, ts, rows: dict[str, dict], params: CostRisk, allow_signals: bool) -> None:
    """Fill yesterday's orders at this open, then apply stops, then mark the close."""
    pending = state["pending"]
    state["pending"] = []
    for order in pending:
        if order["side"] != "sell":
            continue
        symbol = order["symbol"]
        row = rows.get(symbol)
        if row is None or symbol not in state["positions"]:
            continue
        close_position(state, symbol, float(row["open"]), ts, "signal", params)
    for order in pending:
        if order["side"] != "buy" or state["halted"]:
            continue
        symbol = order["symbol"]
        row = rows.get(symbol)
        if row is None:
            continue
        open_position(
            state,
            symbol,
            float(row["open"]),
            ts,
            float(order["equity_snapshot"]),
            params,
        )
    for symbol in list(state["positions"]):
        row = rows[symbol]
        pos = state["positions"][symbol]
        bar_open = float(row["open"])
        bar_low = float(row["low"])
        stop = float(pos["stop_price"])
        if bar_low <= stop:
            raw = bar_open if bar_open <= stop else stop
            close_position(state, symbol, raw, ts, "stop", params)
    prices = {symbol: float(row["close"]) for symbol, row in rows.items()}
    drawdown = update_drawdown(state, equity_at(state, prices))
    if not state["halted"] and drawdown >= params.max_drawdown:
        state["halted"] = True
        state["halt_reason"] = f"max_drawdown:{drawdown:.4f}"
        for symbol in list(state["positions"]):
            close_position(state, symbol, float(rows[symbol]["close"]), ts, "max_drawdown", params)
        update_drawdown(state, float(state["cash"]))
    if allow_signals and not state["halted"]:
        queue_signals(state, ts, rows, params)
    state["last_processed"] = to_iso(ts)


def flatten_at_close(state: dict, ts, rows: dict[str, dict], params: CostRisk, reason: str = "window_end") -> None:
    for symbol in list(state["positions"]):
        close_position(state, symbol, float(rows[symbol]["close"]), ts, reason, params)
    state["pending"] = []
    update_drawdown(state, float(state["cash"]))


def summarize(state: dict, start_balance: float) -> dict:
    trades = state["trades"]
    wins = sum(1 for trade in trades if trade["pnl"] > 0)
    end_balance = float(state["cash"])
    pnl_sum = sum(float(trade["pnl"]) for trade in trades)
    if state["positions"]:
        raise RuntimeError("回测结束时仍有持仓，账本不闭合")
    if trades and abs(pnl_sum - (end_balance - float(start_balance))) > 1e-4:
        raise RuntimeError(
            f"盈亏加总与期末现金不一致: pnl={pnl_sum} delta={end_balance - start_balance}"
        )
    return {
        "start_balance": float(start_balance),
        "end_balance": end_balance,
        "return_pct": (end_balance / float(start_balance) - 1.0) if start_balance else 0.0,
        "max_drawdown_pct": float(state["max_drawdown"]),
        "trades": len(trades),
        "win_rate": (wins / len(trades)) if trades else 0.0,
        "avg_trade_pnl": (pnl_sum / len(trades)) if trades else 0.0,
        "total_fees": float(state["fees"]),
        "halted": bool(state["halted"]),
        "halt_reason": state["halt_reason"],
        "trade_list": trades,
    }


def _rows_at(frames: dict[str, pd.DataFrame], symbols: tuple[str, ...], ts) -> dict[str, dict]:
    rows = {}
    for symbol in symbols:
        bar = frames[symbol].loc[ts]
        rows[symbol] = {
            "open": float(bar["open"]),
            "high": float(bar["high"]),
            "low": float(bar["low"]),
            "close": float(bar["close"]),
            "desired": bool(bar["desired"]),
        }
    return rows


def run_window(
    frames: dict[str, pd.DataFrame],
    params: CostRisk,
    trade_start,
    trade_end,
) -> dict:
    start = pd.Timestamp(trade_start)
    end = pd.Timestamp(trade_end)
    if start.tzinfo is None:
        start = start.tz_localize("UTC")
    if end.tzinfo is None:
        end = end.tz_localize("UTC")
    index = None
    for symbol in params.symbols:
        symbol_index = frames[symbol].index
        symbol_index = symbol_index[(symbol_index >= start) & (symbol_index < end)]
        index = symbol_index if index is None else index.intersection(symbol_index)
    if index is None or len(index) == 0:
        state = new_state(params.start_balance)
        return summarize(state, params.start_balance)
    index = index.sort_values()
    state = new_state(params.start_balance)
    last = index[-1]
    for ts in index:
        rows = _rows_at(frames, params.symbols, ts)
        step_bar(state, ts, rows, params, allow_signals=ts != last)
        if ts == last:
            flatten_at_close(state, ts, rows, params, "window_end")
    return summarize(state, params.start_balance)


def attach_signals(frame: pd.DataFrame, strategy_fn) -> pd.DataFrame:
    out = frame.copy()
    signal = strategy_fn(out).reindex(out.index).fillna(False).astype(bool)
    out["desired"] = signal.to_numpy(dtype=bool)
    return out


def buy_and_hold(frames: dict[str, pd.DataFrame], params: CostRisk, trade_start, trade_end) -> dict:
    """Equal-weight spot hold. Not a strategy candidate and not risk-halted."""
    start = pd.Timestamp(trade_start)
    end = pd.Timestamp(trade_end)
    if start.tzinfo is None:
        start = start.tz_localize("UTC")
    if end.tzinfo is None:
        end = end.tz_localize("UTC")
    index = None
    for symbol in params.symbols:
        symbol_index = frames[symbol].index
        symbol_index = symbol_index[(symbol_index >= start) & (symbol_index < end)]
        index = symbol_index if index is None else index.intersection(symbol_index)
    index = index.sort_values()
    first, last = index[0], index[-1]
    cash = 0.0
    budget = params.start_balance / len(params.symbols)
    raw = {}
    for symbol in params.symbols:
        raw_open = float(frames[symbol].loc[first, "open"])
        raw_close = float(frames[symbol].loc[last, "close"])
        first_close = float(frames[symbol].loc[first, "close"])
        px = raw_open * (1.0 + params.slippage_rate)
        notional = budget / (1.0 + params.fee_rate)
        qty = notional / px
        sell_px = raw_close * (1.0 - params.slippage_rate)
        gross = qty * sell_px
        fee = gross * params.fee_rate
        cash += gross - fee
        raw[symbol] = (raw_close / first_close) - 1.0 if first_close else 0.0
    return {
        "start_balance": float(params.start_balance),
        "end_balance": float(cash),
        "return_pct": float(cash) / float(params.start_balance) - 1.0,
        "raw_close_to_close": raw,
        "first_bar": to_iso(first),
        "last_bar": to_iso(last),
        "note": "各标的等权、一开始满仓、期末按收盘价卖出。不含止损和回撤停机。只作对照。",
    }
