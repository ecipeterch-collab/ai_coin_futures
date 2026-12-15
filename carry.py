"""Delta-neutral funding carry backtest (standard library only).

Long spot + short perp in equal USD size, collecting funding while hedged.
Enter when the latest 8h funding rate >= --entry-bps, exit when it drops
below --exit-bps. No stops, no leverage, no rebalancing (v1).

Costs: spot taker fee + slippage on both sides, perp taker fee + slippage
on both sides, real 8h funding settlement on the short leg.

Assumptions (read before trusting the numbers):
* Each symbol runs standalone with fixed --notional legs; max concurrent
  pairs is REPORTED, not enforced. If it runs hot, effective leverage
  exceeds 1x and sizing must be revisited.
* Legs are equal USD at entry and never rebalanced; long holds drift.
* The short never liquidates (no leverage, full collateral assumed).
* Survivors-only: delisted coins are absent from --universe.
* Spot and perp klines are inner-joined on candle ts.

Usage (PC PowerShell, no API keys needed — public market data only):

    cd C:\\Muse\\ai_coin_futures
    python carry.py --candles 8000 --universe 50
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest import (  # noqa: E402
    ClosedTrade,
    _request_json,
    fetch_funding,
    fetch_klines,
    select_universe,
    summarize,
    to_binance_symbol,
    write_trades_csv,
)

BINANCE_SPOT = "https://api.binance.com"


def fetch_spot_klines(
    symbol: str,
    interval: str = "1h",
    total: int = 8000,
    cache_dir: Path | None = None,
    refresh: bool = False,
) -> list[dict]:
    """Newest `total` spot klines, ascending. Cached as JSON unless refresh."""
    market = to_binance_symbol(symbol)
    if "/" not in symbol:
        raise ValueError(f"bad --symbols entry: {symbol!r} (want BASE/USDT:USDT)")
    cache_path = (cache_dir or (ROOT / "data" / "bt_cache")) / f"{market}_spot_{interval}_{total}.json"
    if not refresh and cache_path.exists():
        return json.loads(cache_path.read_text(encoding="utf-8"))
    out: list[dict] = []
    end_ms: int | None = None
    while len(out) < total:
        limit = min(1000, total - len(out))
        url = (
            f"{BINANCE_SPOT}/api/v3/klines?symbol={urllib.parse.quote(market, safe='')}"
            f"&interval={interval}&limit={limit}"
        )
        if end_ms is not None:
            url += f"&endTime={end_ms}"
        try:
            rows = _request_json(url)
        except RuntimeError as exc:
            raise RuntimeError(f"spot klines fetch failed [{market}]: {exc}") from exc
        if not rows:
            break
        for row in rows:
            out.append(
                {
                    "ts": int(row[0]),
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                }
            )
        end_ms = int(rows[0][0]) - 1
        if len(rows) < limit:
            break
        time.sleep(0.25)
    out.sort(key=lambda k: k["ts"])
    seen: set[int] = set()
    deduped = [k for k in out if not (k["ts"] in seen or seen.add(k["ts"]))]
    result = deduped[-total:]
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(result), encoding="utf-8")
    return result


def fetch_spot_symbols() -> set[str]:
    """Binance spot markets (e.g. BTCUSDT) that are USDT-quoted and trading."""
    try:
        rows = _request_json(f"{BINANCE_SPOT}/api/v3/exchangeInfo")["symbols"]
    except Exception as exc:
        raise RuntimeError(f"spot universe fetch failed: {exc}") from exc
    return {
        s["symbol"]
        for s in rows
        if s.get("quoteAsset") == "USDT"
        and s.get("status") == "TRADING"
        and s.get("isSpotTradingAllowed", True)
    }


def select_carry_universe(n: int) -> list[str]:
    """Top-n perp-volume symbols that also have a spot market (volume order)."""
    broad = select_universe(max(n * 4, 100))
    spot = fetch_spot_symbols()
    return [s for s in broad if to_binance_symbol(s) in spot][: max(0, n)]


@dataclass
class CarryParams:
    entry_thr_bps: float = 3.0  # open when trailing-mean 8h funding >= this (bps)
    exit_thr_bps: float = 1.0  # close when trailing-mean 8h funding < this (bps)
    mean_window: int = 1  # prints in the trailing mean (1 = latest print, v1)
    perp_fee_bps: float = 5.0  # perp taker per side
    perp_slip_bps: float = 2.0  # perp slippage per side
    spot_fee_bps: float = 10.0  # spot taker per side (VIP0)
    spot_slip_bps: float = 2.0  # spot slippage per side


@dataclass
class CarryPair:
    symbol: str
    spot_qty: float
    spot_entry: float
    perp_qty: float
    perp_entry: float
    entry_ts: int
    exit_ts: int
    spot_exit: float
    perp_exit: float
    settled: float  # sum of funding rates over (entry_ts, exit_ts]
    reason: str = "funding-decay"
    net_cached: float = 0.0  # filled by scan_carry for the MTM curve

    def economics(self, p: CarryParams) -> dict[str, float]:
        sr = p.spot_slip_bps / 1e4
        pr = p.perp_slip_bps / 1e4
        spot_entry_fill = self.spot_entry * (1 + sr)
        spot_exit_fill = self.spot_exit * (1 - sr)
        perp_entry_fill = self.perp_entry * (1 - pr)
        perp_exit_fill = self.perp_exit * (1 + pr)
        gross = (self.spot_exit - self.spot_entry) * self.spot_qty + (
            self.perp_entry - self.perp_exit
        ) * self.perp_qty
        spot_slip = self.spot_qty * sr * (self.spot_entry + self.spot_exit)
        perp_slip = self.perp_qty * pr * (self.perp_entry + self.perp_exit)
        spot_fee = (
            self.spot_qty * spot_entry_fill + self.spot_qty * spot_exit_fill
        ) * p.spot_fee_bps / 1e4
        perp_fee = (
            self.perp_qty * perp_entry_fill + self.perp_qty * perp_exit_fill
        ) * p.perp_fee_bps / 1e4
        funding = -1.0 * self.perp_qty * perp_entry_fill * self.settled
        net = gross - spot_slip - perp_slip - spot_fee - perp_fee - funding
        return {
            "gross": gross,
            "spot_slip": spot_slip,
            "perp_slip": perp_slip,
            "spot_fee": spot_fee,
            "perp_fee": perp_fee,
            "funding": funding,
            "net": net,
        }

    def to_closed_trade(self, p: CarryParams) -> ClosedTrade:
        e = self.economics(p)
        return ClosedTrade(
            self.symbol, "carry", round(self.perp_qty, 6), self.entry_ts,
            round(self.perp_entry, 8), self.exit_ts, round(self.perp_exit, 8),
            self.reason, round(e["gross"], 4),
            round(e["spot_fee"] + e["perp_fee"], 4),
            round(e["spot_slip"] + e["perp_slip"], 4),
            round(e["funding"], 4), round(e["net"], 4),
        )


def run_carry_symbol(
    symbol: str,
    spot_klines: list[dict],
    perp_klines: list[dict],
    funding: list[tuple[int, float]],
    notional: float,
    p: CarryParams,
) -> tuple[list[CarryPair], int]:
    """One hedged book per symbol. Pure function (no I/O).

    Returns (closed pairs, open_left). Klines inner-joined on ts; at most
    one open pair (re-entry allowed after an exit).
    """
    spot_by_ts = {int(k["ts"]): k for k in spot_klines}
    steps = [k for k in perp_klines if int(k["ts"]) in spot_by_ts]
    steps.sort(key=lambda k: int(k["ts"]))
    entry_thr = p.entry_thr_bps / 1e4
    exit_thr = p.exit_thr_bps / 1e4
    pairs: list[CarryPair] = []
    recipe: dict | None = None
    fund_idx = 0
    fund_hist: list[float] = []
    window = max(1, p.mean_window)
    for candle in steps:
        ts = int(candle["ts"])
        while fund_idx < len(funding) and funding[fund_idx][0] <= ts:
            fund_hist.append(funding[fund_idx][1])
            fund_idx += 1
        if len(fund_hist) >= window:
            signal: float | None = sum(fund_hist[-window:]) / window
        else:
            signal = None
        spot_px = float(spot_by_ts[ts]["close"])
        perp_px = float(candle["close"])
        if recipe is not None:
            if signal is not None and signal < exit_thr:
                settled = sum(r for fts, r in funding if recipe["ts"] < fts <= ts)
                pairs.append(
                    CarryPair(
                        recipe["symbol"], recipe["spot_qty"], recipe["spot_entry"],
                        recipe["perp_qty"], recipe["perp_entry"], recipe["ts"], ts,
                        spot_px, perp_px, settled,
                    )
                )
                recipe = None
            continue
        if signal is not None and signal >= entry_thr and spot_px > 0 and perp_px > 0:
            recipe = {
                "symbol": symbol,
                "spot_qty": round(notional / spot_px, 6),
                "spot_entry": spot_px,
                "perp_qty": round(notional / perp_px, 6),
                "perp_entry": perp_px,
                "ts": ts,
            }
    return pairs, 1 if recipe is not None else 0


def _advance(series: list[tuple[int, float]], idx: int, dend: int):
    """Latest close at or before dend. Returns (close_or_None, new_idx)."""
    close = None
    while idx < len(series) and series[idx][0] <= dend:
        close = series[idx][1]
        idx += 1
    return close, idx


def carry_portfolio_curve(
    pairs: list[CarryPair],
    closes_by_symbol: dict[str, dict[str, list[tuple[int, float]]]],
    equity: float,
) -> tuple[list[tuple[int, float]], float]:
    """Daily MTM equity curve over all pairs. Returns (curve, max_drawdown).

    Open pairs marked at each leg's latest close; open fees and funding
    accrual are ignored (closed legs carry full costs).
    """
    if not pairs:
        return [], 0.0
    day_ms = 86_400_000
    start_day = min(p.entry_ts for p in pairs) // day_ms
    end_day = max(p.exit_ts for p in pairs) // day_ms
    idx = {s: {"spot": 0, "perp": 0} for s in closes_by_symbol}
    last = {s: {"spot": None, "perp": None} for s in closes_by_symbol}
    curve: list[tuple[int, float]] = []
    peak = equity
    max_dd = 0.0
    for d in range(start_day, end_day + 1):
        dend = (d + 1) * day_ms - 1
        for s, legs in closes_by_symbol.items():
            for leg in ("spot", "perp"):
                close, idx[s][leg] = _advance(legs[leg], idx[s][leg], dend)
                if close is not None:
                    last[s][leg] = close
        val = equity
        for p in pairs:
            if p.exit_ts <= dend:
                val += p.net_cached
            elif p.entry_ts <= dend:
                sc, pc = last[p.symbol]["spot"], last[p.symbol]["perp"]
                if sc is not None and pc is not None:
                    val += (sc - p.spot_entry) * p.spot_qty
                    val += (p.perp_entry - pc) * p.perp_qty
        curve.append((dend, round(val, 2)))
        peak = max(peak, val)
        max_dd = max(max_dd, peak - val)
    return curve, round(max_dd, 2)


def carry_concurrency(pairs: list[CarryPair]) -> tuple[int, float]:
    """(max concurrent pairs, avg hold hours) over closed pairs."""
    if not pairs:
        return 0, 0.0
    events: list[tuple[int, int]] = []
    holds = 0.0
    for p in pairs:
        events.append((p.entry_ts, 1))
        events.append((p.exit_ts, -1))
        holds += (p.exit_ts - p.entry_ts) / 3_600_000
    events.sort(key=lambda e: (e[0], e[1]))
    cur = mx = 0
    for _, delta in events:
        cur += delta
        mx = max(mx, cur)
    return mx, round(holds / len(pairs), 1)


def scan_carry(
    symbols: list[str],
    p: CarryParams,
    interval: str,
    candles: int,
    refresh: bool,
    notional: float,
) -> dict:
    """Per-symbol carry books over a universe. One failure never aborts."""
    all_pairs: list[CarryPair] = []
    closes: dict[str, dict[str, list[tuple[int, float]]]] = {}
    per_symbol: dict[str, int] = {}
    errors: list[str] = []
    open_left = 0
    for idx, sym in enumerate(symbols, 1):
        try:
            spot_kl = fetch_spot_klines(sym, interval, candles, refresh=refresh)
            perp_kl = fetch_klines(sym, interval, candles, refresh=refresh)
            fund = fetch_funding(sym, refresh=refresh)
            pairs, left = run_carry_symbol(sym, spot_kl, perp_kl, fund, notional, p)
        except Exception as exc:
            errors.append(f"{sym}: {exc}")
            print(f"[{idx}/{len(symbols)}] {sym} ERROR {exc}", flush=True)
            continue
        for pair in pairs:
            pair.net_cached = pair.economics(p)["net"]
        all_pairs.extend(pairs)
        open_left += left
        closes[sym] = {
            "spot": sorted((int(k["ts"]), float(k["close"])) for k in spot_kl),
            "perp": sorted((int(k["ts"]), float(k["close"])) for k in perp_kl),
        }
        per_symbol[sym] = len(pairs)
        print(f"[{idx}/{len(symbols)}] {sym} n={len(pairs)}", flush=True)
    all_pairs.sort(key=lambda t: t.entry_ts)
    return {
        "pairs": all_pairs,
        "closes": closes,
        "per_symbol": per_symbol,
        "errors": errors,
        "open_left": open_left,
        "symbols": list(symbols),
    }


def print_carry_report(scan: dict, p: CarryParams, equity: float) -> None:
    pairs: list[CarryPair] = scan["pairs"]
    trades = [pair.to_closed_trade(p) for pair in pairs]
    total = summarize(trades, equity)
    curve, max_dd = carry_portfolio_curve(pairs, scan["closes"], equity)
    mx, avg_hold = carry_concurrency(pairs)
    dd_pct = max_dd / equity * 100 if equity else 0.0
    print(f"\n=== carry scan ({len(scan['symbols'])} symbols) ===")
    print(
        f"costs: spot {p.spot_fee_bps}bps+{p.spot_slip_bps}bps/side,"
        f" perp {p.perp_fee_bps}bps+{p.perp_slip_bps}bps/side,"
        f" entry >={p.entry_thr_bps}bps / exit <{p.exit_thr_bps}bps"
        f" mean={p.mean_window}"
    )
    print(
        f"\npairs {total['trades']} (W {total['wins']} / L {total['losses']} / flat {total['flats']})"
        f"  win {total['win_rate']}%  PF {total['profit_factor']}  exp {total['expectancy']} USDT/pair"
        f"  t {total['t_stat']}"
    )
    print(
        f"gross {total['gross_usdt']:+.2f}  fee -{total['fee_usdt']:.2f}  slip -{total['slip_usdt']:.2f}"
        f"  funding {total['funding_usdt']:+.2f}  => net {total['net_usdt']:+.2f} USDT"
        f" ({total['return_pct']:+.2f}%)"
    )
    print(f"max drawdown (daily MTM): -{max_dd:.2f} USDT ({dd_pct:.2f}%)")
    print(f"max concurrent pairs: {mx}  | avg hold: {avg_hold}h"
          f"  | open at end: {scan['open_left']} (ignored)")
    print(f"errors: {len(scan['errors'])}")
    for err in scan["errors"][:10]:
        print(f"  ERR {err}")
    rows = sorted(scan["per_symbol"].items(), key=lambda kv: kv[1], reverse=True)
    traded = [(s, n) for s, n in rows if n > 0]
    by_sym: dict[str, list[CarryPair]] = {}
    for pair in pairs:
        by_sym.setdefault(pair.symbol, []).append(pair)
    print(f"\n--- traded {len(traded)}/{len(rows)} symbols (net) ---")
    ranked = sorted(
        ((s, summarize([q.to_closed_trade(p) for q in ps], equity)) for s, ps in by_sym.items()),
        key=lambda sv: sv[1]["net_usdt"],
        reverse=True,
    )
    for sym, v in ranked[:15]:
        short = sym.split("/", 1)[0]
        print(f"{short:>12}: n={v['trades']:>3} win={str(v['win_rate']):>5}% PF={str(v['profit_factor']):>5} net={v['net_usdt']:>+10.2f}")
    if len(ranked) > 20:
        print("  ...")
        for sym, v in ranked[-5:]:
            short = sym.split("/", 1)[0]
            print(f"{short:>12}: n={v['trades']:>3} win={str(v['win_rate']):>5}% PF={str(v['profit_factor']):>5} net={v['net_usdt']:>+10.2f}")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest delta-neutral funding carry.")
    parser.add_argument("--symbols", default="",
                        help="comma-separated BASE/USDT:USDT (default: --universe)")
    parser.add_argument("--universe", type=int, default=50)
    parser.add_argument("--interval", default="1h")
    parser.add_argument("--candles", type=int, default=8000)
    parser.add_argument("--entry-bps", type=float, default=3.0)
    parser.add_argument("--exit-bps", type=float, default=1.0)
    parser.add_argument("--mean-window", type=int, default=1,
                        help="prints in trailing funding mean (3 = v2 regime filter)")
    parser.add_argument("--notional", type=float, default=2000.0,
                        help="USD size per leg (spot 2000 + perp 2000)")
    parser.add_argument("--equity", type=float, default=10000.0)
    parser.add_argument("--out", default=None, help="trades CSV path")
    parser.add_argument("--refresh", action="store_true", help="ignore caches")
    args = parser.parse_args()

    p = CarryParams(entry_thr_bps=args.entry_bps, exit_thr_bps=args.exit_bps,
                    mean_window=args.mean_window)
    if args.symbols.strip():
        symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    else:
        symbols = select_carry_universe(args.universe)
        print(f"carry universe top {args.universe}: {len(symbols)} symbols")
        uni_path = ROOT / "data" / "bt_cache" / (
            f"universe_carry_top{args.universe}_"
            f"{datetime.now(tz=timezone.utc).strftime('%Y%m%d')}.json"
        )
        uni_path.parent.mkdir(parents=True, exist_ok=True)
        uni_path.write_text(json.dumps(symbols), encoding="utf-8")
        print(f"  universe list -> {uni_path}")
    if not symbols:
        print("no symbols selected")
        return
    scan = scan_carry(symbols, p, args.interval, args.candles, args.refresh, args.notional)
    print_carry_report(scan, p, args.equity)
    if args.out:
        write_trades_csv(Path(args.out), [pair.to_closed_trade(p) for pair in scan["pairs"]])


if __name__ == "__main__":
    main()
