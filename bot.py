"""Daily run: check signals and (in live mode) send orders through OpenAlgo.

Run once per trading day around 15:10 IST, e.g. from cron:
    10 15 * * 1-5  cd /home/ubuntu/groww-bot && .venv/bin/python bot.py

Safety rules built in:
  * Only ever sells shares the bot itself bought (tracked in bot_state.json),
    never your other Groww holdings.
  * Delivery (CNC) market orders only. No leverage, no F&O, no shorting.
  * Kill switch file, max positions, max orders per run, daily loss limit,
    cash check, and one run per day.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from common import HERE, get_logger, load_env, load_settings, make_client
from data import history_openalgo
from strategy import add_indicators, signal_for_last_bar

EXCHANGE = "NSE"
PRODUCT = "CNC"
log = get_logger()


# ----------------------------------------------------------------- state
def state_path(mode: str) -> Path:
    # dry runs keep their own pretend book so they never mix with real positions
    return HERE / ("bot_state.json" if mode == "live" else "dry_state.json")


def load_state(mode: str) -> dict:
    p = state_path(mode)
    if p.exists():
        return json.loads(p.read_text())
    return {"positions": {}, "realised": {}, "last_run": None, "orders": []}


def save_state(mode: str, st: dict) -> None:
    p = state_path(mode)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, default=str))
    tmp.replace(p)


# ----------------------------------------------------------------- broker helpers
def ltp(client, symbol: str) -> float | None:
    r = client.quotes(symbol=symbol, exchange=EXCHANGE)
    if isinstance(r, dict) and r.get("status") == "success":
        v = r.get("data", {}).get("ltp")
        return float(v) if v not in (None, "") else None
    return None


def actual_qty(client, symbol: str, holdings: dict[str, float], strategy_name: str) -> float:
    """Shares really in the account: settled holdings + today's CNC position."""
    q = holdings.get(symbol, 0.0)
    r = client.openposition(strategy=strategy_name, symbol=symbol, exchange=EXCHANGE, product=PRODUCT)
    if isinstance(r, dict) and r.get("status") == "success":
        try:
            q += float(r.get("quantity") or 0)
        except ValueError:
            pass
    return q


def holdings_map(client) -> dict[str, float]:
    r = client.holdings()
    out: dict[str, float] = {}
    if isinstance(r, dict) and r.get("status") == "success":
        for h in r.get("data", {}).get("holdings", []) or []:
            if h.get("exchange", EXCHANGE) in (EXCHANGE, "BSE"):
                out[h["symbol"]] = out.get(h["symbol"], 0.0) + float(h.get("quantity") or 0)
    return out


def available_cash(client) -> float | None:
    r = client.funds()
    if isinstance(r, dict) and r.get("status") == "success":
        try:
            return float(r["data"]["availablecash"])
        except (KeyError, TypeError, ValueError):
            return None
    return None


def send_order(client, strategy_name: str, symbol: str, action: str, qty: int) -> tuple[bool, str]:
    r = client.placeorder(strategy=strategy_name, symbol=symbol, action=action, exchange=EXCHANGE,
                          price_type="MARKET", product=PRODUCT, quantity=str(qty))
    ok = isinstance(r, dict) and r.get("status") == "success"
    return ok, json.dumps(r, default=str)


# ----------------------------------------------------------------- main
def run(force: bool = False) -> int:
    load_env()
    s = load_settings()
    mode = s.get("mode", "dry")
    st_cfg, rk = s["strategy"], s["risk"]
    name = s.get("strategy_name", "EMA_Crossover")
    today = date.today()

    if (HERE / rk["kill_switch_file"]).exists():
        log.warning("Kill switch file '%s' found. Doing nothing.", rk["kill_switch_file"])
        return 0
    if mode not in ("dry", "live"):
        log.error("mode must be 'dry' or 'live', got %r", mode)
        return 1
    live = mode == "live"
    if live and os.environ.get("LIVE_TRADING_CONFIRM") != "YES":
        log.error("mode is live but LIVE_TRADING_CONFIRM is not YES in .env. Refusing to trade.")
        return 1
    if today.weekday() >= 5 and not force:
        log.info("Weekend. Nothing to do.")
        return 0

    state = load_state(mode)
    if state.get("last_run") == today.isoformat() and not force:
        log.info("Already ran today (%s). Use --force to run again.", today)
        return 0

    client = make_client()
    az = client.analyzerstatus()
    analyze = bool(isinstance(az, dict) and az.get("data", {}).get("analyze_mode"))
    log.info("=== run %s | bot mode=%s | OpenAlgo analyzer=%s ===", today, mode,
             "ON (simulated orders)" if analyze else "OFF (REAL orders)")

    # Reconcile the bot's book with the real account (live only).
    holdings = holdings_map(client) if live else {}
    if live:
        for sym in list(state["positions"]):
            real = actual_qty(client, sym, holdings, name)
            mine = state["positions"][sym]["qty"]
            if real <= 0 and not analyze:
                log.warning("%s: bot thinks it holds %s but account has 0. Removing from bot book.", sym, mine)
                del state["positions"][sym]
            elif real < mine and not analyze:
                log.warning("%s: account has %s, bot book says %s. Capping to %s.", sym, real, mine, real)
                state["positions"][sym]["qty"] = int(real)

    # Signals
    sells, buys = [], []
    # ~3x the slowest EMA in trading days, so EMA values have settled and match chart platforms
    start = today - timedelta(days=int(max(st_cfg["slow_ema"], st_cfg["trend_ema"]) * 3 * 1.45) + 30)
    for sym in s["watchlist"]:
        try:
            df = history_openalgo(client, sym, start, today)
            price = ltp(client, sym)
            market_day = today.weekday() < 5 and (df.empty or price != float(df["close"].iloc[-1]))
            if price and market_day and (df.empty or df.index[-1].date() < today):
                # add today's provisional candle using the live price
                # (skipped on weekends, and on holidays where the LTP is just the last close)
                row = {"open": price, "high": price, "low": price, "close": price, "volume": 0.0}
                df.loc[pd.Timestamp(today)] = [row[c] for c in df.columns]
            if df.empty:
                log.warning("%s: no data", sym)
                continue
            ind = add_indicators(df, st_cfg["fast_ema"], st_cfg["slow_ema"], st_cfg["trend_ema"])
            held = state["positions"].get(sym)
            action, why = signal_for_last_bar(ind, bool(held), held["entry"] if held else None,
                                              st_cfg["stop_loss_pct"])
            px = price or float(df["close"].iloc[-1])
            log.info("%-11s close %9.2f  fast %9.2f  slow %9.2f  -> %s (%s)", sym, ind["close"].iloc[-1],
                     ind["ema_fast"].iloc[-1], ind["ema_slow"].iloc[-1], action, why)
            if action == "SELL":
                sells.append((sym, px, why))
            elif action == "BUY":
                buys.append((sym, px, why))
        except Exception as e:
            log.error("%s: failed (%s). Skipping.", sym, e)

    sent = 0
    day_key = today.isoformat()

    # Sells first (frees slots and cash)
    for sym, px, why in sells:
        if sent >= rk["max_orders_per_run"]:
            log.warning("Order cap reached; skipping remaining sells.")
            break
        qty = int(state["positions"][sym]["qty"])
        if qty <= 0:
            continue
        ok, resp = (send_order(client, name, sym, "SELL", qty) if live else (True, "dry-run"))
        sent += 1
        log.info("%s SELL %s x%d @~%.2f (%s) -> %s", "SENT" if live else "WOULD", sym, qty, px, why, resp)
        if ok:
            entry = state["positions"].pop(sym)["entry"]
            pnl = (px - entry) * qty
            state["realised"][day_key] = state["realised"].get(day_key, 0.0) + pnl
            state["orders"].append({"date": day_key, "symbol": sym, "side": "SELL", "qty": qty,
                                    "price": px, "pnl": round(pnl, 2), "live": live, "analyzer": analyze})

    # Buys
    if state["realised"].get(day_key, 0.0) <= -abs(rk["max_daily_loss"]):
        log.warning("Daily loss limit hit (Rs %.0f). No new buys today.", state["realised"][day_key])
        buys = []
    cash = available_cash(client) if live else None
    for sym, px, why in buys:
        if sent >= rk["max_orders_per_run"]:
            log.warning("Order cap reached; skipping remaining buys.")
            break
        if len(state["positions"]) >= rk["max_open_positions"]:
            log.info("Max open positions (%d) reached; skipping %s.", rk["max_open_positions"], sym)
            continue
        qty = int(rk["capital_per_trade"] // px)
        if qty < 1:
            log.info("%s: one share (%.2f) costs more than capital_per_trade; skipping.", sym, px)
            continue
        if live and cash is not None and not analyze and qty * px > cash:
            log.warning("%s: not enough cash (need %.0f, have %.0f); skipping.", sym, qty * px, cash)
            continue
        ok, resp = (send_order(client, name, sym, "BUY", qty) if live else (True, "dry-run"))
        sent += 1
        log.info("%s BUY  %s x%d @~%.2f (%s) -> %s", "SENT" if live else "WOULD", sym, qty, px, why, resp)
        if ok:
            state["positions"][sym] = {"qty": qty, "entry": px, "date": day_key}
            state["orders"].append({"date": day_key, "symbol": sym, "side": "BUY", "qty": qty,
                                    "price": px, "live": live, "analyzer": analyze})
            if cash is not None:
                cash -= qty * px

    state["last_run"] = day_key
    save_state(mode, state)
    log.info("Done. Orders this run: %d. Bot positions: %s", sent,
             ", ".join(f"{k} x{v['qty']}" for k, v in state["positions"].items()) or "none")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="run even if already run today / weekend")
    raise SystemExit(run(force=ap.parse_args().force))
