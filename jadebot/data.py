"""Public Binance spot klines. No API key."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

ENDPOINTS = (
    "https://data-api.binance.vision/api/v3/klines",
    "https://api.binance.com/api/v3/klines",
)
INTERVAL_MS = {"1h": 60 * 60 * 1000}
USER_AGENT = "jadebot-paper/1.0"


def symbol_id(symbol: str) -> str:
    return symbol.replace("/", "")


def kline_path(root: Path, cfg: dict, symbol: str) -> Path:
    directory = Path(root) / cfg["paths"]["klines_dir"]
    return directory / f"{symbol_id(symbol)}_{cfg['timeframe']}.csv"


def _get_json(url: str, params: dict) -> list:
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(f"{url}?{query}", headers={"User-Agent": USER_AGENT})
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 418, 500, 503) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                last_error = exc
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"下载 K 线失败: {last_error}")


def _frame_from_rows(rows: list) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    frame = pd.DataFrame(rows)
    out = pd.DataFrame({
        "time": pd.to_datetime(frame[0].astype("int64"), unit="ms", utc=True),
        "open": pd.to_numeric(frame[1], errors="coerce"),
        "high": pd.to_numeric(frame[2], errors="coerce"),
        "low": pd.to_numeric(frame[3], errors="coerce"),
        "close": pd.to_numeric(frame[4], errors="coerce"),
        "volume": pd.to_numeric(frame[5], errors="coerce"),
    })
    out = out.drop_duplicates("time", keep="last").sort_values("time")
    out = out.set_index("time")
    return out


def fetch_klines(symbol: str, timeframe: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    if timeframe not in INTERVAL_MS:
        raise NotImplementedError(f"目前只实现了 1h，收到 {timeframe}")
    start = pd.Timestamp(start)
    end = pd.Timestamp(end)
    if start.tzinfo is None:
        start = start.tz_localize("UTC")
    if end.tzinfo is None:
        end = end.tz_localize("UTC")
    start_ms = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000) - 1
    errors = []
    for endpoint in ENDPOINTS:
        try:
            cursor = start_ms
            rows: list = []
            while cursor <= end_ms:
                batch = _get_json(endpoint, {
                    "symbol": symbol_id(symbol),
                    "interval": timeframe,
                    "startTime": cursor,
                    "endTime": end_ms,
                    "limit": 1000,
                })
                if not batch:
                    break
                rows.extend(batch)
                print(f"  {symbol_id(symbol)} 累计 {len(rows)} 根", flush=True)
                last_open = int(batch[-1][0])
                next_cursor = last_open + 1
                if next_cursor <= cursor:
                    break
                cursor = next_cursor
                if len(batch) < 1000:
                    break
                time.sleep(0.12)
            frame = _frame_from_rows(rows)
            if frame.empty:
                raise RuntimeError("交易所返回了空 K 线")
            return frame
        except Exception as exc:  # try the next public host
            errors.append(f"{endpoint}: {exc}")
    raise RuntimeError("无法下载公开 K 线。" + " | ".join(errors))


def read_klines(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path)
    if "time" not in frame.columns:
        raise ValueError(f"{path} 缺少 time 列")
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    frame = frame.drop_duplicates("time", keep="last").sort_values("time").set_index("time")
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame[["open", "high", "low", "close", "volume"]]


def write_klines(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    out = frame.copy()
    out.index.name = "time"
    out = out.reset_index()
    out["time"] = pd.to_datetime(out["time"], utc=True).map(lambda ts: ts.isoformat())
    out.to_csv(path, index=False)


def validate_frame(symbol: str, frame: pd.DataFrame) -> None:
    if frame.empty:
        raise ValueError(f"{symbol} 没有 K 线")
    bad = (
        frame[["open", "high", "low", "close"]].isna().any(axis=1)
        | (frame["high"] < frame["low"])
        | (frame["close"] <= 0)
        | (frame["open"] <= 0)
    )
    count = int(bad.sum())
    if count:
        raise ValueError(f"{symbol} 有 {count} 根无效 K 线")


def covers(frame: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> bool:
    if frame.empty:
        return False
    start = pd.Timestamp(start)
    end = pd.Timestamp(end)
    if start.tzinfo is None:
        start = start.tz_localize("UTC")
    if end.tzinfo is None:
        end = end.tz_localize("UTC")
    return frame.index[0] <= start and frame.index[-1] >= (end - pd.Timedelta(hours=1))


def drop_forming_bar(frame: pd.DataFrame, now: pd.Timestamp | None = None) -> pd.DataFrame:
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    if now.tzinfo is None:
        now = now.tz_localize("UTC")
    closed = frame.index + pd.Timedelta(hours=1) <= now
    return frame.loc[closed]


def _as_utc(value) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        return stamp.tz_localize("UTC")
    return stamp.tz_convert("UTC")


def _combine(pieces: list[pd.DataFrame]) -> pd.DataFrame:
    pieces = [piece for piece in pieces if piece is not None and not piece.empty]
    if not pieces:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    frame = pd.concat(pieces)
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    return frame


def update_klines(
    root: Path,
    cfg: dict,
    start,
    end,
    *,
    refresh: bool = False,
    allow_network: bool = True,
) -> dict[str, pd.DataFrame]:
    """Load cached klines, filling gaps from the public API when allowed.

    Returned frames include history before `end` and drop the still-forming bar.
    Callers that need a hard window should slice again.
    """
    start = _as_utc(start)
    end = _as_utc(end)
    frames: dict[str, pd.DataFrame] = {}
    for symbol in cfg["symbols"]:
        path = kline_path(root, cfg, symbol)
        if refresh and path.exists():
            path.unlink()
        existing = read_klines(path) if path.exists() else _combine([])
        pieces = [] if existing.empty else [existing]
        ranges: list[tuple[pd.Timestamp, pd.Timestamp]] = []
        if allow_network:
            if existing.empty:
                ranges.append((start, end))
            else:
                if existing.index[0] > start:
                    ranges.append((start, existing.index[0]))
                next_open = existing.index[-1] + pd.Timedelta(hours=1)
                if next_open < end:
                    ranges.append((next_open, end))
            if ranges:
                print(f"下载公开 K 线 {symbol} {cfg['timeframe']}", flush=True)
            for range_start, range_end in ranges:
                pieces.append(fetch_klines(symbol, cfg["timeframe"], range_start, range_end))
        frame = drop_forming_bar(_combine(pieces))
        if frame.empty:
            raise FileNotFoundError(f"没有 {symbol} 的 K 线（{path}）")
        if ranges:
            write_klines(path, frame)
            print(f"  {symbol} 已保存 {len(frame)} 根，截止 {frame.index[-1].isoformat()}", flush=True)
        validate_frame(symbol, frame)
        frames[symbol] = frame
    return frames


def ensure_klines(root: Path, cfg: dict, start, end, *, refresh: bool = False, allow_network: bool = True) -> dict[str, pd.DataFrame]:
    start = _as_utc(start)
    end = _as_utc(end)
    frames = update_klines(
        root, cfg, start, end, refresh=refresh, allow_network=allow_network
    )
    checked = {}
    for symbol, frame in frames.items():
        window = frame.loc[(frame.index >= start) & (frame.index < end)]
        if not covers(window, start, end):
            raise RuntimeError(
                f"{symbol} K 线未覆盖 {start.isoformat()} 至 {end.isoformat()}。"
                f"实际 {frame.index[0].isoformat()} → {frame.index[-1].isoformat()}。"
            )
        # Keep bars before `start` so indicators can warm up. Drop anything
        # at or after `end` so a later paper append cannot change this window.
        checked[symbol] = frame.loc[frame.index < end]
        validate_frame(symbol, checked[symbol])
    return checked


def load_local_klines(root: Path, cfg: dict) -> dict[str, pd.DataFrame]:
    frames = {}
    for symbol in cfg["symbols"]:
        path = kline_path(root, cfg, symbol)
        if not path.exists():
            raise FileNotFoundError(f"找不到 {path}")
        frame = drop_forming_bar(read_klines(path))
        validate_frame(symbol, frame)
        frames[symbol] = frame
    return frames
