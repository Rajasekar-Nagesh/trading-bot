"""EMA crossover strategy on daily candles. Pure functions, no broker calls."""
from __future__ import annotations

import pandas as pd


def add_indicators(df: pd.DataFrame, fast: int, slow: int, trend: int) -> pd.DataFrame:
    """df needs a 'close' column, oldest row first."""
    out = df.copy()
    out["ema_fast"] = out["close"].ewm(span=fast, adjust=False).mean()
    out["ema_slow"] = out["close"].ewm(span=slow, adjust=False).mean()
    if trend and trend > 0:
        out["ema_trend"] = out["close"].ewm(span=trend, adjust=False).mean()
    else:
        out["ema_trend"] = float("-inf")
    out["above"] = out["ema_fast"] > out["ema_slow"]
    # Not enough history for the slowest EMA to mean anything yet.
    warmup = max(slow, trend or 0)
    out["ready"] = range(len(out))
    out["ready"] = out["ready"] >= warmup
    return out


def signal_for_last_bar(df: pd.DataFrame, holding: bool, entry_price: float | None,
                        stop_loss_pct: float) -> tuple[str, str]:
    """Return (action, reason) for the most recent bar. action is BUY, SELL or HOLD."""
    if len(df) < 2:
        return "HOLD", "not enough data"
    last, prev = df.iloc[-1], df.iloc[-2]
    if not last["ready"]:
        return "HOLD", "indicators still warming up"

    if holding:
        if entry_price and last["close"] <= entry_price * (1 - stop_loss_pct / 100):
            return "SELL", f"stop-loss: close {last['close']:.2f} <= {entry_price * (1 - stop_loss_pct / 100):.2f}"
        if prev["above"] and not last["above"]:
            return "SELL", "fast EMA crossed below slow EMA"
        return "HOLD", "in position, no exit signal"

    crossed_up = (not prev["above"]) and last["above"]
    if crossed_up and last["close"] > last["ema_trend"]:
        return "BUY", "fast EMA crossed above slow EMA, above trend filter"
    if crossed_up:
        return "HOLD", "crossover up but below trend filter"
    return "HOLD", "no entry signal"
