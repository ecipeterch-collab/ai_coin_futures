"""Sizing math and daily halt."""

from risk import daily_halted, position_qty


def test_basic_sizing():
    # 1% of 10000 = 100 USDT over a 500 stop distance -> 0.2
    assert position_qty(equity_usdt=10000, risk_pct=1.0, stop_dist=500, mark_price=50000, leverage=3) == 0.2


def test_leverage_cap():
    # uncapped 10.0, capped by 10000*3/50000 = 0.6
    assert position_qty(equity_usdt=10000, risk_pct=1.0, stop_dist=10, mark_price=50000, leverage=3) == 0.6


def test_invalid_inputs_give_zero():
    assert position_qty(equity_usdt=0, risk_pct=1.0, stop_dist=10, mark_price=50000, leverage=3) == 0.0
    assert position_qty(equity_usdt=10000, risk_pct=1.0, stop_dist=0, mark_price=50000, leverage=3) == 0.0
    assert position_qty(equity_usdt=10000, risk_pct=0, stop_dist=10, mark_price=50000, leverage=3) == 0.0


def test_daily_halt():
    assert daily_halted(realized_today_usdt=-300.0, day_start_equity=10000, stop_pct=3.0) is True
    assert daily_halted(realized_today_usdt=-299.99, day_start_equity=10000, stop_pct=3.0) is False
    assert daily_halted(realized_today_usdt=50.0, day_start_equity=10000, stop_pct=3.0) is False
    assert daily_halted(realized_today_usdt=-300.0, day_start_equity=0, stop_pct=3.0) is False
