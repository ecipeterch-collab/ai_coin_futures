"""24/7 guarantee: weekends trade like weekdays, one bad symbol never blocks rest."""

from datetime import date

import pytest

from config import DEFAULT_SYMBOLS, Settings
from journal import Journal
from runner import TRADING_HOURS, FuturesRunner
from weblink import read_status

BTC = "BTC/USDT:USDT"
BAD = "BAD/USDT:USDT"

CROSS_UP = [100.0] * 10 + [110.0]


class TwoSymbolClient:
    """GOOD trends up; BAD explodes on every market-data call."""

    def __init__(self):
        self.equity = 10000.0
        self.price = 110.0
        self.orders = []

    def klines(self, symbol=None, limit=120):
        if symbol == BAD:
            raise ValueError("no market BAD/USDT:USDT")
        closes = CROSS_UP[-limit:]
        return [
            {"ts": i, "open": c, "high": c + 1.0, "low": c - 1.0, "close": c, "volume": 1.0}
            for i, c in enumerate(closes)
        ]

    def mark_price(self, symbol=None):
        if symbol == BAD:
            raise ValueError("no market BAD/USDT:USDT")
        return self.price

    def equity_usdt(self):
        return self.equity

    def get_position(self, symbol=None):
        return None

    def round_qty(self, symbol, qty):
        return round(qty, 6)

    def market_entry(self, symbol, side, qty):
        self.orders.append(("entry", symbol, side, qty))
        return {"id": "1"}

    def market_close(self, symbol, side, qty):
        self.orders.append(("close", symbol, side, qty))
        return {"id": "2"}

    def place_disaster_stop(self, symbol, side, qty, stop_price):
        return {"id": "3"}

    def cancel_orders(self, symbol=None):
        return []

    def setup_margin(self, symbol=None):
        pass


def _settings(symbols, **over):
    kw = dict(
        ema_fast=3, ema_slow=5, rsi_period=3, atr_period=3, dry_run=False,
        symbols=symbols, max_positions=3,
    )
    kw.update(over)
    return Settings(**kw)


def _runner(tmp_path, client, symbols, **over):
    return FuturesRunner(
        _settings(symbols, **over), client=client, journal=Journal(tmp_path / "j.jsonl")
    )


def test_default_universe_uses_valid_pepe_contract():
    assert "1000PEPE/USDT:USDT" in DEFAULT_SYMBOLS
    assert "PEPE/USDT:USDT" not in DEFAULT_SYMBOLS
    assert len(DEFAULT_SYMBOLS) == 7


def test_bad_symbol_does_not_block_good_symbol(tmp_path):
    runner = _runner(tmp_path, TwoSymbolClient(), (BAD, BTC))
    msg = runner.step()  # must not raise
    assert BTC in runner.trades
    assert "BAD: wait:" in msg
    assert "BTC:" in msg and "opened long" in msg


def test_price_failure_returns_wait_not_raise(tmp_path):
    class PriceFailClient(TwoSymbolClient):
        def klines(self, symbol=None, limit=120):
            closes = CROSS_UP[-limit:]
            return [
                {"ts": i, "open": c, "high": c + 1.0, "low": c - 1.0, "close": c, "volume": 1.0}
                for i, c in enumerate(closes)
            ]

    runner = _runner(tmp_path, PriceFailClient(), (BAD, BTC))
    msg = runner.step()
    assert "BAD: wait: price failed" in msg
    assert BTC in runner.trades


def test_saturday_still_trades(tmp_path):
    saturday = date(2026, 12, 12)
    assert saturday.weekday() == 5
    runner = _runner(tmp_path, TwoSymbolClient(), (BTC,))
    runner.day = saturday
    runner.day_start_equity = 10000.0
    msg = runner.step()
    assert BTC in runner.trades
    assert "opened long" in msg


def test_sunday_still_trades(tmp_path):
    sunday = date(2026, 12, 13)
    assert sunday.weekday() == 6
    runner = _runner(tmp_path, TwoSymbolClient(), (BTC,))
    runner.day = sunday
    runner.day_start_equity = 10000.0
    msg = runner.step()
    assert BTC in runner.trades
    assert "opened long" in msg


def test_status_reports_247(tmp_path):
    assert TRADING_HOURS == "24/7"
    runner = _runner(tmp_path, TwoSymbolClient(), (BTC,))
    runner.step()
    status = read_status(tmp_path)
    assert status is not None
    assert status["trading_hours"] == "24/7"


def test_all_symbols_failed_still_raises(tmp_path):
    """전 종목이 다 실패한 사이클은 에러를 전파한다 (상태 기록용)."""

    class AllBoom(TwoSymbolClient):
        def equity_usdt(self):
            raise RuntimeError("boom")

    runner = _runner(tmp_path, AllBoom(), (BTC,))
    with pytest.raises(RuntimeError):
        runner.step()
    status = read_status(tmp_path)
    assert status is not None
    assert "boom" in (status["error"] or "")
