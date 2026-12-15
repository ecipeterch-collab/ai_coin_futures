"""Backtest engine on synthetic candles (no network, no API keys)."""

from backtest import (
    BacktestParams,
    ClosedTrade,
    exit_for_candle,
    run_backtest,
    summarize,
    to_binance_symbol,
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


def test_to_binance_symbol():
    assert to_binance_symbol("BTC/USDT:USDT") == "BTCUSDT"
    assert to_binance_symbol("1000PEPE/USDT:USDT") == "1000PEPEUSDT"
    assert to_binance_symbol("OP/USDT:USDT") == "OPUSDT"


def test_fetch_rejects_truncated_symbol(tmp_path):
    import pytest

    from backtest import fetch_klines

    with pytest.raises(ValueError, match="bad --symbols entry"):
        fetch_klines("1", cache_dir=tmp_path, refresh=True)


def test_select_symbols_exclude():
    from backtest import select_symbols

    all_syms = "BTC/USDT:USDT,XRP/USDT:USDT,LINK/USDT:USDT"
    assert select_symbols(all_syms, "XRP,LINK") == ["BTC/USDT:USDT"]
    assert select_symbols(all_syms, "") == all_syms.split(",")
    assert select_symbols(all_syms, "xrp") == ["BTC/USDT:USDT", "LINK/USDT:USDT"]


def test_exit_priority_stop_first():
    assert exit_for_candle("long", 100.0, 120.0, 130.0, 90.0) == "stop"
    assert exit_for_candle("long", 100.0, 120.0, 125.0, 105.0) == "take-profit"
    assert exit_for_candle("long", 100.0, 120.0, 110.0, 105.0) is None
    assert exit_for_candle("short", 120.0, 100.0, 130.0, 90.0) == "stop"
    assert exit_for_candle("short", 120.0, 100.0, 115.0, 95.0) == "take-profit"
    assert exit_for_candle("short", 120.0, 100.0, 115.0, 105.0) is None


def test_run_charges_costs_on_both_sides():
    result = run_backtest({BTC: _series(JUMP + CLIMB)}, _params())
    assert len(result["trades"]) >= 1
    first = result["trades"][0]
    assert first.reason == "take-profit"
    assert first.fee > 0 and first.slip > 0
    assert first.funding == 0.0
    expect = first.gross - first.fee - first.slip - first.funding
    assert abs(first.net - expect) < 0.01
    assert result["max_drawdown"] >= 0.0


def test_candle_piercing_both_closes_as_stop():
    klines = _series(JUMP) + [_k(21 * HOUR, 110.0, 1000.0, 1.0, 110.0)]
    result = run_backtest({BTC: klines}, _params())
    assert len(result["trades"]) == 1
    assert result["trades"][0].reason == "stop"
    assert result["trades"][0].net < 0


def test_max_positions_caps_entries():
    klines = _series(JUMP + CLIMB)
    result = run_backtest(
        {"AAA/USDT:USDT": klines, "BBB/USDT:USDT": klines},
        _params(max_positions=1),
    )
    assert {t.symbol for t in result["trades"]} == {"AAA/USDT:USDT"}
    assert result["skipped"]["cap"] >= 1


def test_short_data_trades_nothing():
    result = run_backtest({BTC: _series([100.0] * 5)}, _params())
    assert result["trades"] == []
    assert len(result["curve"]) == 5
    assert result["max_drawdown"] == 0.0


def test_funding_reduces_net_when_enabled():
    klines = _series(JUMP + CLIMB)
    plain = run_backtest({BTC: klines}, _params())
    funded = run_backtest({BTC: klines}, _params(funding_bps_8h=100.0))
    assert len(funded["trades"]) == len(plain["trades"]) >= 1
    assert sum(t.funding for t in funded["trades"]) > 0
    net_plain = sum(t.net for t in plain["trades"])
    net_funded = sum(t.net for t in funded["trades"])
    assert net_funded < net_plain


def test_stop_tp_mults_change_exits():
    klines = _series(JUMP + CLIMB)
    base = run_backtest({BTC: klines}, _params())
    tight = run_backtest({BTC: klines}, _params(tp_mult=0.5))
    assert tight["trades"] and base["trades"]
    assert tight["trades"][0].reason == "take-profit"
    assert tight["trades"][0].gross < base["trades"][0].gross


def test_adx_filter_blocks_weak_trend_entries():
    klines = _series(JUMP + CLIMB)
    blocked = run_backtest({BTC: klines}, _params(adx_period=3, adx_min=100.0))
    assert blocked["trades"] == []
    assert blocked["skipped"]["adx"] >= 1

    open_ = run_backtest({BTC: klines}, _params(adx_period=3, adx_min=0.0))
    assert len(open_["trades"]) >= 1


def test_pullback_entry_branches(monkeypatch):
    import backtest as bt

    p = _params(entry_mode="pullback")
    monkeypatch.setattr(bt, "ema_series", lambda v, period: [0.0, 101.0 if period == 3 else 99.0])
    monkeypatch.setattr(bt, "rsi_series", lambda v, period=14: [50.0, 40.0])
    monkeypatch.setattr(bt, "atr_series", lambda h, l, c, period=14: [1.0, 2.0])
    out = bt.compute_entry([1.0] * 10, [1.0] * 10, [1.0] * 10, p)
    assert out is not None and out[0] == "long"
    assert out[1] == 2.0 * 1.5 and out[2] == 2.0 * 2.5

    monkeypatch.setattr(bt, "rsi_series", lambda v, period=14: [50.0, 50.0])
    assert bt.compute_entry([1.0] * 10, [1.0] * 10, [1.0] * 10, p) is None

    monkeypatch.setattr(bt, "ema_series", lambda v, period: [0.0, 99.0 if period == 3 else 101.0])
    monkeypatch.setattr(bt, "rsi_series", lambda v, period=14: [50.0, 60.0])
    out = bt.compute_entry([1.0] * 10, [1.0] * 10, [1.0] * 10, p)
    assert out is not None and out[0] == "short"


def test_pullback_ignores_jump_without_dip():
    result = run_backtest({BTC: _series(JUMP + CLIMB)}, _params(entry_mode="pullback"))
    assert result["trades"] == []


def test_pullback_flip_uses_alignment():
    import backtest as bt

    p = _params(entry_mode="pullback")
    falling = [130.0 - i for i in range(10)]
    highs = [c + 0.5 for c in falling]
    lows = [c - 0.5 for c in falling]
    assert bt.is_flip_exit("long", falling, highs, lows, p) is True
    assert bt.is_flip_exit("short", falling, highs, lows, p) is False
    rising = list(reversed(falling))
    highs = [c + 0.5 for c in rising]
    lows = [c - 0.5 for c in rising]
    assert bt.is_flip_exit("long", rising, highs, lows, p) is False
    assert bt.is_flip_exit("short", rising, highs, lows, p) is True


def test_breakout_entry_on_new_high():
    import backtest as bt

    p = _params(entry_mode="breakout", donchian_n=20)
    closes = [100.0] * 25 + [110.0]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    out = bt.compute_entry(closes, highs, lows, p)
    assert out is not None and out[0] == "long"

    flat = [100.0] * 26
    highs = [c + 0.5 for c in flat]
    lows = [c - 0.5 for c in flat]
    assert bt.compute_entry(flat, highs, lows, p) is None

    assert bt.compute_entry([100.0] * 10, [100.5] * 10, [99.5] * 10, p) is None


def test_breakout_flip_on_opposite_break():
    import backtest as bt

    p = _params(entry_mode="breakout", donchian_n=20)
    closes = [100.0] * 25 + [90.0]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    assert bt.is_flip_exit("long", closes, highs, lows, p) is True
    assert bt.is_flip_exit("short", closes, highs, lows, p) is False


def test_breakout_engine_takes_jump():
    result = run_backtest({BTC: _series(JUMP + CLIMB)}, _params(entry_mode="breakout"))
    assert len(result["trades"]) >= 1
    assert result["trades"][0].side == "long"
    assert result["trades"][0].reason == "take-profit"


def test_summarize_math():
    def _t(net):
        return ClosedTrade("S", "long", 1.0, 0, 100.0, 1, 101.0, "take-profit",
                           net, 0.0, 0.0, 0.0, net)

    s = summarize([_t(100.0), _t(-50.0)], 10000.0)
    assert s["trades"] == 2
    assert s["win_rate"] == 50.0
    assert s["profit_factor"] == 2.0
    assert s["net_usdt"] == 50.0
    assert s["expectancy"] == 25.0
    assert s["t_stat"] == 0.33

    empty = summarize([], 10000.0)
    assert empty["trades"] == 0
    assert empty["win_rate"] is None
    assert empty["profit_factor"] == 0.0
