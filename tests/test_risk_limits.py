"""Equity-based daily halt + same-side position cap (2026-12-15 fixes).

On 2026-12-15 the dry-run bot realised -523 USDT against a -300 daily stop:
the halt only counted realised P&L, so the force-close of open losers blew
past the stop, and three same-direction positions stacked 3x correlated risk.
"""

from config import Settings
from journal import Journal
from risk import daily_halted
from runner import FuturesRunner, OpenTrade
from weblink import read_status

BTC = "BTC/USDT:USDT"
ETH = "ETH/USDT:USDT"
SOL = "SOL/USDT:USDT"

CROSS_UP = [100.0] * 10 + [110.0]
CROSS_DOWN = [100.0] * 10 + [90.0]


class PxClient:
    def __init__(self, closes_by_symbol, price_by_symbol):
        self.closes_by_symbol = closes_by_symbol
        self.price_by_symbol = dict(price_by_symbol)
        self.positions = {}

    def klines(self, symbol=None, limit=120):
        closes = self.closes_by_symbol[symbol][-limit:]
        return [
            {"ts": i, "open": c, "high": c + 1.0, "low": c - 1.0, "close": c, "volume": 1.0}
            for i, c in enumerate(closes)
        ]

    def mark_price(self, symbol=None):
        return self.price_by_symbol[symbol]

    def equity_usdt(self):
        return 10000.0

    def get_position(self, symbol=None):
        return self.positions.get(symbol)

    def round_qty(self, symbol, qty):
        return round(qty, 6)


def _settings(symbols, **over):
    kw = dict(
        ema_fast=3, ema_slow=5, rsi_period=3, atr_period=3, dry_run=True,
        symbols=symbols,
    )
    kw.update(over)
    return Settings(**kw)


def _runner(tmp_path, client, symbols, **over):
    return FuturesRunner(
        _settings(symbols, **over), client=client, journal=Journal(tmp_path / "j.jsonl")
    )


def test_daily_halt_counts_unrealized():
    assert daily_halted(realized_today_usdt=-100.0, unrealized_usdt=-200.0,
                        day_start_equity=10000, stop_pct=3.0) is True
    assert daily_halted(realized_today_usdt=-100.0, unrealized_usdt=-199.99,
                        day_start_equity=10000, stop_pct=3.0) is False
    # open profit offsets realised loss: no halt
    assert daily_halted(realized_today_usdt=-400.0, unrealized_usdt=150.0,
                        day_start_equity=10000, stop_pct=3.0) is False


def test_halt_flattens_on_floating_loss(tmp_path):
    client = PxClient({BTC: CROSS_UP}, {BTC: 110.0})
    journal = Journal(tmp_path / "j.jsonl")
    journal.log("close", dry_run=True, side="long", qty=1.0,
                entry=100.0, exit=90.0, pnl_usdt=-250.0, reason="stop")
    runner = _runner(tmp_path, client, (BTC,))
    runner.step()
    assert BTC in runner.trades  # realised -250 alone does not halt

    trade = runner.trades[BTC]
    client.price_by_symbol[BTC] = trade.entry - 60.0 / trade.qty  # floating ~-60
    assert client.price_by_symbol[BTC] > trade.stop  # stop itself not touched
    msg = runner.step()

    assert runner.trades == {}
    closes = [e for e in journal.read_all() if e["event"] == "close"]
    assert closes[-1]["reason"] == "daily-halt"
    assert "[HALTED]" in msg
    halts = [e for e in journal.read_all() if e["event"] == "halt"]
    assert len(halts) == 1
    assert halts[0]["realized_usdt"] == -250.0
    assert halts[0]["unrealized_usdt"] < 0
    assert read_status(tmp_path)["halted"] is True


def test_halt_ignores_profitable_float(tmp_path):
    client = PxClient({BTC: CROSS_UP}, {BTC: 110.0})
    journal = Journal(tmp_path / "j.jsonl")
    journal.log("close", dry_run=True, side="long", qty=1.0,
                entry=100.0, exit=90.0, pnl_usdt=-250.0, reason="stop")
    runner = _runner(tmp_path, client, (BTC,))
    runner.step()
    trade = runner.trades[BTC]
    client.price_by_symbol[BTC] = trade.entry + 60.0 / trade.qty  # floating +60
    assert client.price_by_symbol[BTC] < trade.tp  # tp itself not touched
    msg = runner.step()
    assert BTC in runner.trades
    assert "holding long" in msg


def test_open_unrealized_reads_live_feed(tmp_path):
    client = PxClient({BTC: CROSS_UP}, {BTC: 110.0})
    runner = _runner(tmp_path, client, (BTC,), dry_run=False)
    runner.trades[BTC] = OpenTrade("long", 1.0, 100.0, 90.0, 120.0, 5.0)
    client.positions[BTC] = {"side": "long", "contracts": 1.0, "unrealized_pnl": -350.0}
    assert runner._open_unrealized() == -350.0
    client.positions[BTC] = {"side": "long", "contracts": 1.0}  # feed w/o upnl
    assert runner._open_unrealized() == 0.0


def test_same_side_cap_blocks_third(tmp_path):
    closes = {BTC: CROSS_UP, ETH: CROSS_UP, SOL: CROSS_UP}
    prices = {BTC: 110.0, ETH: 110.0, SOL: 110.0}
    runner = _runner(tmp_path, PxClient(closes, prices), (BTC, ETH, SOL))
    msg = runner.step()
    assert set(runner.trades) == {BTC, ETH}
    assert "SOL: max long positions (2/2)" in msg


def test_same_side_cap_allows_opposite(tmp_path):
    closes = {BTC: CROSS_UP, ETH: CROSS_UP, SOL: CROSS_DOWN}
    prices = {BTC: 110.0, ETH: 110.0, SOL: 90.0}
    runner = _runner(tmp_path, PxClient(closes, prices), (BTC, ETH, SOL))
    runner.step()
    assert set(runner.trades) == {BTC, ETH, SOL}
    assert runner.trades[SOL].side == "short"


def test_same_side_default_and_env(tmp_path, monkeypatch):
    monkeypatch.delenv("MAX_SAME_SIDE", raising=False)
    assert Settings.from_env(tmp_path).max_same_side == 2
    monkeypatch.setenv("MAX_SAME_SIDE", "1")
    assert Settings.from_env(tmp_path).max_same_side == 1
