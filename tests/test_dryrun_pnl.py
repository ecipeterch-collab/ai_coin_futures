"""Dry-run PnL is visible in aggregates while dry-run mode is on (no network)."""

from datetime import date

from config import Settings
from journal import Journal
from runner import FuturesRunner
from weblink import read_status


BTC = "BTC/USDT:USDT"


def _settings(**over):
    kw = dict(
        ema_fast=3, ema_slow=5, rsi_period=3, atr_period=3, dry_run=True,
        symbols=(BTC,),
    )
    kw.update(over)
    return Settings(**kw)


def _dry_close(journal, pnl):
    journal.log("close", dry_run=True, symbol=BTC, side="long", qty=0.1,
                entry=100.0, exit=110.0, pnl_usdt=pnl, reason="tp")


def test_realized_today_excludes_dry_run_by_default(tmp_path):
    journal = Journal(tmp_path / "j.jsonl")
    _dry_close(journal, 50.0)
    assert journal.realized_today(date.today()) == 0.0


def test_realized_today_includes_dry_run_on_request(tmp_path):
    journal = Journal(tmp_path / "j.jsonl")
    _dry_close(journal, 50.0)
    _dry_close(journal, -20.0)
    assert journal.realized_today(date.today(), include_dry_run=True) == 30.0


def test_dry_run_status_includes_dry_run_pnl(tmp_path):
    journal = Journal(tmp_path / "j.jsonl")
    _dry_close(journal, 50.0)
    runner = FuturesRunner(_settings(), client=object(), journal=journal)
    runner._write_status("flat: no cross", None)
    status = read_status(tmp_path)
    assert status["mode"] == "dry-run"
    assert status["realized_today_usdt"] == 50.0


def test_live_status_excludes_dry_run_pnl(tmp_path):
    journal = Journal(tmp_path / "j.jsonl")
    _dry_close(journal, 50.0)
    runner = FuturesRunner(_settings(dry_run=False), client=object(), journal=journal)
    runner._write_status("flat: no cross", None)
    status = read_status(tmp_path)
    assert status["mode"] != "dry-run"
    assert status["realized_today_usdt"] == 0.0
