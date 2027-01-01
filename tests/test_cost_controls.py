"""Flip-off + daily cap + cooldown + chop gate + net costs (no network)."""

from datetime import date, timedelta

from config import Settings
from journal import Journal
from patterns import pattern_signal
from runner import FuturesRunner


class FakeClient:
    def __init__(self):
        self.closes = [100.0] * 10 + [110.0]
        self.price = 110.0
        self.equity = 10000.0
        self.position = None
        self.orders = []

    def klines(self, symbol=None, limit=120):
        return [
            {"ts": i, "open": c, "high": c + 1.0, "low": c - 1.0, "close": c, "volume": 1.0}
            for i, c in enumerate(self.closes[-limit:])
        ]

    def mark_price(self, symbol=None):
        return self.price

    def equity_usdt(self):
        return self.equity

    def get_position(self, symbol=None):
        return self.position

    def round_qty(self, symbol, qty):
        return round(qty, 6)

    def market_entry(self, symbol, side, qty):
        self.orders.append(("entry", side, qty))
        self.position = {"side": side, "contracts": qty, "entry_price": self.price}
        return {"id": "1"}

    def market_close(self, symbol, side, qty):
        self.orders.append(("close", side, qty))
        self.position = None
        return {"id": "2"}

    def place_disaster_stop(self, symbol, side, qty, stop_price):
        return {"id": "3"}

    def cancel_orders(self, symbol=None):
        return []


BTC = "BTC/USDT:USDT"


def _settings(**over):
    kw = dict(
        ema_fast=3, ema_slow=5, rsi_period=3, atr_period=3, dry_run=False,
        symbols=(BTC,),
    )
    kw.update(over)
    return Settings(**kw)


def _runner(tmp_path, client, **over):
    return FuturesRunner(_settings(**over), client=client, journal=Journal(tmp_path / "j.jsonl"))


def _closes(runner):
    return [e for e in runner.journal.read_all() if e["event"] == "close"]


def test_flip_off_closes_and_cools_down(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    client.closes = [100.0] * 10 + [90.0]  # opposite cross
    client.price = 110.0  # between stop and tp so only the flip fires
    msg = runner.step()
    assert runner.trades == {}
    assert _closes(runner)[-1]["reason"] == "flip"
    assert "no auto re-entry" in msg
    # next cycle must not chase the opposite signal
    msg = runner.step()
    assert BTC not in runner.trades
    assert "cooling down" in msg
    assert sum(1 for o in client.orders if o[0] == "entry") == 1


def test_flip_enabled_keeps_legacy_reentry(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client, flip_enabled=True, exit_cooldown_min=0.0)
    runner.step()
    client.closes = [100.0] * 10 + [90.0]
    client.price = 110.0
    msg = runner.step()
    assert _closes(runner)[-1]["reason"] == "flip"
    assert "next cycle" in msg
    msg = runner.step()
    assert runner.trades[BTC].side == "short"


def test_stop_arms_cooldown_and_expiry_releases(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    client.price = 90.0
    runner.step()
    assert _closes(runner)[-1]["reason"] == "stop"
    assert "cooling down" in runner.step()
    assert BTC not in runner.trades
    runner._cooldown_until[BTC] = 0.0  # expired
    client.closes = [100.0] * 10 + [110.0]
    client.price = 110.0
    runner.step()
    assert BTC in runner.trades


def test_daily_cap_blocks_fourth_entry(tmp_path):
    client = FakeClient()
    journal = Journal(tmp_path / "j.jsonl")
    for _ in range(3):
        journal.log("open", symbol=BTC, side="long", qty=0.01, entry=100.0)
    runner = FuturesRunner(_settings(), client=client, journal=journal)
    msg = runner.step()
    assert BTC not in runner.trades
    assert "daily cap (3/3)" in msg


def test_daily_cap_ignores_other_mode_and_old_days(tmp_path):
    client = FakeClient()
    journal = Journal(tmp_path / "j.jsonl")
    for _ in range(5):
        journal.log("open", dry_run=True, symbol=BTC, side="long", qty=0.01, entry=100.0)
    runner = FuturesRunner(_settings(), client=client, journal=journal)
    runner.step()  # dry-run opens do not count against the live cap
    assert BTC in runner.trades


def test_daily_cap_resets_next_day(tmp_path):
    client = FakeClient()
    journal = Journal(tmp_path / "j.jsonl")
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    with open(journal.path, "a", encoding="utf-8") as f:
        for i in range(3):
            f.write(
                '{"ts": "%sT10:0%d:00", "event": "open", "symbol": "%s", '
                '"side": "long", "qty": 0.01, "entry": 100.0}\n' % (yesterday, i, BTC)
            )
    runner = FuturesRunner(_settings(), client=client, journal=journal)
    runner.step()
    assert BTC in runner.trades


def _bars(n, close_fn, last_volume=1.0):
    out = []
    for i in range(n):
        c = close_fn(i)
        out.append({"ts": i, "open": c, "high": c + 0.3, "low": c - 0.3,
                    "close": c, "volume": 1.0})
    out[-1] = dict(out[-1], volume=last_volume)
    return out


def _series_args(bars):
    return (
        [b["close"] for b in bars], [b["high"] for b in bars],
        [b["low"] for b in bars], [b["open"] for b in bars],
        [b["volume"] for b in bars],
    )


def test_chop_gate_blocks_breakout_in_flat_market():
    bars = _bars(45, lambda i: 100.0)
    bars[-1] = {"ts": 44, "open": 100.0, "high": 101.5, "low": 100.5,
                "close": 101.0, "volume": 3.0}
    sig = pattern_signal(*_series_args(bars), stop_mult=3.0, tp_mult=2.5, adx_min=20.0)
    assert sig is not None and sig.side == "flat"
    assert "chop" in sig.reason


def test_chop_gate_passes_breakout_in_trend():
    bars = _bars(45, lambda i: 100.0 + i * 0.5, last_volume=3.0)
    sig = pattern_signal(*_series_args(bars), stop_mult=3.0, tp_mult=2.5, adx_min=20.0)
    assert sig is not None and sig.side == "long"
    assert "box break" in sig.reason


def test_chop_gate_fails_open_on_short_history():
    bars = _bars(25, lambda i: 100.0)
    bars[-1] = {"ts": 24, "open": 100.0, "high": 101.5, "low": 100.5,
                "close": 101.0, "volume": 3.0}
    sig = pattern_signal(*_series_args(bars), stop_mult=3.0, tp_mult=2.5, adx_min=20.0)
    assert sig is not None and sig.side == "long"


def test_live_close_logs_fee_and_net(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client)
    runner.step()
    client.price = 90.0
    runner.step()
    close = _closes(runner)[-1]
    qty = close["qty"]
    expected_fee = round((close["entry"] + close["exit"]) * qty * 5.0 / 10000.0, 4)
    assert close["fee_usdt"] == expected_fee
    assert "slip_usdt" not in close
    assert close["net_pnl_usdt"] == round(close["pnl_usdt"] - expected_fee, 4)


def test_dry_close_logs_fee_slip_and_net(tmp_path):
    client = FakeClient()
    runner = _runner(tmp_path, client, dry_run=True)
    runner.step()
    client.price = 90.0
    runner.step()
    close = _closes(runner)[-1]
    qty = close["qty"]
    notional = (close["entry"] + close["exit"]) * qty
    assert close["fee_usdt"] == round(notional * 5.0 / 10000.0, 4)
    assert close["slip_usdt"] == round(notional * 2.0 / 10000.0, 4)
    assert close["net_pnl_usdt"] == round(close["pnl_usdt"] - close["fee_usdt"] - close["slip_usdt"], 4)


def test_realized_today_net_falls_back_to_gross(tmp_path):
    journal = Journal(tmp_path / "j.jsonl")
    journal.log("close", symbol=BTC, side="long", qty=0.1,
                entry=100.0, exit=110.0, pnl_usdt=10.0, reason="tp")  # legacy line
    journal.log("close", symbol=BTC, side="long", qty=0.1,
                entry=100.0, exit=110.0, pnl_usdt=10.0,
                fee_usdt=1.0, net_pnl_usdt=9.0, reason="tp")
    assert journal.realized_today(date.today()) == 20.0
    assert journal.realized_today_net(date.today()) == 19.0


def test_funding_command_sums_by_type(tmp_path, capsys):
    from main import cmd_funding

    class FakeIncomeClient:
        def income_history(self, income_type=None, days=30):
            assert days == 7
            return [
                {"incomeType": "REALIZED_PNL", "income": "5.0"},
                {"incomeType": "COMMISSION", "income": "-1.5"},
                {"incomeType": "FUNDING_FEE", "income": "0.25"},
                {"incomeType": "FUNDING_FEE", "income": "bad"},
            ]

    cmd_funding(FakeIncomeClient(), Settings(), 7)
    out = capsys.readouterr().out
    assert "REALIZED_PNL" in out and "+5.0000" in out
    assert "COMMISSION" in out and "-1.5000" in out
    assert "FUNDING_FEE" in out and "+0.2500" in out


def test_new_settings_from_env(tmp_path, monkeypatch):
    for key in ("FLIP_ENABLED", "MAX_TRADES_PER_DAY", "EXIT_COOLDOWN_MIN",
                "CHOP_ADX_MIN", "TAKER_FEE_BPS", "SLIPPAGE_BPS"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        "FLIP_ENABLED=true\nMAX_TRADES_PER_DAY=2\nEXIT_COOLDOWN_MIN=30\n"
        "CHOP_ADX_MIN=25\nTAKER_FEE_BPS=4\nSLIPPAGE_BPS=1\n",
        encoding="utf-8",
    )
    s = Settings.from_env(tmp_path)
    assert (s.flip_enabled, s.max_trades_per_day, s.exit_cooldown_min,
            s.chop_adx_min, s.taker_fee_bps, s.slippage_bps) == (True, 2, 30.0, 25.0, 4.0, 1.0)
    defaults = Settings()
    assert (defaults.flip_enabled, defaults.max_trades_per_day, defaults.exit_cooldown_min,
            defaults.chop_adx_min, defaults.taker_fee_bps, defaults.slippage_bps) == (False, 3, 60.0, 20.0, 5.0, 2.0)
