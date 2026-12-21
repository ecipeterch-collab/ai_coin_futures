"""Multi-symbol runner: per-symbol entries/exits, position cap, flatten-all."""

from config import DEFAULT_SYMBOLS, Settings
from journal import Journal
from runner import FuturesRunner
from weblink import read_status, write_command, write_pause

BTC = "BTC/USDT:USDT"
ETH = "ETH/USDT:USDT"
SOL = "SOL/USDT:USDT"

CROSS_UP = [100.0] * 10 + [110.0]
FLAT = [100.0] * 11


class SymClient:
    def __init__(self, closes_by_symbol, price_by_symbol):
        self.closes_by_symbol = closes_by_symbol
        self.price_by_symbol = dict(price_by_symbol)
        self.equity = 10000.0
        self.positions = {}
        self.orders = []
        self.cancelled = []

    def klines(self, symbol=None, limit=120):
        closes = self.closes_by_symbol[symbol][-limit:]
        return [
            {"ts": i, "open": c, "high": c + 1.0, "low": c - 1.0, "close": c, "volume": 1.0}
            for i, c in enumerate(closes)
        ]

    def mark_price(self, symbol=None):
        return self.price_by_symbol[symbol]

    def equity_usdt(self):
        return self.equity

    def get_position(self, symbol=None):
        return self.positions.get(symbol)

    def round_qty(self, symbol, qty):
        return round(qty, 6)

    def market_entry(self, symbol, side, qty):
        self.orders.append(("entry", symbol, side, qty))
        self.positions[symbol] = {
            "side": side, "contracts": qty, "entry_price": self.price_by_symbol[symbol],
        }
        return {"id": "1"}

    def market_close(self, symbol, side, qty):
        self.orders.append(("close", symbol, side, qty))
        self.positions.pop(symbol, None)
        return {"id": "2"}

    def place_disaster_stop(self, symbol, side, qty, stop_price):
        self.orders.append(("stop", symbol, side, qty))
        return {"id": "3"}

    def cancel_orders(self, symbol=None):
        self.cancelled.append(symbol)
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


def test_opens_on_two_symbols(tmp_path):
    client = SymClient({BTC: CROSS_UP, ETH: CROSS_UP}, {BTC: 110.0, ETH: 110.0})
    runner = _runner(tmp_path, client, (BTC, ETH))
    msg = runner.step()
    assert set(runner.trades) == {BTC, ETH}
    entries = {o[1] for o in client.orders if o[0] == "entry"}
    assert entries == {BTC, ETH}
    assert "BTC:" in msg and "ETH:" in msg


def test_max_positions_caps_entries(tmp_path):
    closes = {BTC: CROSS_UP, ETH: CROSS_UP, SOL: CROSS_UP}
    prices = {BTC: 110.0, ETH: 110.0, SOL: 110.0}
    runner = _runner(tmp_path, SymClient(closes, prices), (BTC, ETH, SOL), max_positions=2)
    msg = runner.step()
    assert set(runner.trades) == {BTC, ETH}
    assert "SOL: max positions (2/2)" in msg


def test_exits_are_independent(tmp_path):
    client = SymClient({BTC: CROSS_UP, ETH: CROSS_UP}, {BTC: 110.0, ETH: 110.0})
    runner = _runner(tmp_path, client, (BTC, ETH))
    runner.step()
    client.price_by_symbol[BTC] = 90.0  # below the BTC stop (3x ATR)
    msg = runner.step()
    assert set(runner.trades) == {ETH}
    assert "BTC: closed BTC long (stop)" in msg
    assert "ETH: holding long" in msg
    closes = [e for e in runner.journal.read_all() if e["event"] == "close"]
    assert len(closes) == 1 and closes[0]["symbol"] == BTC


def test_flat_symbol_stays_out(tmp_path):
    client = SymClient({BTC: CROSS_UP, ETH: FLAT}, {BTC: 110.0, ETH: 100.0})
    runner = _runner(tmp_path, client, (BTC, ETH))
    msg = runner.step()
    assert set(runner.trades) == {BTC}
    assert "ETH: flat:" in msg


def test_flatten_closes_all(tmp_path):
    client = SymClient({BTC: CROSS_UP, ETH: CROSS_UP}, {BTC: 110.0, ETH: 110.0})
    runner = _runner(tmp_path, client, (BTC, ETH), dry_run=True)
    runner.step()
    assert len(runner.trades) == 2
    write_command(tmp_path, "flatten")
    msg = runner.step()
    assert runner.trades == {}
    assert msg.startswith("cmd: ")
    cmds = [e for e in runner.journal.read_all() if e["event"] == "cmd"]
    assert cmds and cmds[-1]["result"] == "closed 2"


def test_journal_events_carry_symbol(tmp_path):
    client = SymClient({BTC: CROSS_UP, ETH: CROSS_UP}, {BTC: 110.0, ETH: 110.0})
    runner = _runner(tmp_path, client, (BTC, ETH))
    runner.step()
    opens = [e for e in runner.journal.read_all() if e["event"] == "open"]
    assert {e["symbol"] for e in opens} == {BTC, ETH}


def test_status_lists_positions(tmp_path):
    client = SymClient({BTC: CROSS_UP, ETH: CROSS_UP}, {BTC: 110.0, ETH: 110.0})
    runner = _runner(tmp_path, client, (BTC, ETH))
    runner.step()
    status = read_status(tmp_path)
    assert status is not None
    assert [p["symbol"] for p in status["positions"]] == [BTC, ETH]
    assert status["position"] == status["positions"][0]
    assert status["symbols"] == [BTC, ETH]
    assert status["max_positions"] == 3


def test_paused_blocks_all_entries(tmp_path):
    client = SymClient({BTC: CROSS_UP, ETH: CROSS_UP}, {BTC: 110.0, ETH: 110.0})
    runner = _runner(tmp_path, client, (BTC, ETH))
    write_pause(tmp_path, True)
    msg = runner.step()
    assert runner.trades == {}
    assert "BTC: paused" in msg and "ETH: paused" in msg


def test_symbols_env_parsing(tmp_path, monkeypatch):
    monkeypatch.setenv("SYMBOLS", "AAA, BBB ,")
    monkeypatch.setenv("MAX_POSITIONS", "2")
    settings = Settings.from_env(tmp_path)
    assert settings.symbols == ("AAA", "BBB")
    assert settings.max_positions == 2
    assert settings.primary_symbol == "AAA"


def test_symbols_default_universe(tmp_path, monkeypatch):
    monkeypatch.delenv("SYMBOLS", raising=False)
    settings = Settings.from_env(tmp_path)
    assert settings.symbols == DEFAULT_SYMBOLS
    assert len(settings.symbols) == 7
    assert settings.primary_symbol == "BTC/USDT:USDT"
    assert settings.max_positions == 3
