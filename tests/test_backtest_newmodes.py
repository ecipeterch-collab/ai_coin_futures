"""New entry modes (turtle/fear/session/funding) on synthetic data.

No network, no API keys. Pre-registered live validation for each mode:
7 symbols, PF > 1.2 and t > 1.5 or the mode is killed.
"""

import pytest

from backtest import (
    BacktestParams,
    is_flip_exit,
    run_backtest,
)

HOUR = 3_600_000


def _k(ts, o, h, l, c):
    return {"ts": ts, "open": o, "high": h, "low": l, "close": c}


def _series(closes, start_ts=0):
    return [
        _k(start_ts + i * HOUR, c, c + 0.5, c - 0.5, c)
        for i, c in enumerate(closes)
    ]


def _params(**over):
    kw = dict(ema_fast=3, ema_slow=5, rsi_period=3, atr_period=3)
    kw.update(over)
    return BacktestParams(**kw)


BTC = "BTC/USDT:USDT"
JUMP = [100.0] * 20 + [110.0]
CLIMB = [112.0, 114.0, 116.0, 118.0, 120.0, 122.0, 124.0, 126.0, 128.0, 130.0]


def _hl(closes):
    return [c + 0.5 for c in closes], [c - 0.5 for c in closes]


def test_turtle_entry_on_55bar_high():
    import backtest as bt

    p = _params(entry_mode="turtle", turtle_entry_n=55, turtle_exit_n=20)
    closes = [100.0] * 60 + [110.0]
    highs, lows = _hl(closes)
    out = bt.compute_entry(closes, highs, lows, p)
    assert out is not None and out[0] == "long"

    closes = [100.0] * 60 + [90.0]
    highs, lows = _hl(closes)
    out = bt.compute_entry(closes, highs, lows, p)
    assert out is not None and out[0] == "short"

    flat = [100.0] * 61
    highs, lows = _hl(flat)
    assert bt.compute_entry(flat, highs, lows, p) is None

    assert bt.compute_entry([100.0] * 10, [100.5] * 10, [99.5] * 10, p) is None


def test_turtle_flip_uses_exit_channel():
    p = _params(entry_mode="turtle", turtle_entry_n=55, turtle_exit_n=20)
    closes = [100.0] * 60 + [90.0]
    highs, lows = _hl(closes)
    assert is_flip_exit("long", closes, highs, lows, p) is True
    assert is_flip_exit("short", closes, highs, lows, p) is False

    closes = [100.0] * 60 + [110.0]
    highs, lows = _hl(closes)
    assert is_flip_exit("short", closes, highs, lows, p) is True
    assert is_flip_exit("long", closes, highs, lows, p) is False


def test_turtle_engine_takes_jump():
    result = run_backtest(
        {BTC: _series(JUMP + CLIMB)},
        _params(entry_mode="turtle", turtle_entry_n=5, turtle_exit_n=3),
    )
    assert len(result["trades"]) >= 1
    assert result["trades"][0].side == "long"
    assert result["trades"][0].reason == "take-profit"


def test_fear_entry_branches(monkeypatch):
    import backtest as bt

    p = _params(entry_mode="fear", fear_rsi_long=15.0, fear_rsi_short=85.0)
    monkeypatch.setattr(bt, "rsi_series", lambda v, period=14: [50.0, 10.0])
    monkeypatch.setattr(bt, "atr_series", lambda h, l, c, period=14: [1.0, 2.0])
    out = bt.compute_entry([1.0] * 10, [1.0] * 10, [1.0] * 10, p)
    assert out is not None and out[0] == "long"
    assert out[1] == 2.0 * 1.5 and out[2] == 2.0 * 2.5

    monkeypatch.setattr(bt, "rsi_series", lambda v, period=14: [50.0, 50.0])
    assert bt.compute_entry([1.0] * 10, [1.0] * 10, [1.0] * 10, p) is None

    monkeypatch.setattr(bt, "rsi_series", lambda v, period=14: [50.0, 90.0])
    out = bt.compute_entry([1.0] * 10, [1.0] * 10, [1.0] * 10, p)
    assert out is not None and out[0] == "short"


def test_fear_engine_crash_goes_long():
    crash = [100.0] * 12 + [95.0, 90.0, 85.0, 80.0] + [95.0] * 10
    result = run_backtest({BTC: _series(crash)}, _params(entry_mode="fear"))
    assert len(result["trades"]) >= 1
    assert {t.side for t in result["trades"]} == {"long"}


def test_fear_and_funding_never_flip():
    closes = [100.0] * 25 + [110.0]
    highs, lows = _hl(closes)
    for mode in ("fear", "funding"):
        p = _params(entry_mode=mode)
        assert is_flip_exit("long", closes, highs, lows, p) is False
        assert is_flip_exit("short", closes, highs, lows, p) is False


def test_session_gate_allows_us_hours_only():
    import backtest as bt
    from datetime import datetime, timezone

    p = _params(entry_mode="session", donchian_n=5)
    closes = [100.0] * 8 + [110.0]
    highs, lows = _hl(closes)
    us = int(datetime(2026, 6, 1, 14, 0, tzinfo=timezone.utc).timestamp() * 1000)
    asia = int(datetime(2026, 6, 1, 2, 0, tzinfo=timezone.utc).timestamp() * 1000)
    out = bt.compute_entry(closes, highs, lows, p, ts_ms=us)
    assert out is not None and out[0] == "long"
    assert bt.compute_entry(closes, highs, lows, p, ts_ms=asia) is None
    assert bt.compute_entry(closes, highs, lows, p) is None


def test_session_flip_mirrors_breakout():
    p = _params(entry_mode="session", donchian_n=5)
    closes = [100.0] * 8 + [90.0]
    highs, lows = _hl(closes)
    assert is_flip_exit("long", closes, highs, lows, p) is True
    assert is_flip_exit("short", closes, highs, lows, p) is False


def test_funding_entry_fades_extreme():
    import backtest as bt

    p = _params(entry_mode="funding", funding_thr_bps=5.0)
    closes = [100.0 + i for i in range(30)]
    highs, lows = _hl(closes)
    out = bt.compute_entry(closes, highs, lows, p, funding_rate=0.001)
    assert out is not None and out[0] == "short"
    out = bt.compute_entry(closes, highs, lows, p, funding_rate=-0.001)
    assert out is not None and out[0] == "long"
    assert bt.compute_entry(closes, highs, lows, p, funding_rate=0.0001) is None
    assert bt.compute_entry(closes, highs, lows, p, funding_rate=None) is None


def test_time_exit_closes_at_max_hold():
    klines = _series(JUMP + CLIMB)
    result = run_backtest({BTC: klines}, _params(max_hold_bars=2))
    assert len(result["trades"]) >= 1
    assert result["trades"][0].reason == "time"


def test_actual_funding_added_to_trade():
    klines = _series(JUMP + CLIMB)
    fmap = {BTC: [(21 * HOUR, 0.001), (23 * HOUR, -0.0005), (99 * HOUR, 0.01)]}
    result = run_backtest({BTC: klines}, _params(), funding_by_symbol=fmap)
    t = result["trades"][0]
    expect = round(t.qty * t.entry_px * 0.0005, 4)
    assert t.funding > 0
    assert abs(t.funding - expect) < 0.01


def test_fetch_funding_parses_and_caches(tmp_path, monkeypatch):
    import backtest as bt

    calls = []
    rows = [
        {"symbol": "BTCUSDT", "fundingTime": 1000, "fundingRate": "0.0001"},
        {"symbol": "BTCUSDT", "fundingTime": 2000, "fundingRate": "-0.0002"},
    ]

    def _fake(url):
        calls.append(url)
        return rows if len(calls) == 1 else []

    monkeypatch.setattr(bt, "_request_json", _fake)
    out = bt.fetch_funding(BTC, cache_dir=tmp_path)
    assert out == [(1000, 0.0001), (2000, -0.0002)]
    assert "fundingRate" in calls[0] and "BTCUSDT" in calls[0]
    assert len(calls) == 2  # second page empty -> history exhausted
    out2 = bt.fetch_funding(BTC, cache_dir=tmp_path)
    assert out2 == out and len(calls) == 2

    with pytest.raises(ValueError, match="bad --symbols entry"):
        bt.fetch_funding("1", cache_dir=tmp_path, refresh=True)
