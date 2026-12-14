"""Surge-scan entries with BTC regime + rotation stages (backtest-only).

No network, no API keys. Pre-registered live validation for surge v2
(panic blocks longs only): top-100 universe, 15m x8000, PF > 1.2 and
t > 1.5 or the mode is killed. v1 (panic blocked everything) died at
PF 0.94 / t -0.4 on 2026-12-14.
"""

import json

import pytest

from backtest import BacktestParams, run_backtest
from surge import (
    SurgeParams,
    bar_roc,
    btc_direction,
    in_macro_blackout,
    load_macro_events,
    market_stage,
    rvol,
    surge_entry_at,
    surge_trigger,
)

BAR = 900_000  # 15m
PEPE = "PEPE/USDT:USDT"
BTC = "BTC/USDT:USDT"


def _sp(**over):
    kw = dict(rvol_n=5, atr_period=3, pullback_ema=3, confirm_bars=2)
    kw.update(over)
    return SurgeParams(**kw)


def _params(**over):
    kw = dict(
        entry_mode="surge", atr_period=3,
        surge_rvol_n=5, surge_pullback_ema=3, surge_confirm_bars=2,
        surge_cooldown_bars=8, surge_hold_bars=8,
        btc_ema_fast=3, btc_ema_slow=5,
        stop_mult=1.5, tp_mult=2.5, risk_pct=0.5,
    )
    kw.update(over)
    return BacktestParams(**kw)


def _k(ts, o, h, l, c, q=100.0):
    return {"ts": ts, "open": o, "high": h, "low": l, "close": c, "qvol": q}


def _flat_klines(n, px, start_ts=0, q=100.0):
    return [_k(start_ts + i * BAR, px, px + 0.5, px - 0.5, px, q) for i in range(n)]


def test_bar_roc_and_rvol():
    assert bar_roc([100.0, 103.0]) == pytest.approx(3.0)
    assert bar_roc([100.0], 1) is None
    assert bar_roc([0.0, 0.0]) is None
    assert rvol([100.0] * 5 + [400.0], 5) == pytest.approx(4.0)
    assert rvol([100.0] * 5, 5) is None
    assert rvol([0.0] * 5 + [400.0], 5) is None


def test_surge_trigger_long_and_short():
    p = _sp()
    closes = [100.0] * 10 + [103.0]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    qvols = [100.0] * 10 + [400.0]
    btc = [50000.0] * 11
    trig = surge_trigger(closes, highs, lows, qvols, btc, p)
    assert trig is not None and trig.side == "long"
    assert trig.roc == pytest.approx(3.0)

    closes = [100.0] * 10 + [97.0]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    trig = surge_trigger(closes, highs, lows, qvols, btc, p)
    assert trig is not None and trig.side == "short"


def test_surge_trigger_each_gate_blocks():
    p = _sp()
    closes = [100.0] * 10 + [103.0]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    btc = [50000.0] * 11
    # weak volume
    assert surge_trigger(closes, highs, lows, [100.0] * 10 + [150.0], btc, p) is None
    # BTC sympathy: alt merely follows BTC
    btc_up = [50000.0] * 10 + [51500.0]
    assert surge_trigger(closes, highs, lows, [100.0] * 10 + [400.0], btc_up, p) is None
    # small move
    small = [100.0] * 10 + [101.0]
    assert surge_trigger(small, [c + 0.5 for c in small], [c - 0.5 for c in small],
                         [100.0] * 10 + [400.0], btc, p) is None
    # move tiny vs ATR
    assert surge_trigger(closes, highs, lows, [100.0] * 10 + [400.0], btc,
                         _sp(atr_mult=100.0)) is None
    # short data
    assert surge_trigger([100.0] * 3, [100.5] * 3, [99.5] * 3,
                         [100.0] * 3, [50000.0] * 3, p) is None


def _confirm_bars():
    # bars 0-7 flat, bar 8 trigger (+3% on 4x volume), bar 9 pullback confirm.
    closes = [100.0] * 8 + [103.0, 102.8]
    opens = [100.0] * 8 + [100.0, 102.5]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    highs[8], lows[8] = 103.2, 102.5
    highs[9], lows[9] = 103.0, 102.0
    qvols = [100.0] * 8 + [400.0, 120.0]
    btc = [50000.0] * 10
    return closes, highs, lows, opens, qvols, btc


def test_surge_entry_pullback_confirm():
    p = _sp()
    closes, highs, lows, opens, qvols, btc = _confirm_bars()
    out = surge_entry_at(closes, highs, lows, opens, qvols, btc, p,
                         stop_mult=1.5, tp_mult=2.5)
    assert out is not None and out.side == "long"
    assert out.trig_roc == pytest.approx(3.0)
    assert out.stop_dist > 0 and out.tp_dist > 0


def test_surge_entry_no_confirm_or_dead():
    p = _sp()
    # confirm bar loses the pullback EMA -> no entry.
    closes, highs, lows, opens, qvols, btc = _confirm_bars()
    closes[9], opens[9], lows[9] = 101.0, 102.5, 100.5
    assert surge_entry_at(closes, highs, lows, opens, qvols, btc, p,
                          stop_mult=1.5, tp_mult=2.5) is None
    # mid-setup close below the EMA kills the setup even if it recovers.
    closes = [100.0] * 8 + [103.0, 101.0, 102.8]
    opens = [100.0] * 8 + [100.0, 102.5, 102.0]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    highs[8], lows[8] = 103.2, 102.5
    lows[10] = 102.0
    qvols = [100.0] * 8 + [400.0, 120.0, 120.0]
    btc = [50000.0] * 11
    assert surge_entry_at(closes, highs, lows, opens, qvols, btc, p,
                          stop_mult=1.5, tp_mult=2.5) is None


def test_btc_direction_branches():
    assert btc_direction([100.0 + i for i in range(30)], fast=3, slow=5) == "long_only"
    assert btc_direction([130.0 - i for i in range(30)], fast=3, slow=5) == "short_only"
    assert btc_direction([100.0] * 30, fast=3, slow=5) == "both"
    assert btc_direction([100.0] * 3, fast=3, slow=5) == "both"  # warmup fail-open


def test_market_stage_branches():
    p = _sp()
    dump = [100.0, 100.0, 100.0, 100.0, 95.0]
    st = market_stage(dump, p)
    assert (st.name, st.block_longs) == ("dump", True)
    lead = [100.0, 100.0, 100.0, 100.0, 103.0]
    st = market_stage(lead, p, majors_roc=[0.5, 1.0])
    assert (st.name, st.alt_roc_mult) == ("btc_lead", 1.25)
    st = market_stage(lead, p)  # no majors data -> no boost
    assert (st.name, st.alt_roc_mult) == ("normal", 1.0)
    st = market_stage([100.0] * 5, p, breadth=40.0)
    assert (st.name, st.risk_mult, st.hold_bars) == ("late", 0.5, p.late_hold_bars)
    st = market_stage(dump, p, breadth=40.0)  # dump + late combine
    assert st.block_longs and st.risk_mult == 0.5


def test_macro_blackout_and_loader(tmp_path):
    ev = 1_700_000_000_000
    assert in_macro_blackout(ev, [ev], 1.0) is True
    assert in_macro_blackout(ev + 30 * 60_000, [ev], 1.0) is True
    assert in_macro_blackout(ev + 2 * 3_600_000, [ev], 1.0) is False
    assert in_macro_blackout(ev, [], 1.0) is False
    assert in_macro_blackout(ev, [ev], 0.0) is False
    assert load_macro_events(None) == []
    assert load_macro_events(str(tmp_path / "nope.json")) == []
    fp = tmp_path / "macro.json"
    fp.write_text(json.dumps(["2026-01-28T19:00Z", ev]), encoding="utf-8")
    got = load_macro_events(str(fp))
    assert got == sorted(got) and ev in got and len(got) == 2
    fp.write_text(json.dumps({"no": "list"}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_macro_events(str(fp))
    fp.write_text(json.dumps(["not a date"]), encoding="utf-8")
    with pytest.raises(ValueError):
        load_macro_events(str(fp))


def _surge_klines():
    # 45 bars: 28 flat, trigger@28, confirm@29, climb into take-profit.
    closes = [100.0] * 28 + [103.0, 102.8] + [104.0, 105.0, 106.0, 107.0, 108.0] + [108.0] * 10
    opens = [100.0] * 28 + [100.0, 102.5] + [102.8, 104.0, 105.0, 106.0, 107.0] + [108.0] * 10
    kl = [
        _k(i * BAR, o, c + 0.5, c - 0.5, c)
        for i, (o, c) in enumerate(zip(opens, closes))
    ]
    kl[28] = _k(28 * BAR, 100.0, 103.2, 102.5, 103.0, 400.0)
    kl[29] = _k(29 * BAR, 102.5, 103.0, 102.0, 102.8, 120.0)
    return kl


def test_surge_engine_takes_confirmed_long():
    r = run_backtest({PEPE: _surge_klines(), BTC: _flat_klines(45, 50000.0)}, _params())
    assert len(r["trades"]) == 1
    t = r["trades"][0]
    assert (t.side, t.reason) == ("long", "take-profit")


def test_surge_btc_dump_blocks_longs():
    kl = _surge_klines()
    btc = [
        _k(i * BAR, px, px + 50.0, px - 50.0, px)
        for i, px in enumerate(50000.0 - i * 500.0 for i in range(45))
    ]
    r = run_backtest({PEPE: kl, BTC: btc}, _params())
    assert all(t.side != "long" for t in r["trades"])
    assert r["skipped"]["btc"] >= 1


def test_surge_panic_blocks_entries():
    kl = _surge_klines()
    btc = _flat_klines(45, 50000.0)
    btc[29] = _k(29 * BAR, 50000.0, 50000.0, 48900.0, 49000.0)
    for i in range(30, 45):
        btc[i] = _k(i * BAR, 49000.0, 49050.0, 48950.0, 49000.0)
    r = run_backtest({PEPE: kl, BTC: btc}, _params())
    assert r["trades"] == []
    assert r["skipped"]["panic"] >= 1


def test_surge_panic_allows_shorts():
    # v2: BTC crash blocks longs, but the mirror dump still shorts.
    closes = [100.0] * 28 + [97.0, 97.2] + [96.0, 95.0, 94.0, 93.0, 92.0] + [92.0] * 10
    opens = [100.0] * 28 + [100.0, 97.5] + [97.2, 96.0, 95.0, 94.0, 93.0] + [92.0] * 10
    kl = [_k(i * BAR, o, c + 0.5, c - 0.5, c) for i, (o, c) in enumerate(zip(opens, closes))]
    kl[28] = _k(28 * BAR, 100.0, 100.5, 96.8, 97.0, 400.0)
    kl[29] = _k(29 * BAR, 97.5, 98.0, 96.9, 97.2, 120.0)
    btc = _flat_klines(45, 50000.0)
    btc[29] = _k(29 * BAR, 50000.0, 50000.0, 48900.0, 49000.0)
    for i in range(30, 45):
        btc[i] = _k(i * BAR, 49000.0, 49050.0, 48950.0, 49000.0)
    r = run_backtest({PEPE: kl, BTC: btc}, _params())
    assert [(t.side, t.reason) for t in r["trades"]] == [("short", "take-profit")]


def test_surge_cooldown_blocks_same_side():
    closes = [100.0] * 28 + [103.0, 102.8] + [104.0, 105.0, 106.0, 107.0, 107.0, 107.0]
    closes += [110.2, 109.9] + [109.9] * 7
    opens = [100.0] * 28 + [100.0, 102.5] + [102.8, 104.0, 105.0, 106.0, 107.0, 107.0]
    opens += [107.0, 109.5] + [109.9] * 7
    kl = [_k(i * BAR, o, c + 0.5, c - 0.5, c) for i, (o, c) in enumerate(zip(opens, closes))]
    kl[28] = _k(28 * BAR, 100.0, 103.2, 102.5, 103.0, 400.0)
    kl[29] = _k(29 * BAR, 102.5, 103.0, 102.0, 102.8, 120.0)
    kl[36] = _k(36 * BAR, 107.0, 110.5, 109.5, 110.2, 400.0)
    kl[37] = _k(37 * BAR, 109.5, 110.1, 109.0, 109.9, 120.0)
    r = run_backtest({PEPE: kl, BTC: _flat_klines(45, 50000.0)}, _params())
    assert len(r["trades"]) == 1  # second pump dies in cooldown
    assert r["skipped"]["cooldown"] >= 1


def test_surge_opposite_flip_allowed():
    closes = [100.0] * 28 + [103.0, 102.8] + [104.0, 105.0, 106.0, 107.0, 107.0, 107.0]
    closes += [103.8, 104.2] + [103.0, 102.0, 101.0, 100.0, 99.0, 98.0, 97.0]
    opens = [100.0] * 28 + [100.0, 102.5] + [102.8, 104.0, 105.0, 106.0, 107.0, 107.0]
    opens += [107.0, 104.3] + [104.2, 103.0, 102.0, 101.0, 100.0, 99.0, 98.0]
    kl = [_k(i * BAR, o, c + 0.5, c - 0.5, c) for i, (o, c) in enumerate(zip(opens, closes))]
    kl[28] = _k(28 * BAR, 100.0, 103.2, 102.5, 103.0, 400.0)
    kl[29] = _k(29 * BAR, 102.5, 103.0, 102.0, 102.8, 120.0)
    kl[36] = _k(36 * BAR, 107.0, 107.2, 103.5, 103.8, 400.0)
    kl[37] = _k(37 * BAR, 104.3, 104.8, 103.9, 104.2, 120.0)
    r = run_backtest({PEPE: kl, BTC: _flat_klines(45, 50000.0)}, _params())
    assert [(t.side, t.reason) for t in r["trades"]] == [
        ("long", "take-profit"), ("short", "take-profit")]


def test_surge_requires_qvol_and_btc():
    kl = _flat_klines(30, 100.0)
    for k in kl:
        del k["qvol"]
    with pytest.raises(RuntimeError, match="refresh"):
        run_backtest({PEPE: kl}, _params(), btc_klines=_flat_klines(30, 50000.0))
    with pytest.raises(RuntimeError, match="BTC"):
        run_backtest({PEPE: _flat_klines(30, 100.0)}, _params())
