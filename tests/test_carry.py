"""Carry engine math on synthetic data (no network, no API keys)."""

from carry import (
    CarryPair,
    CarryParams,
    carry_concurrency,
    carry_portfolio_curve,
    run_carry_symbol,
    scan_carry,
)

HOUR = 3_600_000
DAY = 86_400_000


def _k(ts, c):
    return {"ts": ts, "open": c, "high": c + 0.5, "low": c - 0.5, "close": c}


def _klines(closes, start_ts=0):
    return [_k(start_ts + i * HOUR, c) for i, c in enumerate(closes)]


def _cparams(**over):
    kw = dict(entry_thr_bps=3.0, exit_thr_bps=1.0)
    kw.update(over)
    return CarryParams(**kw)


BTC = "BTC/USDT:USDT"
FLAT20 = [100.0] * 20


def test_no_entry_below_threshold():
    kl = _klines(FLAT20)
    fund = [(0, 0.0001), (8 * HOUR, 0.0001)]
    pairs, left = run_carry_symbol(BTC, kl, kl, fund, 2000.0, _cparams())
    assert pairs == [] and left == 0


def test_flat_roundtrip_pays_costs_only():
    kl = _klines(FLAT20)
    fund = [(0, 0.0005), (8 * HOUR, 0.0)]
    pairs, left = run_carry_symbol(BTC, kl, kl, fund, 2000.0, _cparams())
    assert len(pairs) == 1 and left == 0
    pair = pairs[0]
    assert pair.spot_qty == 20.0 and pair.perp_qty == 20.0
    assert pair.settled == 0.0 and pair.reason == "funding-decay"
    e = pair.economics(_cparams())
    assert e["gross"] == 0.0
    assert abs(e["spot_fee"] - 4.0) < 0.01
    assert abs(e["perp_fee"] - 2.0) < 0.01
    assert abs(e["net"] + 7.6) < 0.01
    t = pair.to_closed_trade(_cparams())
    assert t.side == "carry" and abs(t.fee - 6.0) < 0.01


def test_settled_funding_becomes_income():
    kl = _klines(FLAT20)
    fund = [(0, 0.0005), (8 * HOUR, 0.0004), (16 * HOUR, 0.0)]
    pairs, _ = run_carry_symbol(BTC, kl, kl, fund, 2000.0, _cparams())
    assert len(pairs) == 1
    t = pairs[0].to_closed_trade(_cparams())
    assert t.funding < 0  # negative cost = income on the short leg
    assert abs(t.funding + 0.8) < 0.05
    assert abs(t.net + 6.8) < 0.05


def test_hedge_cancels_parallel_move():
    ramp = [100.0 + 5 * i for i in range(20)]  # 100 -> 195, both legs
    kl = _klines(ramp)
    fund = [(0, 0.0005), (10 * HOUR, 0.0)]
    pairs, _ = run_carry_symbol(BTC, kl, kl, fund, 2000.0, _cparams())
    assert len(pairs) == 1
    e = pairs[0].economics(_cparams())
    assert abs(e["gross"]) < 1e-6


def test_basis_drift_shows_in_gross():
    spot = _klines([100.0] * 20)
    perp = _klines([100.0] * 10 + [105.0] * 10)
    fund = [(0, 0.0005), (10 * HOUR, 0.0)]
    pairs, _ = run_carry_symbol(BTC, spot, perp, fund, 2000.0, _cparams())
    assert len(pairs) == 1
    e = pairs[0].economics(_cparams())
    assert abs(e["gross"] + 100.0) < 1e-6


def test_fetch_spot_klines_parses_and_caches(tmp_path, monkeypatch):
    import carry as cy

    calls = []
    rows = [
        [0, "1.0", "2.0", "0.5", "1.5"],
        [HOUR, "1.5", "2.5", "1.0", "2.0"],
    ]

    def _fake(url):
        calls.append(url)
        return rows

    monkeypatch.setattr(cy, "_request_json", _fake)
    out = cy.fetch_spot_klines(BTC, "1h", 8000, cache_dir=tmp_path)
    assert [k["close"] for k in out] == [1.5, 2.0]
    assert "api.binance.com" in calls[0] and "BTCUSDT" in calls[0]
    out2 = cy.fetch_spot_klines(BTC, "1h", 8000, cache_dir=tmp_path)
    assert out2 == out and len(calls) == 1


def test_carry_universe_needs_spot(monkeypatch):
    import carry as cy

    monkeypatch.setattr(
        cy, "select_universe", lambda n: ["BTC/USDT:USDT", "XRP/USDT:USDT"]
    )
    monkeypatch.setattr(cy, "fetch_spot_symbols", lambda: {"BTCUSDT"})
    assert cy.select_carry_universe(2) == ["BTC/USDT:USDT"]


def test_mtm_curve_marks_open_and_closed():
    p = _cparams()
    pair = CarryPair(BTC, 20.0, 100.0, 20.0, 100.0, 0, 48 * HOUR,
                     100.0, 100.0, 0.0)
    pair.net_cached = pair.economics(p)["net"]
    closes = {BTC: {
        "spot": [(0, 100.0), (24 * HOUR, 100.0), (48 * HOUR, 100.0)],
        "perp": [(0, 100.0), (24 * HOUR, 100.0), (48 * HOUR, 100.0)],
    }}
    curve, max_dd = carry_portfolio_curve([pair], closes, 10000.0)
    assert len(curve) == 3
    assert abs(curve[-1][1] - (10000.0 + pair.net_cached)) < 0.01
    assert abs(max_dd + pair.net_cached) < 0.1


def test_concurrency_counts_overlap():
    def _pair(entry, exit):
        return CarryPair(BTC, 1.0, 100.0, 1.0, 100.0, entry, exit,
                         100.0, 100.0, 0.0)

    mx, avg = carry_concurrency([_pair(0, 10 * HOUR), _pair(5 * HOUR, 15 * HOUR)])
    assert (mx, avg) == (2, 10.0)
    assert carry_concurrency([]) == (0, 0.0)


def test_scan_survives_single_symbol_failure(monkeypatch):
    import carry as cy

    kl = _klines(FLAT20)
    fund = [(0, 0.0005), (10 * HOUR, 0.0)]

    def _boom(symbol, *a, **k):
        if symbol.startswith("BAD"):
            raise RuntimeError("gone")
        return kl

    monkeypatch.setattr(cy, "fetch_spot_klines", _boom)
    monkeypatch.setattr(cy, "fetch_klines", lambda *a, **k: kl)
    monkeypatch.setattr(cy, "fetch_funding", lambda *a, **k: fund)
    scan = scan_carry(["BAD/USDT:USDT", BTC], _cparams(), "1h", 8000, False, 2000.0)
    assert len(scan["errors"]) == 1 and "BAD" in scan["errors"][0]
    assert {q.symbol for q in scan["pairs"]} == {BTC}


def test_mean_window_ignores_single_spike():
    kl = _klines([100.0] * 20)
    fund = [(0, 0.0), (4 * HOUR, 0.0), (8 * HOUR, 0.0006),
            (12 * HOUR, 0.0), (16 * HOUR, 0.0)]
    pairs, _ = run_carry_symbol(BTC, kl, kl, fund, 2000.0,
                                _cparams(mean_window=3))
    assert pairs == []
    pairs, _ = run_carry_symbol(BTC, kl, kl, fund, 2000.0,
                                _cparams(mean_window=1))
    assert len(pairs) == 1


def test_mean_window_enters_persistent_regime():
    kl = _klines([100.0] * 48)
    fund = [(0, 0.0005), (8 * HOUR, 0.0005), (16 * HOUR, 0.0005),
            (24 * HOUR, 0.0), (32 * HOUR, 0.0), (40 * HOUR, 0.0)]
    pairs, left = run_carry_symbol(BTC, kl, kl, fund, 2000.0,
                                   _cparams(mean_window=3))
    assert len(pairs) == 1 and left == 0
    assert pairs[0].entry_ts == 16 * HOUR
    assert pairs[0].exit_ts == 40 * HOUR
