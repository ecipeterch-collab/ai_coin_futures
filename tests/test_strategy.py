"""Signal logic on synthetic candles (cross + RSI gate)."""

from strategy import generate_signal

KW = dict(ema_fast=3, ema_slow=5, rsi_period=3, atr_period=3, stop_mult=1.5, tp_mult=2.5)


def _candles(closes):
    highs = [c + 1.0 for c in closes]
    lows = [c - 1.0 for c in closes]
    return closes, highs, lows


def test_jump_up_gives_long():
    closes, highs, lows = _candles([100.0] * 10 + [110.0])
    sig = generate_signal(closes, highs, lows, **KW)
    assert sig is not None
    assert sig.side == "long"
    assert sig.price == 110.0
    assert sig.rsi > 50
    assert sig.stop_dist == sig.atr * 1.5
    assert sig.tp_dist == sig.atr * 2.5


def test_jump_down_gives_short():
    closes, highs, lows = _candles([100.0] * 10 + [90.0])
    sig = generate_signal(closes, highs, lows, **KW)
    assert sig is not None
    assert sig.side == "short"
    assert sig.price == 90.0
    assert sig.rsi < 50


def test_flat_market_gives_flat():
    closes, highs, lows = _candles([100.0] * 20)
    sig = generate_signal(closes, highs, lows, **KW)
    assert sig is not None
    assert sig.side == "flat"


def test_short_data_gives_none():
    closes, highs, lows = _candles([100.0] * 5)
    assert generate_signal(closes, highs, lows, **KW) is None
