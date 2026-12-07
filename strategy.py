"""Trend-following entries: EMA cross gated by RSI zone, ATR-based exits.

Long when fast EMA crosses above slow EMA with RSI > 50.
Short when fast EMA crosses below slow EMA with RSI < 50.
Otherwise flat (no chasing, no always-in-market).
"""

from __future__ import annotations

from dataclasses import dataclass

from indicators import atr_series, ema_series, rsi_series


@dataclass(frozen=True)
class FuturesSignal:
    side: str  # "long" | "short" | "flat"
    price: float
    atr: float
    rsi: float
    stop_dist: float
    tp_dist: float
    reason: str


def generate_signal(
    closes: list[float],
    highs: list[float],
    lows: list[float],
    *,
    ema_fast: int,
    ema_slow: int,
    rsi_period: int,
    atr_period: int,
    stop_mult: float,
    tp_mult: float,
) -> FuturesSignal | None:
    """Signal from the last two closed candles. None when data is short."""
    need = max(ema_slow, rsi_period, atr_period) + 2
    if len(closes) < need:
        return None
    fast = ema_series(closes, ema_fast)
    slow = ema_series(closes, ema_slow)
    rsi = rsi_series(closes, rsi_period)
    atr = atr_series(highs, lows, closes, atr_period)
    f1, f0 = fast[-2], fast[-1]
    s1, s0 = slow[-2], slow[-1]
    rsi_now = rsi[-1]
    atr_now = atr[-1]
    if (
        f1 is None
        or f0 is None
        or s1 is None
        or s0 is None
        or rsi_now is None
        or atr_now is None
        or atr_now <= 0
    ):
        return None
    price = float(closes[-1])
    stop_dist = atr_now * stop_mult
    tp_dist = atr_now * tp_mult
    tag = f"EMA{ema_fast}/{ema_slow} + RSI {rsi_now:.1f}"
    if f1 <= s1 and f0 > s0 and rsi_now > 50:
        return FuturesSignal("long", price, atr_now, rsi_now, stop_dist, tp_dist, f"cross up, {tag}")
    if f1 >= s1 and f0 < s0 and rsi_now < 50:
        return FuturesSignal("short", price, atr_now, rsi_now, stop_dist, tp_dist, f"cross down, {tag}")
    return FuturesSignal("flat", price, atr_now, rsi_now, stop_dist, tp_dist, f"no cross, {tag}")
