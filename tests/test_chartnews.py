"""chartnews mode: pattern entries, news priority, time exit (no network)."""

import time

import pytest

import runner as runner_mod
from config import Settings
from journal import Journal
from runner import FuturesRunner

BTC = "BTC/USDT:USDT"


class FakeClient:
    def __init__(self):
        self.bars = [
            {"ts": i, "open": 100.0, "high": 100.5, "low": 99.5,
             "close": 100.0, "volume": 1.0}
            for i in range(30)
        ]
        self.price = 100.0

    def klines(self, symbol=None, limit=120):
        return self.bars[-limit:]

    def mark_price(self, symbol=None):
        return self.price

    def equity_usdt(self):
        return 10000.0

    def get_position(self, symbol=None):
        return None

    def round_qty(self, symbol, qty):
        return round(qty, 6)


def _settings(**over):
    kw = dict(
        signal_mode="chartnews", dry_run=True, symbols=(BTC,),
        rsi_period=3, atr_period=3, pattern_box_n=5, pattern_pivot_n=5,
        news_enabled=False, chop_adx_min=0.0,  # chop gate covered separately
    )
    kw.update(over)
    return Settings(**kw)


def _runner(tmp_path, client, **over):
    return FuturesRunner(_settings(**over), client=client,
                         journal=Journal(tmp_path / "j.jsonl"))


def test_chartnews_pattern_entry(tmp_path):
    client = FakeClient()
    client.bars[-1] = {"ts": 29, "open": 100.0, "high": 103.5, "low": 102.5,
                       "close": 103.0, "volume": 3.0}
    client.price = 103.0
    runner = _runner(tmp_path, client)
    msg = runner.step()
    assert runner.trades[BTC].side == "long"
    assert "dry-open long" in msg and "box break" in msg


def test_chartnews_news_beats_pattern(tmp_path, monkeypatch):
    client = FakeClient()
    now = int(time.time() * 1000)
    monkeypatch.setattr(
        runner_mod, "fetch_latest",
        lambda: [{"id": "n1", "title": "Binance Will Delist Bitcoin (BTC)",
                  "ts": now - 60_000}],
    )
    runner = _runner(tmp_path, client, news_enabled=True)
    runner.step()
    assert runner.trades[BTC].side == "short"
    opens = [e for e in runner.journal.read_all() if e["event"] == "open"]
    assert opens and "news" in opens[-1]["reason"]
    # consumed: second cycle holds instead of re-entering
    msg = runner.step()
    assert runner.trades[BTC].side == "short" and "holding short" in msg


def test_chartnews_time_exit(tmp_path):
    client = FakeClient()
    client.bars[-1] = {"ts": 29, "open": 100.0, "high": 103.5, "low": 102.5,
                       "close": 103.0, "volume": 3.0}
    client.price = 103.0
    runner = _runner(tmp_path, client, time_exit_min=60)
    runner.step()
    assert BTC in runner.trades
    runner.trades[BTC].opened_at -= 3700
    msg = runner.step()
    assert runner.trades == {}
    closes = [e for e in runner.journal.read_all() if e["event"] == "close"]
    assert closes and closes[-1]["reason"] == "time"
    assert "time" in msg


def test_signal_mode_from_env(tmp_path, monkeypatch):
    monkeypatch.delenv("SIGNAL_MODE", raising=False)
    (tmp_path / ".env").write_text("SIGNAL_MODE=chartnews\n", encoding="utf-8")
    assert Settings.from_env(tmp_path).signal_mode == "chartnews"
    monkeypatch.delenv("SIGNAL_MODE", raising=False)
    (tmp_path / ".env").write_text("SIGNAL_MODE=bogus\n", encoding="utf-8")
    with pytest.raises(ValueError, match="SIGNAL_MODE"):
        Settings.from_env(tmp_path)
