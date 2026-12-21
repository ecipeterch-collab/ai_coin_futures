"""Web-dashboard link: status file, pause flag, one-shot commands (no network)."""

import json

import pytest

from config import Settings
from journal import Journal
from runner import FuturesRunner
from weblink import (
    CMD_FILENAME,
    PAUSE_FILENAME,
    read_pause,
    read_status,
    take_command,
    write_command,
    write_pause,
    write_status,
)


class FakeClient:
    def __init__(self):
        self.closes = [100.0] * 10 + [110.0]
        self.price = 110.0
        self.equity = 10000.0
        self.position = None
        self.orders = []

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
        return []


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


def test_pause_blocks_new_entries(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    write_pause(tmp_path, True)
    msg = runner.step()
    assert runner.trades == {}
    assert client.orders == []
    assert "paused" in msg


def test_resume_allows_entries(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    write_pause(tmp_path, True)
    assert "paused" in runner.step()
    write_pause(tmp_path, False)
    msg = runner.step()
    assert BTC in runner.trades
    assert "opened long" in msg


def test_pause_keeps_managing_position(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    assert BTC in runner.trades
    write_pause(tmp_path, True)
    client.price = 90.0  # below the stop (3x ATR)
    msg = runner.step()
    assert runner.trades == {}
    assert "stop" in msg


def test_flatten_closes_position(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    write_command(tmp_path, "flatten")
    msg = runner.step()
    assert runner.trades == {}
    assert any(o[0] == "close" for o in client.orders)
    assert "manual-flatten" in msg
    assert take_command(tmp_path) is None  # consumed
    events = [e["event"] for e in runner.journal.read_all()]
    assert "cmd" in events


def test_flatten_without_position(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    write_command(tmp_path, "flatten")
    msg = runner.step()
    assert runner.trades == {}
    assert client.orders == []
    assert msg == "cmd: flatten (no position)"


def test_corrupt_cmd_ignored(tmp_path):
    (tmp_path / CMD_FILENAME).write_text("{nope", encoding="utf-8")
    client = FakeClient()
    runner = _runner(tmp_path, client)
    msg = runner.step()
    assert BTC in runner.trades
    assert "opened long" in msg
    assert not (tmp_path / CMD_FILENAME).exists()


def test_status_file_written(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    data = read_status(tmp_path)
    assert data is not None
    assert data["mode"] == "testnet"
    assert data["symbol"] == "BTC/USDT:USDT"
    assert data["paused"] is False
    assert data["equity_usdt"] == 10000.0
    assert data["position"]["side"] == "long"
    assert "updated_at" in data
    assert "opened long" in data["last_result"]
    assert data["error"] is None


def test_status_marks_pause(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    write_pause(tmp_path, True)
    runner.step()
    assert read_status(tmp_path)["paused"] is True
    assert read_pause(tmp_path) is True


def test_status_written_on_error(tmp_path):
    class BoomClient(FakeClient):
        def equity_usdt(self):
            raise RuntimeError("boom")

    runner = _runner(tmp_path, BoomClient())
    with pytest.raises(RuntimeError):
        runner.step()
    data = read_status(tmp_path)
    assert data is not None
    assert "boom" in (data["error"] or "")


def test_weblink_file_roundtrip(tmp_path):
    assert read_pause(tmp_path) is False
    assert read_status(tmp_path) is None
    assert take_command(tmp_path) is None
    write_pause(tmp_path, True)
    assert read_pause(tmp_path) is True
    assert (tmp_path / PAUSE_FILENAME).exists()
    write_status(tmp_path, {"mode": "dry-run"})
    assert read_status(tmp_path) == {"mode": "dry-run"}
    write_command(tmp_path, "flatten")
    cmd = take_command(tmp_path)
    assert cmd and cmd["action"] == "flatten"
    assert take_command(tmp_path) is None
    with pytest.raises(ValueError):
        write_command(tmp_path, "halt-everything")


def test_pause_file_survives_binary_garbage(tmp_path):
    (tmp_path / PAUSE_FILENAME).write_text("\x00\x01", encoding="utf-8")
    assert read_pause(tmp_path) is False


def test_dry_run_needs_no_private_endpoints(tmp_path):
    """Paper mode works even with dead exchange auth (futures testnet ban)."""

    class NoAuthClient(FakeClient):
        def equity_usdt(self):
            raise RuntimeError("testnet/sandbox not supported")

    client = NoAuthClient()
    runner = _runner(tmp_path, client, dry_run=True)
    msg = runner.step()
    assert BTC in runner.trades
    assert "dry-open" in msg
    assert read_status(tmp_path)["equity_usdt"] == 10000.0
