"""Fixed, explainable long-only rules.

These constants were chosen before the evaluation run. Do not retune them
against the 2024-01-01 .. 2026-12-01 window to manufacture a passing result.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

# simple_stable_rsi — same rule stated in the 2026-12-05 independent note:
# long when RSI < 30 and close > EMA200; flat when RSI > 70; otherwise hold.
RSI_PERIOD = 14
RSI_ENTRY = 30
RSI_EXIT = 70
EMA_TREND = 200

# ma_trend — stacked moving-average state, not a searched parameter set.
MA_FAST = 20
MA_SLOW = 50
MA_FILTER = 200

# momentum_regime — positive 24-bar return and price above a medium average.
MOM_LOOKBACK = 24
MOM_SMA = 50


def public_params() -> dict:
    return {
        "simple_stable_rsi": {
            "rsi_period": RSI_PERIOD,
            "rsi_entry": RSI_ENTRY,
            "rsi_exit": RSI_EXIT,
            "ema_trend": EMA_TREND,
        },
        "ma_trend": {
            "ma_fast": MA_FAST,
            "ma_slow": MA_SLOW,
            "ma_filter": MA_FILTER,
        },
        "momentum_regime": {
            "lookback": MOM_LOOKBACK,
            "sma": MOM_SMA,
        },
    }


def rules_zh() -> dict[str, str]:
    return {
        "simple_stable_rsi": (
            f"RSI({RSI_PERIOD}) < {RSI_ENTRY} 且收盘价 > EMA({EMA_TREND}) 时转为多头；"
            f"RSI({RSI_PERIOD}) > {RSI_EXIT} 时转为空仓；两者之间保持原状态。"
            "只做多。指标未就绪（前 200 根）时空仓。"
            "这是仓库里 SimpleStableRSI 的入场思想，但不用它的分档 ROI。"
        ),
        "ma_trend": (
            f"收盘价 > SMA({MA_FILTER}) 且 SMA({MA_FAST}) > SMA({MA_SLOW}) 时持有多头，否则空仓。"
            "只做多。SMA 未就绪时空仓。参数在回测前写死，没有按结果改过。"
        ),
        "momentum_regime": (
            f"近 {MOM_LOOKBACK} 根收益率 > 0 且收盘价 > SMA({MOM_SMA}) 时持有多头，否则空仓。"
            "只做多。参数在回测前写死，没有按结果改过。"
        ),
    }


def wilder_rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rsi = 100 - (100 / (1 + avg_gain / avg_loss.replace(0, np.nan)))
    rsi = rsi.mask((avg_loss == 0) & (avg_gain > 0), 100.0)
    rsi = rsi.mask((avg_loss == 0) & (avg_gain == 0), 50.0)
    return rsi


def simple_stable_rsi(df: pd.DataFrame) -> pd.Series:
    close = df["close"].astype(float)
    rsi = wilder_rsi(close, RSI_PERIOD)
    ema = close.ewm(span=EMA_TREND, adjust=False).mean()
    ready = (np.arange(len(df)) >= (EMA_TREND - 1)) & rsi.notna().to_numpy() & ema.notna().to_numpy()
    rsi_v = rsi.to_numpy(dtype=float)
    close_v = close.to_numpy(dtype=float)
    ema_v = ema.to_numpy(dtype=float)
    desired = np.zeros(len(df), dtype=bool)
    holding = False
    for i in range(len(df)):
        if not ready[i] or not np.isfinite(rsi_v[i]) or not np.isfinite(ema_v[i]):
            holding = False
            continue
        if holding:
            if rsi_v[i] > RSI_EXIT:
                holding = False
        elif rsi_v[i] < RSI_ENTRY and close_v[i] > ema_v[i]:
            holding = True
        desired[i] = holding
    return pd.Series(desired, index=df.index)


def ma_trend(df: pd.DataFrame) -> pd.Series:
    close = df["close"].astype(float)
    fast = close.rolling(MA_FAST, min_periods=MA_FAST).mean()
    slow = close.rolling(MA_SLOW, min_periods=MA_SLOW).mean()
    filt = close.rolling(MA_FILTER, min_periods=MA_FILTER).mean()
    desired = fast.notna() & slow.notna() & filt.notna() & (close > filt) & (fast > slow)
    return desired.fillna(False)


def momentum_regime(df: pd.DataFrame) -> pd.Series:
    close = df["close"].astype(float)
    roc = close / close.shift(MOM_LOOKBACK) - 1.0
    sma = close.rolling(MOM_SMA, min_periods=MOM_SMA).mean()
    desired = roc.notna() & sma.notna() & (roc > 0) & (close > sma)
    return desired.fillna(False)


STRATEGIES = {
    "simple_stable_rsi": simple_stable_rsi,
    "ma_trend": ma_trend,
    "momentum_regime": momentum_regime,
}


def get_strategy(name: str):
    if name not in STRATEGIES:
        known = ", ".join(sorted(STRATEGIES))
        raise KeyError(f"未知策略 {name}。可选：{known}")
    return STRATEGIES[name]
