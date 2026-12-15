"""Position sizing and daily-loss halt (pure math, no I/O)."""

from __future__ import annotations


def position_qty(
    *,
    equity_usdt: float,
    risk_pct: float,
    stop_dist: float,
    mark_price: float,
    leverage: float,
) -> float:
    """Contracts so a stopped-out trade loses ~risk_pct of equity.

    Capped so notional never exceeds equity * leverage.
    """
    if equity_usdt <= 0 or stop_dist <= 0 or mark_price <= 0 or leverage <= 0:
        return 0.0
    if risk_pct <= 0:
        return 0.0
    risk_usdt = equity_usdt * (risk_pct / 100.0)
    qty = risk_usdt / stop_dist
    qty = min(qty, (equity_usdt * leverage) / mark_price)
    return max(qty, 0.0)


def daily_halted(
    *,
    realized_today_usdt: float,
    unrealized_usdt: float = 0.0,
    day_start_equity: float,
    stop_pct: float,
) -> bool:
    """True when today's equity loss (realized + open floating) hit the daily stop.

    Realized-only callers (e.g. backtests without intraday marks) omit
    `unrealized_usdt` and keep the old trigger.
    """
    if day_start_equity <= 0 or stop_pct <= 0:
        return False
    return (realized_today_usdt + unrealized_usdt) <= -(stop_pct / 100.0) * day_start_equity
