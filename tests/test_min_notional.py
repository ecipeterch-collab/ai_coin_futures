"""Live entries skip (instead of exchange reject) when notional < minimum."""

from types import SimpleNamespace

from config import Settings
from exchange import FuturesClient
from journal import Journal
from runner import FuturesRunner
from strategy import FuturesSignal

BTC = "BTC/USDT:USDT"


class MinClient:
    """Fake live exchange with configurable equity and min notional."""

    def __init__(self, equity=159.94, minimum=50.0):
        self.equity = equity
        self.minimum = minimum
        self.entries = []

    def equity_usdt(self):
        return self.equity

    def round_qty(self, symbol, qty):
        return round(qty, 6)

    def min_notional(self, symbol=None):
        return self.minimum

    def market_entry(self, symbol, side, qty):
        self.entries.append((symbol, side, qty))
        return {"id": "1"}

    def place_disaster_stop(self, symbol, side, qty, stop_price):
        return {"id": "2"}


class LegacyClient(MinClient):
    """Fake without min_notional (backward compat: guard skipped)."""

    min_notional = None


def _settings(**over):
    kw = dict(dry_run=False, symbols=(BTC,), risk_pct=0.5, leverage=3)
    kw.update(over)
    return Settings(**kw)


def _runner(tmp_path, client, **over):
    return FuturesRunner(_settings(**over), client=client, journal=Journal(tmp_path / "j.jsonl"))


def _sig(price=100000.0, stop_dist=3000.0):
    return FuturesSignal("long", price, 1000.0, 60.0, stop_dist, 2500.0, "test pattern")


def test_live_skips_when_notional_below_minimum(tmp_path):
    # risk $0.80 / stop 3000 -> qty 0.000267 -> notional $26.70 < $50
    client = MinClient()
    runner = _runner(tmp_path, client)
    msg = runner._enter(BTC, 100000.0, _sig())
    assert "notional 26.70" in msg
    assert "add funds" in msg
    assert client.entries == []
    assert BTC not in runner.trades
    warns = [e for e in runner.journal.read_all() if e["event"] == "warn"]
    assert warns and "notional" in warns[-1]["detail"]


def test_live_proceeds_when_notional_above_minimum(tmp_path):
    # risk $0.80 / stop 1000 -> qty 0.0008 -> notional $80.00 >= $50
    client = MinClient()
    runner = _runner(tmp_path, client)
    msg = runner._enter(BTC, 100000.0, _sig(stop_dist=1000.0))
    assert "opened long" in msg
    assert len(client.entries) == 1
    assert BTC in runner.trades


def test_live_skips_check_when_client_has_no_min_notional(tmp_path):
    client = LegacyClient()
    runner = _runner(tmp_path, client)
    msg = runner._enter(BTC, 100000.0, _sig())
    assert "opened long" in msg


def test_dry_run_ignores_min_notional(tmp_path):
    client = MinClient()
    runner = _runner(tmp_path, client, dry_run=True)
    msg = runner._enter(BTC, 100000.0, _sig())
    assert "dry-open long" in msg


def _exchange_with_markets(markets):
    client = FuturesClient.__new__(FuturesClient)
    client.settings = SimpleNamespace(primary_symbol=BTC)
    client.ex = SimpleNamespace(markets=markets)
    return client


def test_min_notional_reads_market_limits():
    client = _exchange_with_markets({BTC: {"limits": {"cost": {"min": 50}}}})
    assert client.min_notional(BTC) == 50.0


def test_min_notional_falls_back_to_50():
    assert _exchange_with_markets({}).min_notional(BTC) == 50.0
    assert _exchange_with_markets({BTC: {}}).min_notional(BTC) == 50.0
