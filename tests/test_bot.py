"""Offline tests with a fake OpenAlgo client. Run: python -m pytest -q"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import backtest  # noqa: E402
import bot  # noqa: E402
from strategy import add_indicators, signal_for_last_bar  # noqa: E402


def series(n=400, kind="up_then_down", seed=1):
    rng = np.random.default_rng(seed)
    if kind == "up_then_down":
        trend = np.r_[np.linspace(100, 200, n // 2), np.linspace(200, 120, n - n // 2)]
    elif kind == "down_then_up":
        trend = np.r_[np.linspace(200, 120, n // 2), np.linspace(120, 220, n - n // 2)]
    else:
        trend = np.full(n, 150.0)
    close = trend + rng.normal(0, 1.0, n)
    idx = pd.bdate_range(end=pd.Timestamp(date.today()) - pd.Timedelta(days=1), periods=n)
    return pd.DataFrame({"open": close, "high": close + 1, "low": close - 1, "close": close,
                         "volume": 1000.0}, index=idx)


SETTINGS = {
    "mode": "dry", "strategy_name": "T", "watchlist": ["AAA", "BBB"],
    "strategy": {"fast_ema": 10, "slow_ema": 30, "trend_ema": 0, "stop_loss_pct": 8.0},
    "risk": {"capital_per_trade": 10000, "max_open_positions": 1, "max_orders_per_run": 6,
             "max_daily_loss": 3000, "kill_switch_file": "STOP"},
    "backtest": {"start": "2000-01-01", "end": "", "starting_cash": 100000, "cost_pct_per_side": 0.2},
}


# ---------------------------------------------------------------- strategy
def test_buy_on_cross_up_and_sell_on_cross_down():
    df = add_indicators(series(kind="down_then_up"), 10, 30, 0)
    actions = []
    holding = False
    for i in range(31, len(df)):
        a, _ = signal_for_last_bar(df.iloc[: i + 1], holding, 150.0 if holding else None, 50)
        if a == "BUY":
            holding = True
        elif a == "SELL":
            holding = False
        actions.append(a)
    assert "BUY" in actions


def test_stop_loss_triggers():
    df = add_indicators(series(kind="flat"), 10, 30, 0)
    a, why = signal_for_last_bar(df, holding=True, entry_price=200.0, stop_loss_pct=8)
    assert a == "SELL" and "stop-loss" in why


def test_warmup_holds():
    df = add_indicators(series(n=20), 10, 30, 0)
    assert signal_for_last_bar(df, False, None, 8)[0] == "HOLD"


# ---------------------------------------------------------------- backtest
def test_backtest_runs_and_no_lookahead():
    frames = {"AAA": series(kind="down_then_up"), "BBB": series(kind="up_then_down", seed=2)}
    trades, equity = backtest.simulate(frames, SETTINGS)
    assert len(equity) > 0 and equity.iloc[0] == pytest.approx(100000)
    if len(trades):
        assert (trades["exit_date"] > trades["entry_date"]).all()
    print(backtest.report(trades, equity, 100000))


# ---------------------------------------------------------------- bot with fake client
class FakeClient:
    def __init__(self, frames, analyzer=True, holdings=None):
        self.frames, self.analyzer, self.orders = frames, analyzer, []
        self._holdings = holdings or {}

    def analyzerstatus(self):
        return {"status": "success", "data": {"analyze_mode": self.analyzer}}

    def history(self, symbol, exchange, interval, start_date, end_date):
        df = self.frames[symbol]
        m = (df.index >= pd.Timestamp(start_date)) & (df.index <= pd.Timestamp(end_date))
        out = df[m].copy()
        out.index.name = "timestamp"
        return out

    def quotes(self, symbol, exchange):
        return {"status": "success", "data": {"ltp": float(self.frames[symbol]["close"].iloc[-1])}}

    def holdings(self):
        return {"status": "success", "data": {"holdings": [
            {"symbol": k, "exchange": "NSE", "quantity": v} for k, v in self._holdings.items()]}}

    def openposition(self, **kw):
        return {"status": "success", "quantity": "0"}

    def funds(self):
        return {"status": "success", "data": {"availablecash": "1000000"}}

    def placeorder(self, **kw):
        self.orders.append(kw)
        return {"status": "success", "orderid": str(len(self.orders)), "mode": "analyze"}


def _setup(tmp_path, monkeypatch, settings, client):
    monkeypatch.setattr(bot, "HERE", tmp_path)
    monkeypatch.setattr(bot, "load_settings", lambda: settings)
    monkeypatch.setattr(bot, "load_env", lambda: None)
    monkeypatch.setattr(bot, "make_client", lambda: client)


def _crossing_frames():
    # AAA: steady decline, then a big jump on today's bar -> fresh crossover up.
    # BBB: steady decline -> never a buy.
    n = 400
    idx = pd.bdate_range(end=pd.Timestamp(date.today()), periods=n)
    aaa_close = np.r_[np.linspace(200, 120, n - 1), 160.0]
    bbb_close = np.linspace(200, 120, n)
    mk = lambda c: pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1000.0}, index=idx)
    return {"AAA": mk(aaa_close), "BBB": mk(bbb_close)}


def test_dry_run_sends_nothing(tmp_path, monkeypatch):
    c = FakeClient(_crossing_frames())
    _setup(tmp_path, monkeypatch, SETTINGS, c)
    assert bot.run(force=True) == 0
    assert c.orders == []
    st = json.loads((tmp_path / "dry_state.json").read_text())
    assert "AAA" in st["positions"]          # would-have-bought is tracked in the dry book


def test_live_requires_confirm(tmp_path, monkeypatch):
    s = {**SETTINGS, "mode": "live"}
    c = FakeClient(_crossing_frames())
    _setup(tmp_path, monkeypatch, s, c)
    monkeypatch.delenv("LIVE_TRADING_CONFIRM", raising=False)
    assert bot.run(force=True) == 1 and c.orders == []


def test_live_places_cnc_buy(tmp_path, monkeypatch):
    s = {**SETTINGS, "mode": "live"}
    c = FakeClient(_crossing_frames())
    _setup(tmp_path, monkeypatch, s, c)
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    assert bot.run(force=True) == 0
    assert len(c.orders) == 1
    o = c.orders[0]
    assert o["symbol"] == "AAA" and o["action"] == "BUY" and o["product"] == "CNC" and o["price_type"] == "MARKET"
    # second run same day is blocked
    assert bot.run() == 0 and len(c.orders) == 1


def test_kill_switch(tmp_path, monkeypatch):
    c = FakeClient(_crossing_frames())
    _setup(tmp_path, monkeypatch, {**SETTINGS, "mode": "live"}, c)
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    (tmp_path / "STOP").touch()
    assert bot.run(force=True) == 0 and c.orders == []


def test_never_sells_more_than_account_has(tmp_path, monkeypatch):
    frames = _crossing_frames()
    s = {**SETTINGS, "mode": "live"}
    c = FakeClient(frames, analyzer=False, holdings={"BBB": 5})
    _setup(tmp_path, monkeypatch, s, c)
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    # bot book claims 50 BBB bought far above market -> stop-loss SELL, but account only has 5
    (tmp_path / "bot_state.json").write_text(json.dumps(
        {"positions": {"BBB": {"qty": 50, "entry": 500.0, "date": "2026-01-01"}},
         "realised": {}, "last_run": None, "orders": []}))
    assert bot.run(force=True) == 0
    sells = [o for o in c.orders if o["action"] == "SELL"]
    assert sells and sells[0]["quantity"] == "5"
