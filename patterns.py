"""Chart-pattern entries: box breakout + S/R bounce (pure functions).

Both directions, one look at the last closed bar:
* box breakout — close beyond the N-bar extreme on a volume multiple;
* S/R bounce — wick touches a pivot level but the body closes back.

Returns strategy.FuturesSignal so the runner treats pattern signals exactly
like cross signals (same sizing, stops, journal, Telegram).
"""

from __future__ import annotations

from indicators import adx_series, atr_series, rsi_series
from strategy import FuturesSignal


def pattern_signal(
    closes: list[float],
    highs: list[float],
    lows: list[float],
    opens: list[float],
    volumes: list[float],
    *,
    box_n: int = 20,
    pivot_n: int = 20,
    rvol_min: float = 2.0,
    bounce_rvol_min: float = 1.5,
    touch_atr: float = 0.15,
    rsi_period: int = 14,
    atr_period: int = 14,
    stop_mult: float,
    tp_mult: float,
    adx_period: int = 14,
    adx_min: float = 0.0,
) -> FuturesSignal | None:
    """Long/short/flat from the last bar. None when data is short.

    adx_min > 0 blocks entries while trend strength is weak (chop filter).
    Missing ADX (short history) fails open so entries are not blocked.
    """
    need = max(box_n, pivot_n, rsi_period, atr_period) + 2
    if len(closes) < need or len(volumes) < 21:
        return None
    atr = atr_series(highs[-need:], lows[-need:], closes[-need:], atr_period)[-1]
    rsi = rsi_series(closes[-need:], rsi_period)[-1]
    if atr is None or atr <= 0 or rsi is None:
        return None
    if adx_min > 0:
        window = max(need, 2 * adx_period)
        adx = None
        if len(closes) >= window:
            adx = adx_series(highs[-window:], lows[-window:], closes[-window:], adx_period)[-1]
        if adx is not None and adx < adx_min:
            price = float(closes[-1])
            return FuturesSignal("flat", price, atr, rsi, atr * stop_mult, atr * tp_mult,
                                 f"chop: ADX {adx:.1f} < {adx_min:g}")
    price = float(closes[-1])
    stop_dist, tp_dist = atr * stop_mult, atr * tp_mult
    base = [float(v) for v in volumes[-21:-1]]
    mean_vol = sum(base) / len(base)
    rvol = float(volumes[-1]) / mean_vol if mean_vol > 0 else 0.0

    box_hi = max(float(h) for h in highs[-box_n - 1 : -1])
    box_lo = min(float(l) for l in lows[-box_n - 1 : -1])
    if price > box_hi and rvol >= rvol_min:
        return FuturesSignal("long", price, atr, rsi, stop_dist, tp_dist,
                             f"box break up, {box_n}bar high + rvol {rvol:.1f}x")
    if price < box_lo and rvol >= rvol_min:
        return FuturesSignal("short", price, atr, rsi, stop_dist, tp_dist,
                             f"box break down, {box_n}bar low + rvol {rvol:.1f}x")

    sup = min(float(x) for x in lows[-pivot_n - 1 : -1])
    res = max(float(x) for x in highs[-pivot_n - 1 : -1])
    o, h, l = float(opens[-1]), float(highs[-1]), float(lows[-1])
    rng = h - l
    if rng > 0 and rvol >= bounce_rvol_min:
        if -0.1 * atr <= (l - sup) <= touch_atr * atr and price > o and price >= l + 0.5 * rng:
            return FuturesSignal("long", price, atr, rsi, stop_dist, tp_dist,
                                 f"support bounce, pivot {sup:.4g} + rvol {rvol:.1f}x")
        if -0.1 * atr <= (res - h) <= touch_atr * atr and price < o and price <= h - 0.5 * rng:
            return FuturesSignal("short", price, atr, rsi, stop_dist, tp_dist,
                                 f"resistance reject, pivot {res:.4g} + rvol {rvol:.1f}x")
    return FuturesSignal("flat", price, atr, rsi, stop_dist, tp_dist,
                         f"no pattern, box {box_n} + pivots {pivot_n}")
