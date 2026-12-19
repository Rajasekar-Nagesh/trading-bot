"""Backtest the EMA crossover on daily candles.

    python backtest.py                 # pulls history from your OpenAlgo server
    python backtest.py --csv data/     # or from CSV files: data/RELIANCE.csv ...

Signals use the day's close; trades fill at the NEXT day's open (no peeking).
"""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import pandas as pd

from common import load_env, load_settings, make_client
from data import history_csv, history_openalgo
from strategy import add_indicators


def simulate(frames: dict[str, pd.DataFrame], s: dict) -> tuple[pd.DataFrame, pd.Series]:
    st, rk, bt = s["strategy"], s["risk"], s["backtest"]
    cost = bt["cost_pct_per_side"] / 100
    cash = float(bt["starting_cash"])
    pos: dict[str, dict] = {}          # symbol -> {qty, entry}
    pending: dict[str, str] = {}       # symbol -> "BUY"/"SELL" to fill at next open
    trades = []

    ind = {sym: add_indicators(df, st["fast_ema"], st["slow_ema"], st["trend_ema"]) for sym, df in frames.items()}
    days = sorted(set().union(*[df.index for df in ind.values()]))
    equity = []

    for d in days:
        # 1) fill yesterday's signals at today's open
        for sym, act in list(pending.items()):
            df = ind[sym]
            if d not in df.index:
                continue
            px = df.at[d, "open"]
            if act == "SELL" and sym in pos:
                p = pos.pop(sym)
                cash += p["qty"] * px * (1 - cost)
                trades.append({"symbol": sym, "entry_date": p["date"], "exit_date": d,
                               "entry": p["entry"], "exit": px, "qty": p["qty"],
                               "pnl": p["qty"] * (px * (1 - cost) - p["entry"] * (1 + cost))})
            elif act == "BUY" and sym not in pos and len(pos) < rk["max_open_positions"]:
                qty = int(rk["capital_per_trade"] // (px * (1 + cost)))
                if qty > 0 and qty * px * (1 + cost) <= cash:
                    cash -= qty * px * (1 + cost)
                    pos[sym] = {"qty": qty, "entry": px, "date": d}
            del pending[sym]

        # 2) check signals on today's close
        for sym, df in ind.items():
            if d not in df.index:
                continue
            i = df.index.get_loc(d)
            if i < 1 or not df["ready"].iloc[i]:
                continue
            last, prev = df.iloc[i], df.iloc[i - 1]
            if sym in pos:
                stop = pos[sym]["entry"] * (1 - st["stop_loss_pct"] / 100)
                if last["close"] <= stop or (prev["above"] and not last["above"]):
                    pending[sym] = "SELL"
            elif (not prev["above"]) and last["above"] and last["close"] > last["ema_trend"]:
                pending[sym] = "BUY"

        mtm = sum(p["qty"] * ind[sym].at[d, "close"] for sym, p in pos.items() if d in ind[sym].index)
        equity.append((d, cash + mtm))

    return pd.DataFrame(trades), pd.Series(dict(equity)).sort_index()


def report(trades: pd.DataFrame, equity: pd.Series, start_cash: float) -> str:
    if equity.empty:
        return "No data."
    end = equity.iloc[-1]
    years = max((equity.index[-1] - equity.index[0]).days / 365.25, 1e-9)
    cagr = (end / start_cash) ** (1 / years) - 1
    dd = (equity / equity.cummax() - 1).min()
    lines = [
        f"Period        : {equity.index[0].date()} to {equity.index[-1].date()} ({years:.1f} yrs)",
        f"Start / end   : Rs {start_cash:,.0f} -> Rs {end:,.0f}",
        f"Total return  : {end / start_cash - 1:+.1%}   (CAGR {cagr:+.1%})",
        f"Max drawdown  : {dd:.1%}",
        f"Closed trades : {len(trades)}",
    ]
    if len(trades):
        wins = (trades["pnl"] > 0).mean()
        lines += [f"Win rate      : {wins:.0%}",
                  f"Avg win/loss  : Rs {trades.loc[trades.pnl > 0, 'pnl'].mean():,.0f} / "
                  f"Rs {trades.loc[trades.pnl <= 0, 'pnl'].mean():,.0f}"]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", type=Path, help="folder of SYMBOL.csv files instead of OpenAlgo")
    args = ap.parse_args()

    s = load_settings()
    bt = s["backtest"]
    start = date.fromisoformat(bt["start"])
    end = date.fromisoformat(bt["end"]) if bt.get("end") else date.today()

    frames = {}
    client = None
    if not args.csv:
        load_env()
        client = make_client()
    for sym in s["watchlist"]:
        try:
            df = history_csv(args.csv, sym) if args.csv else history_openalgo(client, sym, start, end)
            df = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]
            if len(df):
                frames[sym] = df
                print(f"loaded {sym}: {len(df)} days")
        except Exception as e:  # keep going if one symbol fails
            print(f"skipped {sym}: {e}")

    trades, equity = simulate(frames, s)
    print()
    print(report(trades, equity, bt["starting_cash"]))
    out = Path(__file__).resolve().parent / "logs"
    out.mkdir(exist_ok=True)
    trades.to_csv(out / "backtest_trades.csv", index=False)
    equity.rename("equity").to_csv(out / "backtest_equity.csv")
    print(f"\nTrades and equity curve saved in {out}/")


if __name__ == "__main__":
    main()
