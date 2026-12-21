"""Wider live stops: 3x ATR stop, 6x ATR disaster stop (TP unchanged)."""

from config import Settings
from journal import Journal
from runner import FuturesRunner

BTC = "BTC/USDT:USDT"


class FakeClient:
    def __init__(self):
        self.closes = [100.0] * 10 + [110.0]
        self.price = 110.0
        self.equity = 10000.0

    def klines(self, symbol=None, limit=120):
        return [
            {"ts": i, "open": c, "high": c + 1.0, "low": c - 1.0, "close": c, "volume": 1.0}
            for i, c in enumerate(self.closes[-limit:])
        ]

    def mark_price(self, symbol=None):
        return self.price

    def equity_usdt(self):
        return self.equity

    def get_position(self, symbol=None):
        return None

    def round_qty(self, symbol, qty):
        return round(qty, 6)


def _runner(tmp_path, client):
    settings = Settings(
        ema_fast=3, ema_slow=5, rsi_period=3, atr_period=3,
        dry_run=True, symbols=(BTC,),
    )
    return FuturesRunner(settings, client=client, journal=Journal(tmp_path / "j.jsonl"))


def test_stop_defaults_widened():
    s = Settings()
    assert s.stop_atr_mult == 3.0
    assert s.tp_atr_mult == 2.5
    assert s.disaster_atr_mult == 6.0


def test_disaster_stays_outside_regular_stop():
    s = Settings()
    assert s.disaster_atr_mult > s.stop_atr_mult


def test_old_stop_level_no_longer_exits(tmp_path):
    # entry 110, ATR 5: old 1.5x stop was 102.5, new 3x stop is 95.
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    assert BTC in runner.trades
    assert runner.trades[BTC].stop == 95.0
    client.price = 100.0  # would have stopped out at 1.5x
    msg = runner.step()
    assert BTC in runner.trades
    assert "holding long" in msg
