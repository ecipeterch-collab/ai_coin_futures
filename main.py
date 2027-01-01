"""Binance USDT-M futures bot CLI.

    python main.py price [--symbol X]    # no keys needed
    python main.py klines --limit 5      # no keys needed
    python main.py signal [--symbol X]   # no keys needed
    python main.py news                  # announcements + classification (no keys)
    python main.py balance               # keys needed, all symbols
    python main.py funding [--days N]    # keys needed, income by type
    python main.py run                   # no keys in DRY_RUN=true (live public data)
    python main.py close                 # keys needed: cancel all + flatten all
    python main.py status                # runner status file (no keys, no ccxt)
    python main.py pause|resume          # pause new entries (no keys, no ccxt)
    python main.py flatten               # ask runner to close positions (no keys, no ccxt)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Settings, keys_required  # noqa: E402
from exchange import FuturesClient  # noqa: E402
from newsfeed import NewsState, classify, extract_tickers, fetch_latest  # noqa: E402
from newsfeed import fresh as fresh_news  # noqa: E402
from newsfeed import resolve_symbols  # noqa: E402
from patterns import pattern_signal  # noqa: E402
from runner import FuturesRunner  # noqa: E402
from strategy import generate_signal  # noqa: E402
from weblink import read_pause, read_status, write_command, write_pause  # noqa: E402


def cmd_price(client: FuturesClient, settings: Settings, symbol: str) -> None:
    print(f"\n[{symbol}] mark: {client.mark_price(symbol):,.1f} USDT\n")


def cmd_klines(client: FuturesClient, settings: Settings, limit: int, symbol: str) -> None:
    klines = client.klines(symbol, limit=limit)
    print(f"\n=== {symbol} {settings.timeframe} x{len(klines)} ===")
    for k in klines[-5:]:
        print(f"{k['close']:>12,.1f}  H {k['high']:>12,.1f}  L {k['low']:>12,.1f}")
    print()


def cmd_news(settings: Settings, debug: bool = False) -> None:
    if debug:
        import urllib.request as _u

        from newsfeed import FEED_URL, USER_AGENT

        req = _u.Request(FEED_URL, headers={"User-Agent": USER_AGENT, "clienttype": "web"})
        with _u.urlopen(req, timeout=10) as res:
            raw = res.read().decode("utf-8", errors="replace")
        print(f"raw bytes: {len(raw)}")
        print(raw[:2000])
        print()
    try:
        items = fetch_latest()
    except Exception as exc:
        print(f"news feed error: {exc}")
        return
    state = NewsState(settings.data_dir / "news_seen.json")
    now = int(time.time() * 1000)
    print(f"\n=== binance announcements ({len(items)}) ===")
    for it in items[:10]:
        cat, side = classify(it["title"], trade_listing=settings.news_trade_listing)
        tickers = extract_tickers(it["title"])
        matched = resolve_symbols(tickers, settings.symbols) if side else []
        age_min = (now - it["ts"]) / 60000 if it["ts"] else -1
        tag = "MATCH" if matched else ("old" if age_min > settings.news_max_age_min else "-")
        print(f"[{tag}] {side or 'ignore':>6} [{cat or '-':>11}] {','.join(tickers) or '?':<12} {it['title'][:80]}")
    print()


def cmd_signal_chartnews(client: FuturesClient, settings: Settings, symbol: str) -> None:
    limit = max(settings.pattern_box_n, settings.pattern_pivot_n,
                settings.rsi_period, settings.atr_period) + 25
    klines = client.klines(symbol, limit=limit)
    sig = pattern_signal(
        [k["close"] for k in klines], [k["high"] for k in klines],
        [k["low"] for k in klines], [k["open"] for k in klines],
        [k["volume"] for k in klines],
        box_n=settings.pattern_box_n, pivot_n=settings.pattern_pivot_n,
        rvol_min=settings.pattern_rvol_min,
        bounce_rvol_min=settings.pattern_bounce_rvol_min,
        rsi_period=settings.rsi_period, atr_period=settings.atr_period,
        stop_mult=settings.stop_atr_mult, tp_mult=settings.tp_atr_mult,
    )
    if sig is None:
        print("데이터 부족")
        return
    print(f"\n=== pattern signal [{symbol}]: {sig.side.upper()} ===")
    print(f"price {sig.price:,.1f}  ATR {sig.atr:,.1f}  RSI {sig.rsi:.1f}")
    print(f"stop {sig.stop_dist:,.1f}  tp {sig.tp_dist:,.1f}")
    print(f"reason: {sig.reason}\n")


def cmd_signal(client: FuturesClient, settings: Settings, symbol: str) -> None:
    if settings.signal_mode == "chartnews":
        cmd_signal_chartnews(client, settings, symbol)
        return
    klines = client.klines(symbol, limit=settings.ema_slow + 10)
    sig = generate_signal(
        [k["close"] for k in klines],
        [k["high"] for k in klines],
        [k["low"] for k in klines],
        ema_fast=settings.ema_fast,
        ema_slow=settings.ema_slow,
        rsi_period=settings.rsi_period,
        atr_period=settings.atr_period,
        stop_mult=settings.stop_atr_mult,
        tp_mult=settings.tp_atr_mult,
    )
    if sig is None:
        print("데이터 부족")
        return
    print(f"\n=== signal [{symbol}]: {sig.side.upper()} ===")
    print(f"price {sig.price:,.1f}  ATR {sig.atr:,.1f}  RSI {sig.rsi:.1f}")
    print(f"stop {sig.stop_dist:,.1f}  tp {sig.tp_dist:,.1f}")
    print(f"reason: {sig.reason}\n")


def cmd_balance(client: FuturesClient, settings: Settings) -> None:
    print(f"\nequity: {client.equity_usdt():,.2f} USDT")
    found = False
    for symbol in settings.symbols:
        pos = client.get_position(symbol)
        if pos is None:
            continue
        found = True
        print(
            f"position [{symbol}]: {pos['side']} {pos['contracts']} "
            f"@ {pos['entry_price']:,.1f} uPnL {pos['unrealized_pnl']:+.2f}"
        )
    if not found:
        print("position: none")
    print()


def cmd_funding(client: FuturesClient, settings: Settings, days: int) -> None:
    try:
        rows = client.income_history(days=days)
    except Exception as exc:
        print(f"income history error: {exc}")
        return
    totals: dict[str, float] = {}
    for row in rows:
        try:
            amount = float(row.get("income") or 0.0)
        except (TypeError, ValueError):
            continue
        key = str(row.get("incomeType", "?"))
        totals[key] = totals.get(key, 0.0) + amount
    print(f"\n=== futures income ({days}d, {len(rows)} records) ===")
    if not totals:
        print("no records")
    for kind in sorted(totals):
        print(f"{kind:>15}: {totals[kind]:+.4f} USDT")
    print()


def cmd_close(client: FuturesClient, settings: Settings) -> None:
    for symbol in settings.symbols:
        try:
            client.cancel_orders(symbol)
        except Exception as exc:
            print(f"cancel failed [{symbol}]: {exc}")
    print("open orders cancelled")
    found = False
    for symbol in settings.symbols:
        pos = client.get_position(symbol)
        if pos is None:
            continue
        found = True
        client.market_close(symbol, pos["side"], pos["contracts"])
        print(f"closed [{symbol}] {pos['side']} {pos['contracts']}")
    if not found:
        print("no position")


def cmd_status(settings: Settings) -> None:
    data = read_status(settings.data_dir)
    if data is None:
        print("runner not running (no status file)")
        return
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_pause(settings: Settings) -> None:
    write_pause(settings.data_dir, True)
    print("paused: runner takes no new entries (open position still managed)")


def cmd_resume(settings: Settings) -> None:
    write_pause(settings.data_dir, False)
    print("resumed")


def cmd_flatten(settings: Settings) -> None:
    if read_pause(settings.data_dir):
        print("note: runner is paused, flatten still executes")
    write_command(settings.data_dir, "flatten")
    print("flatten requested: runner closes the position next cycle")


def main() -> None:
    parser = argparse.ArgumentParser(description="Binance futures bot (testnet-first)")
    sub = parser.add_subparsers(dest="command", required=True)
    price_parser = sub.add_parser("price", help="mark price (no keys)")
    price_parser.add_argument("--symbol", default=None)
    sub.add_parser("balance", help="equity + positions (keys)")
    funding_parser = sub.add_parser("funding", help="income by type (keys)")
    funding_parser.add_argument("--days", type=int, default=30)
    signal_parser = sub.add_parser("signal", help="current strategy signal (no keys)")
    signal_parser.add_argument("--symbol", default=None)
    news_parser = sub.add_parser("news", help="announcements + classification (no keys)")
    news_parser.add_argument("--debug", action="store_true", help="print raw feed response")
    sub.add_parser("run", help="start the trade loop (no keys in dry-run)")
    sub.add_parser("close", help="cancel all + flatten all positions (keys)")
    sub.add_parser("status", help="runner status file (no keys, no ccxt)")
    sub.add_parser("pause", help="pause new entries (no keys, no ccxt)")
    sub.add_parser("resume", help="resume entries (no keys, no ccxt)")
    sub.add_parser("flatten", help="ask runner to flatten (no keys, no ccxt)")
    klines_parser = sub.add_parser("klines", help="recent candles (no keys)")
    klines_parser.add_argument("--limit", type=int, default=30)
    klines_parser.add_argument("--symbol", default=None)
    args = parser.parse_args()

    settings = Settings.from_env(ROOT)
    if keys_required(args.command, settings) and (
        not settings.api_key or not settings.api_secret
    ):
        print("오류: BINANCE_API_KEY / BINANCE_API_SECRET이 .env에 필요합니다.")
        sys.exit(1)

    if args.command == "run":
        FuturesRunner(settings).run_forever()
        return
    if args.command == "news":
        cmd_news(settings, debug=args.debug)
        return
    if args.command == "status":
        cmd_status(settings)
        return
    if args.command == "pause":
        cmd_pause(settings)
        return
    if args.command == "resume":
        cmd_resume(settings)
        return
    if args.command == "flatten":
        cmd_flatten(settings)
        return

    client = FuturesClient(settings)
    one_symbol = getattr(args, "symbol", None) or settings.primary_symbol
    if args.command == "price":
        cmd_price(client, settings, one_symbol)
    elif args.command == "balance":
        cmd_balance(client, settings)
    elif args.command == "funding":
        cmd_funding(client, settings, args.days)
    elif args.command == "signal":
        cmd_signal(client, settings, one_symbol)
    elif args.command == "klines":
        cmd_klines(client, settings, args.limit, one_symbol)
    elif args.command == "close":
        cmd_close(client, settings)


if __name__ == "__main__":
    main()
