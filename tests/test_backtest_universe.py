"""Universe selection + scan aggregation (no network, no API keys)."""

from backtest import (
    BacktestParams,
    scan_universe,
    select_universe,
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


def _meta(symbol, base, quote="USDT", kind="PERPETUAL", status="TRADING"):
    return {
        "symbol": symbol, "baseAsset": base, "quoteAsset": quote,
        "contractType": kind, "status": status,
    }


def test_select_universe_filters_and_ranks(monkeypatch):
    import backtest as bt

    info = {"symbols": [
        _meta("BTCUSDT", "BTC"),
        _meta("ETHUSDT", "ETH"),
        _meta("XRPUSDT", "XRP", status="BREAK"),
        _meta("DOGEUSDT", "DOGE", kind="CURRENT_QUARTER"),
        _meta("BTCUSD_PERP", "BTC", quote="USD"),
    ]}
    tickers = [
        {"symbol": "DOGEUSDT", "quoteVolume": "999999"},
        {"symbol": "ETHUSDT", "quoteVolume": "200"},
        {"symbol": "BTCUSDT", "quoteVolume": "100"},
        {"symbol": "XRPUSDT", "quoteVolume": "500"},
        {"symbol": "UNKNOWN", "quoteVolume": "1000"},
        {"symbol": "BTCUSD_PERP", "quoteVolume": "1000"},
    ]

    def _fake(url):
        if "exchangeInfo" in url:
            return info
        if "ticker/24hr" in url:
            return tickers
        raise AssertionError(url)

    monkeypatch.setattr(bt, "_request_json", _fake)
    assert select_universe(10) == ["ETH/USDT:USDT", "BTC/USDT:USDT"]
    assert select_universe(1) == ["ETH/USDT:USDT"]
    assert select_universe(0) == []


def test_scan_aggregates_per_symbol_runs(monkeypatch):
    import backtest as bt

    klines = _series(JUMP + CLIMB)
    monkeypatch.setattr(bt, "fetch_klines", lambda *a, **k: klines)
    scan = scan_universe(
        ["AAA/USDT:USDT", "BBB/USDT:USDT"], _params(), "1h", 3000, False, 10000.0
    )
    assert scan["errors"] == []
    assert set(scan["per_symbol"]) == {"AAA/USDT:USDT", "BBB/USDT:USDT"}
    assert {t.symbol for t in scan["trades"]} == {"AAA/USDT:USDT", "BBB/USDT:USDT"}
    entry_ts = [t.entry_ts for t in scan["trades"]]
    assert entry_ts == sorted(entry_ts)
    assert all(v["trades"] >= 1 for v in scan["per_symbol"].values())


def test_scan_survives_single_symbol_failure(monkeypatch):
    import backtest as bt

    klines = _series(JUMP + CLIMB)

    def _boom(symbol, *a, **k):
        if symbol.startswith("BAD"):
            raise RuntimeError("gone")
        return klines

    monkeypatch.setattr(bt, "fetch_klines", _boom)
    scan = scan_universe(["BAD/USDT:USDT", BTC], _params(), "1h", 3000, False, 10000.0)
    assert len(scan["errors"]) == 1 and "BAD" in scan["errors"][0]
    assert {t.symbol for t in scan["trades"]} == {BTC}


def test_scan_report_smoke(monkeypatch, capsys):
    import backtest as bt

    klines = _series(JUMP + CLIMB)
    monkeypatch.setattr(bt, "fetch_klines", lambda *a, **k: klines)
    scan = scan_universe([BTC], _params(), "1h", 3000, False, 10000.0)
    bt.print_scan_report(scan, _params(), 10000.0)
    out = capsys.readouterr().out
    assert "universe scan" in out and "PF" in out
