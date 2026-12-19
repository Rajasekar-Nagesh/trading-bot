"""Daily candles from OpenAlgo (or CSV files for offline backtests)."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

COLS = ["open", "high", "low", "close", "volume"]


def _normalise(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).lower() for c in df.columns]
    if "timestamp" in df.columns:
        df = df.set_index("timestamp")
    idx = pd.to_datetime(df.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert("Asia/Kolkata").tz_localize(None)
    df.index = idx.normalize()
    df = df[[c for c in COLS if c in df.columns]].astype(float)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df


def history_openalgo(client, symbol: str, start: date, end: date, exchange: str = "NSE") -> pd.DataFrame:
    """Daily candles, fetched in ~170-day chunks (Groww allows 180 days per request)."""
    parts = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=170), end)
        res = client.history(symbol=symbol, exchange=exchange, interval="D",
                             start_date=cur.isoformat(), end_date=chunk_end.isoformat())
        if isinstance(res, pd.DataFrame):
            if not res.empty:
                parts.append(res)
        elif isinstance(res, dict) and res.get("status") == "error":
            raise RuntimeError(f"history {symbol}: {res.get('message')}")
        cur = chunk_end + timedelta(days=1)
    if not parts:
        return pd.DataFrame(columns=COLS)
    return _normalise(pd.concat(parts))


def history_csv(folder: Path, symbol: str) -> pd.DataFrame:
    """CSV with columns date/timestamp, open, high, low, close, volume."""
    df = pd.read_csv(folder / f"{symbol}.csv")
    first = df.columns[0]
    df = df.rename(columns={first: "timestamp"})
    return _normalise(df)
