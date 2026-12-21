"""Runner transitions against a scripted fake exchange (no network)."""

from config import Settings
from journal import Journal
from runner import FuturesRunner


class FakeClient:
    def __init__(self):
        self.closes = [100.0] * 10 + [110.0]
        self.price = 110.0
        self.equity = 10000.0
        self.position = None
        self.orders = []
        self.cancelled = 0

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
        return self.position

    def round_qty(self, symbol, qty):
        return round(qty, 6)

    def market_entry(self, symbol, side, qty):
        self.orders.append(("entry", side, qty))
        self.position = {"side": side, "contracts": qty, "entry_price": self.price}
        return {"id": "1"}

    def market_close(self, symbol, side, qty):
        self.orders.append(("close", side, qty))
        self.position = None
        return {"id": "2"}

    def place_disaster_stop(self, symbol, side, qty, stop_price):
        self.orders.append(("stop", side, qty))
        return {"id": "3"}

    def cancel_orders(self, symbol=None):
        self.cancelled += 1
        return []

    def setup_margin(self, symbol=None):
        pass


BTC = "BTC/USDT:USDT"


def _settings(**over):
    kw = dict(
        ema_fast=3, ema_slow=5, rsi_period=3, atr_period=3, dry_run=False,
        symbols=(BTC,),
    )
    kw.update(over)
    return Settings(**kw)


def _runner(tmp_path, client, **over):
    return FuturesRunner(_settings(**over), client=client, journal=Journal(tmp_path / "j.jsonl"))


def _events(runner):
    return [e["event"] for e in runner.journal.read_all()]


def test_opens_long_on_cross(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    msg = runner.step()
    assert BTC in runner.trades
    assert runner.trades[BTC].side == "long"
    assert ("entry", "long", runner.trades[BTC].qty) in client.orders
    assert "open" in _events(runner)
    assert "opened long" in msg


def test_stop_exit(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    client.price = 90.0  # below the ~95 stop (3x ATR)
    msg = runner.step()
    assert runner.trades == {}
    assert client.position is None
    assert any(o[0] == "close" for o in client.orders)
    closes = [e for e in runner.journal.read_all() if e["event"] == "close"]
    assert closes and closes[-1]["reason"] == "stop"
    assert "stop" in msg


def test_take_profit_exit(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    client.price = 130.0  # above the ~122.5 target
    msg = runner.step()
    assert runner.trades == {}
    closes = [e for e in runner.journal.read_all() if e["event"] == "close"]
    assert closes and closes[-1]["reason"] == "take-profit"
    assert "take-profit" in msg


def test_flip_closes_on_opposite_signal(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    client.closes = [100.0] * 10 + [90.0]  # now a short cross
    client.price = 110.0  # between stop and tp so only the flip fires
    msg = runner.step()
    assert runner.trades == {}
    closes = [e for e in runner.journal.read_all() if e["event"] == "close"]
    assert closes and closes[-1]["reason"] == "flip"
    assert "flip" in msg


def test_dry_run_places_no_orders(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client, dry_run=True)
    msg = runner.step()
    assert BTC in runner.trades  # simulated virtually
    assert client.orders == []
    assert "dry-open" in msg


def test_daily_halt_blocks_entry(tmp_path):
    client = FakeClient()
    journal = Journal(tmp_path / "j.jsonl")
    journal.log("close", side="long", qty=1.0, entry=100.0, exit=90.0, pnl_usdt=-400.0, reason="stop")
    runner = FuturesRunner(_settings(), client=client, journal=journal)
    msg = runner.step()
    assert runner.trades == {}
    assert client.orders == []
    assert "halted" in msg


def test_adopts_exchange_position(tmp_path):
    client = FakeClient()
    client.position = {"side": "long", "contracts": 0.5, "entry_price": 108.0}
    runner = _runner(tmp_path, client)
    msg = runner.step()
    assert BTC in runner.trades
    assert runner.trades[BTC].side == "long"
    assert runner.trades[BTC].entry == 108.0
    assert "adopted" in msg
