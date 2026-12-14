"""Announcement classify/extract/fresh logic (no network)."""

import json
import time

import pytest

from newsfeed import (
    NewsState,
    classify,
    extract_tickers,
    fetch_latest,
    fresh,
    resolve_symbols,
)


def test_classify_matrix():
    assert classify("Binance Will Delist ALPHA, BETA on 2026-01-01") == ("delisting", "short")
    assert classify("Security Incident: XYZ Bridge Hacked") == ("hack", "short")
    assert classify("Acme Partners with Binance for Payments") == ("partnership", "long")
    assert classify("Ethereum Mainnet Upgrade Completed") == ("upgrade", "long")
    assert classify("SEC Charges Exchange Over Listings") == ("regulatory", "short")
    assert classify("Binance Will List NewCoin (NEW)") == ("listing", None)
    assert classify("Binance Will List NewCoin (NEW)", trade_listing=True) == ("listing", "long")
    assert classify("Binance Futures Trading Competition Round 5") == (None, None)


def test_extract_tickers():
    assert extract_tickers("Binance Will Delist ALPHA, BETA on 2026-01-01") == ["ALPHA", "BETA"]
    assert extract_tickers("Bitcoin (BTC) Network Upgrade") == ["BTC"]
    assert extract_tickers("Binance Adds PEPE/USDT Pair") == ["PEPE"]


def test_fresh_age_and_seen(tmp_path):
    now = int(time.time() * 1000)
    items = [
        {"id": "new", "title": "t", "ts": now - 5 * 60_000},
        {"id": "old", "title": "t", "ts": now - 60 * 60_000},
        {"id": "seen", "title": "t", "ts": now - 60_000},
    ]
    state = NewsState(tmp_path / "n.json")
    state.mark("seen", now - 60_000)
    assert [it["id"] for it in fresh(items, state, 10, now)] == ["new"]
    assert fresh(items, state, 0, now) == []


def test_fetch_latest_parses_articles():
    class _Resp:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return json.dumps(self.payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    payload = {"data": {"articles": [
        {"id": 1, "title": "Hello", "releaseDate": 123},
        {"id": 2, "title": "  ", "releaseDate": 1},
    ]}}
    out = fetch_latest(urlopen=lambda req, timeout: _Resp(payload))
    assert out == [{"id": "1", "title": "Hello", "ts": 123}]

    cataloged = {"data": {"catalogs": [
        {"catalogId": 48, "articles": [
            {"id": 7, "title": "Old", "releaseDate": 100},
            {"id": 8, "title": "New", "releaseDate": 200},
        ]},
    ]}}
    out = fetch_latest(urlopen=lambda req, timeout: _Resp(cataloged))
    assert [(a["id"], a["title"]) for a in out] == [("8", "New"), ("7", "Old")]

    def _boom(req, timeout):
        raise OSError("down")

    with pytest.raises(RuntimeError, match="feed failed"):
        fetch_latest(urlopen=_boom)


def test_news_state_roundtrip(tmp_path):
    state = NewsState(tmp_path / "n.json")
    assert "a" not in state
    state.mark("a")
    assert "a" in state
    assert "a" in NewsState(tmp_path / "n.json")


def test_resolve_symbols():
    uni = ("1000PEPE/USDT:USDT", "BTC/USDT:USDT")
    assert resolve_symbols(["pepe"], uni) == ["1000PEPE/USDT:USDT"]
    assert resolve_symbols(["BTC"], uni) == ["BTC/USDT:USDT"]
    assert resolve_symbols(["ZZZ"], uni) == []
