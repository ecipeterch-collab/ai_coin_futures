"""Box breakout + S/R bounce signals on synthetic bars (no network)."""

from patterns import pattern_signal


def _bars(n, close=100.0, volume=1.0):
    return (
        [close] * n,
        [close + 0.5] * n,
        [close - 0.5] * n,
        [close] * n,
        [volume] * n,
    )


def _sig(closes, highs, lows, opens, volumes):
    return pattern_signal(
        closes, highs, lows, opens, volumes,
        box_n=5, pivot_n=5, rsi_period=3, atr_period=3,
        stop_mult=1.5, tp_mult=2.5,
    )


def test_box_breakout_long_and_short():
    closes, highs, lows, opens, volumes = _bars(25)
    closes[-1], highs[-1], lows[-1], opens[-1], volumes[-1] = 103.0, 103.5, 102.5, 100.0, 3.0
    sig = _sig(closes, highs, lows, opens, volumes)
    assert sig is not None and sig.side == "long" and "box break" in sig.reason

    closes, highs, lows, opens, volumes = _bars(25)
    closes[-1], highs[-1], lows[-1], opens[-1], volumes[-1] = 97.0, 97.5, 96.5, 100.0, 3.0
    sig = _sig(closes, highs, lows, opens, volumes)
    assert sig is not None and sig.side == "short" and "box break" in sig.reason


def test_box_breakout_needs_volume():
    closes, highs, lows, opens, volumes = _bars(25)
    closes[-1], highs[-1], lows[-1], opens[-1] = 103.0, 103.5, 102.5, 100.0
    sig = _sig(closes, highs, lows, opens, volumes)
    assert sig is not None and sig.side == "flat"


def test_support_bounce_long():
    closes, highs, lows, opens, volumes = _bars(25)
    closes[-1], highs[-1], lows[-1], opens[-1], volumes[-1] = 100.0, 100.2, 99.5, 99.8, 2.0
    sig = _sig(closes, highs, lows, opens, volumes)
    assert sig is not None and sig.side == "long" and "bounce" in sig.reason


def test_resistance_reject_short():
    closes, highs, lows, opens, volumes = _bars(25)
    closes[-1], highs[-1], lows[-1], opens[-1], volumes[-1] = 100.0, 100.5, 99.8, 100.2, 2.0
    sig = _sig(closes, highs, lows, opens, volumes)
    assert sig is not None and sig.side == "short" and "reject" in sig.reason


def test_flat_and_short_data():
    closes, highs, lows, opens, volumes = _bars(25)
    sig = _sig(closes, highs, lows, opens, volumes)
    assert sig is not None and sig.side == "flat"
    closes, highs, lows, opens, volumes = _bars(5)
    assert _sig(closes, highs, lows, opens, volumes) is None
