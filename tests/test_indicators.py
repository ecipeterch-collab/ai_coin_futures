"""Indicator math: hand-checked values and alignment."""

from indicators import adx_series, atr_series, ema_series, rsi_series


def test_ema_constant_series():
    assert ema_series([5.0] * 6, 3) == [None, None, 5.0, 5.0, 5.0, 5.0]


def test_ema_values():
    # seed SMA(1,2,3)=2.0; k=0.5: 4->3.0, 5->4.0
    assert ema_series([1, 2, 3, 4, 5], 3) == [None, None, 2.0, 3.0, 4.0]


def test_ema_short_input_all_none():
    assert ema_series([1.0, 2.0], 3) == [None, None]


def test_rsi_rising_is_100():
    assert rsi_series([1, 2, 3, 4, 5, 6, 7, 8], 3)[-1] == 100.0


def test_rsi_falling_is_0():
    assert rsi_series([8, 7, 6, 5, 4, 3, 2, 1], 3)[-1] == 0.0


def test_rsi_flat_is_50():
    assert rsi_series([7.0] * 8, 3)[-1] == 50.0


def test_rsi_short_input_all_none():
    assert rsi_series([1.0, 2.0], 3) == [None, None]


def test_atr_flat_is_zero():
    out = atr_series([7.0] * 8, [7.0] * 8, [7.0] * 8, 3)
    assert out[3] == 0.0
    assert out[2] is None
    assert len(out) == 8


def test_atr_single_bar():
    # TR = max(11-10, |11-10|, |10-10|) = 1
    assert atr_series([10, 11], [9, 10], [10, 11], 1) == [None, 1.0]


def test_series_stay_aligned():
    closes = [float(i) for i in range(20)]
    assert len(ema_series(closes, 5)) == 20
    assert len(rsi_series(closes, 5)) == 20
    assert len(atr_series(closes, closes, closes, 5)) == 20
    assert len(adx_series(closes, closes, closes, 5)) == 20


def test_adx_climb_converges_to_100():
    closes = [float(100 + i) for i in range(20)]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    out = adx_series(highs, lows, closes, 3)
    assert out[4] is None and out[5] is not None
    assert out[-1] == 100.0


def test_adx_flat_is_zero():
    out = adx_series([7.0] * 10, [7.0] * 10, [7.0] * 10, 3)
    assert out[4] is None
    assert out[5] == 0.0


def test_adx_short_input_all_none():
    assert adx_series([1.0] * 5, [1.0] * 5, [1.0] * 5, 3) == [None] * 5
