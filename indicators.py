"""EMA / RSI / ATR on plain Python lists.

Every series is aligned with the input (same length, None until enough data).
No third-party dependencies.
"""

from __future__ import annotations


def ema_series(values: list[float], period: int) -> list[float | None]:
    """Exponential moving average, seeded with the first SMA value."""
    n = len(values)
    out: list[float | None] = [None] * n
    if period <= 0 or n < period:
        return out
    k = 2.0 / (period + 1.0)
    out[period - 1] = float(sum(values[:period])) / period
    for i in range(period, n):
        prev = out[i - 1]
        assert prev is not None
        out[i] = float(values[i]) * k + prev * (1.0 - k)
    return out


def _rsi_from_avgs(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def rsi_series(closes: list[float], period: int = 14) -> list[float | None]:
    """Wilder RSI. First value sits at index `period`."""
    n = len(closes)
    out: list[float | None] = [None] * n
    if period <= 0 or n <= period:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        change = float(closes[i]) - float(closes[i - 1])
        gains += max(change, 0.0)
        losses += max(-change, 0.0)
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = _rsi_from_avgs(avg_gain, avg_loss)
    for i in range(period + 1, n):
        change = float(closes[i]) - float(closes[i - 1])
        avg_gain = (avg_gain * (period - 1) + max(change, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0.0)) / period
        out[i] = _rsi_from_avgs(avg_gain, avg_loss)
    return out


def adx_series(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 14,
) -> list[float | None]:
    """Wilder ADX (trend strength 0-100). First value at index `2 * period - 1`.

    Flat markets decay to 0.0; a steady one-way climb converges to 100.0.
    """
    n = len(closes)
    out: list[float | None] = [None] * n
    if period <= 0 or n < 2 * period:
        return out
    if len(highs) < n or len(lows) < n:
        return out
    tr = [0.0] * n
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        high = float(highs[i])
        low = float(lows[i])
        prev_close = float(closes[i - 1])
        tr[i] = max(high - low, abs(high - prev_close), abs(low - prev_close))
        up_move = high - float(highs[i - 1])
        down_move = float(lows[i - 1]) - low
        plus_dm[i] = up_move if up_move > down_move and up_move > 0 else 0.0
        minus_dm[i] = down_move if down_move > up_move and down_move > 0 else 0.0
    dx: list[float] = [0.0] * n
    s_tr = sum(tr[1 : period + 1])
    s_plus = sum(plus_dm[1 : period + 1])
    s_minus = sum(minus_dm[1 : period + 1])
    for i in range(period, n):
        if i > period:
            s_tr = s_tr - s_tr / period + tr[i]
            s_plus = s_plus - s_plus / period + plus_dm[i]
            s_minus = s_minus - s_minus / period + minus_dm[i]
        if s_tr > 0:
            p_di = 100.0 * s_plus / s_tr
            m_di = 100.0 * s_minus / s_tr
            dx[i] = 100.0 * abs(p_di - m_di) / (p_di + m_di) if (p_di + m_di) > 0 else 0.0
    first = 2 * period - 1
    adx = sum(dx[period : first + 1]) / period
    out[first] = adx
    for i in range(first + 1, n):
        adx = (adx * (period - 1) + dx[i]) / period
        out[i] = adx
    return out


def atr_series(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 14,
) -> list[float | None]:
    """Wilder ATR. First value sits at index `period`."""
    n = len(closes)
    out: list[float | None] = [None] * n
    if period <= 0 or n <= period:
        return out
    if len(highs) < n or len(lows) < n:
        return out
    trs = [0.0] * n
    for i in range(1, n):
        high = float(highs[i])
        low = float(lows[i])
        prev = float(closes[i - 1])
        trs[i] = max(high - low, abs(high - prev), abs(low - prev))
    atr = sum(trs[1 : period + 1]) / period
    out[period] = atr
    for i in range(period + 1, n):
        atr = (atr * (period - 1) + trs[i]) / period
        out[i] = atr
    return out
