"""Historical backtest for the futures v1 strategy (standard library only).

Replays Binance USDT-M futures klines through the same signal code the live
bot uses (`strategy.generate_signal`) with live sizing (`risk.position_qty`).
Read this before trusting the numbers:

* Signals use the same trailing lookback as live (`ema_slow + 10` candles),
  so warmup quirks are reproduced, not hidden. Override with --lookback.
* Fills assume the signal candle's close. Taker fees + slippage are charged
  on both sides of every trade (--fee-bps / --slippage-bps).
* When one candle pierces both stop and target, the stop is assumed first
  (conservative).
* Only closed candles are used. The live bot polls every 30s on the forming
  candle and can enter mid-candle on a signal that later vanishes; that
  cannot be reproduced without tick data, so live fills will differ somewhat.
* Funding is OFF by default (--funding-bps-8h 0) and reported separately
  when enabled. The live daily-halt (-3%) IS reproduced (UTC days; the
  live bot uses KST, a minor mismatch).
* One position per symbol, max 3 concurrent entries, same as live.
* --adx-min gates ENTRIES on Wilder ADX (0 = disabled, the live behavior).
  Exits and flips are never gated.
* --entry-mode pullback buys dips in a trend (EMA aligned + RSI faded)
  instead of EMA crosses. Research-only: the live bot only does cross.
* --entry-mode breakout buys N-bar highs / shorts N-bar lows (Donchian).
  Research-only.
* --entry-mode turtle is Donchian-55 entry / Donchian-20 flip exit.
  Research-only.
* --entry-mode fear buys RSI below --fear-rsi-long / shorts above
  --fear-rsi-short, with --max-hold-bars time exits. Research-only.
* --entry-mode session is breakout gated to --session-start/--session-end
  UTC hours (exits ungated). Research-only.
* --entry-mode funding fades extreme funding rates (short when long-pays
  exceeds --funding-thr-bps) using real cached funding history and real
  funding P&L. Research-only.
* --entry-mode surge scans volume-confirmed 1-bar pumps/dumps, then enters
  on a pullback confirmation (dip touches EMA9, closes back through it).
  BTC gates every entry: EMA direction, dump long-block, panic long-halt,
  BTC-lead alt boost, breadth brake, plus an optional macro blackout
  (--macro-events). Shorts mirror longs. Research-only: needs BTC klines
  and qvol candles (stale caches -> re-run with --refresh).

Usage (PC PowerShell, no API keys needed — public market data only):

    cd C:\\Muse\\ai_coin_futures
    python backtest.py --candles 3000
    python backtest.py --candles 5000 --funding-bps-8h 1 --out data\\bt_trades.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import DEFAULT_SYMBOLS  # noqa: E402
from indicators import adx_series, atr_series, ema_series, rsi_series  # noqa: E402
from risk import daily_halted, position_qty  # noqa: E402
from strategy import generate_signal  # noqa: E402
from surge import (  # noqa: E402
    SurgeParams,
    direction_from_emas,
    in_macro_blackout,
    is_major,
    load_macro_events,
    market_stage,
    surge_entry_at,
    surge_trigger,
)

BINANCE_FAPI = "https://fapi.binance.com"
USER_AGENT = "ai-coin-futures-backtest/1.0"


def to_binance_symbol(symbol: str) -> str:
    """BTC/USDT:USDT -> BTCUSDT (1000PEPE stays 1000PEPEUSDT)."""
    return symbol.split("/", 1)[0].upper() + "USDT"


@dataclass
class BacktestParams:
    ema_fast: int = 20
    ema_slow: int = 60
    rsi_period: int = 14
    atr_period: int = 14
    stop_mult: float = 1.5
    tp_mult: float = 2.5
    lookback: int | None = None  # None -> ema_slow + 10 (live behavior)
    risk_pct: float = 1.0
    max_positions: int = 3
    start_equity: float = 10000.0
    leverage: float = 3.0
    fee_bps: float = 5.0  # taker 0.05% per side
    slippage_bps: float = 2.0  # per side
    funding_bps_8h: float = 0.0  # 0 = excluded (reported separately if set)
    daily_stop_pct: float = 3.0
    adx_period: int = 14
    adx_min: float = 0.0  # 0 = no trend filter (entries need ADX >= this)
    entry_mode: str = "cross"  # cross | pullback | breakout | turtle | fear | session | funding | surge
    pullback_rsi_long: float = 45.0  # long when aligned up and RSI below this
    pullback_rsi_short: float = 55.0  # short when aligned down and RSI above this
    donchian_n: int = 20  # breakout lookback (prior N candles, current excluded)
    turtle_entry_n: int = 55  # turtle entry breakout lookback
    turtle_exit_n: int = 20  # turtle flip-exit breakout lookback
    fear_rsi_long: float = 15.0  # fear long when RSI below this
    fear_rsi_short: float = 85.0  # fear short when RSI above this
    session_start_h: int = 12  # session entries allowed from this UTC hour
    session_end_h: int = 20  # session entries blocked from this UTC hour
    funding_thr_bps: float = 5.0  # funding fade threshold in bps/8h
    max_hold_bars: int = 0  # 0 = no time exit, else close after N bars ("time")
    # --- surge mode (backtest-only; see surge.py) ---
    surge_roc_pct: float = 2.0
    surge_rvol_n: int = 20
    surge_rvol_mult: float = 3.0
    surge_atr_mult: float = 1.5
    surge_rel_pct: float = 1.5
    surge_confirm_bars: int = 3
    surge_pullback_ema: int = 9
    surge_cooldown_bars: int = 8
    surge_grow_mult: float = 1.5
    surge_max_flips_day: int = 2
    surge_hold_bars: int = 8
    surge_late_hold_bars: int = 4
    surge_late_risk_mult: float = 0.5
    surge_breadth_pct: float = 30.0
    surge_breadth_roc_pct: float = 3.0
    surge_breadth_bars: int = 4
    surge_alt_boost: float = 1.25
    btc_gate_on: bool = True
    btc_ema_fast: int = 80
    btc_ema_slow: int = 240
    btc_gate_deadband_pct: float = 0.05
    btc_panic_pct: float = 1.5
    btc_panic_bars: int = 2
    btc_dump_roc_pct: float = 3.0
    btc_roc_bars: int = 4
    btc_lead_roc_pct: float = 2.0
    btc_lead_lag_pct: float = 1.0
    macro_blackout_h: float = 1.0

    @property
    def need(self) -> int:
        return max(self.ema_slow, self.rsi_period, self.atr_period) + 2

    @property
    def window(self) -> int:
        return self.lookback or (self.ema_slow + 10)

    @property
    def surge_need(self) -> int:
        return self.surge_params().window

    def surge_params(self) -> SurgeParams:
        return SurgeParams(
            roc_pct=self.surge_roc_pct, rvol_n=self.surge_rvol_n,
            rvol_mult=self.surge_rvol_mult, atr_mult=self.surge_atr_mult,
            atr_period=self.atr_period, rel_pct=self.surge_rel_pct,
            confirm_bars=self.surge_confirm_bars,
            pullback_ema=self.surge_pullback_ema,
            cooldown_bars=self.surge_cooldown_bars,
            grow_mult=self.surge_grow_mult,
            max_flips_day=self.surge_max_flips_day,
            hold_bars=self.surge_hold_bars,
            late_hold_bars=self.surge_late_hold_bars,
            late_risk_mult=self.surge_late_risk_mult,
            breadth_pct=self.surge_breadth_pct,
            breadth_roc_pct=self.surge_breadth_roc_pct,
            breadth_bars=self.surge_breadth_bars,
            alt_boost=self.surge_alt_boost, btc_ema_fast=self.btc_ema_fast,
            btc_ema_slow=self.btc_ema_slow,
            btc_gate_deadband_pct=self.btc_gate_deadband_pct,
            btc_panic_pct=self.btc_panic_pct,
            btc_panic_bars=self.btc_panic_bars,
            btc_dump_roc_pct=self.btc_dump_roc_pct,
            btc_roc_bars=self.btc_roc_bars,
            btc_lead_roc_pct=self.btc_lead_roc_pct,
            btc_lead_lag_pct=self.btc_lead_lag_pct,
        )


@dataclass
class ClosedTrade:
    symbol: str
    side: str
    qty: float
    entry_ts: int
    entry_px: float
    exit_ts: int
    exit_px: float
    reason: str  # stop | take-profit | flip | time
    gross: float
    fee: float
    slip: float
    funding: float
    net: float


@dataclass
class _Open:
    side: str
    qty: float
    entry: float
    stop: float
    tp: float
    entry_ts: int
    entry_step: int
    max_hold: int = 0  # 0 = fall back to p.max_hold_bars (surge sets its own)


def exit_for_candle(side: str, stop: float, tp: float, high: float, low: float) -> str | None:
    """Stop/target check for one candle. Both pierced -> stop (conservative)."""
    if side == "long":
        if low <= stop:
            return "stop"
        if high >= tp:
            return "take-profit"
        return None
    if high >= stop:
        return "stop"
    if low <= tp:
        return "take-profit"
    return None


def _request_json(url: str) -> list | dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return json.loads(res.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"request failed: {exc}") from exc


def fetch_klines(
    symbol: str,
    interval: str = "1h",
    total: int = 3000,
    cache_dir: Path | None = None,
    refresh: bool = False,
) -> list[dict]:
    """Newest `total` USDT-M klines, ascending. Cached as JSON unless refresh.

    Each candle carries quote volume ("qvol", USDT turnover) for surge mode.
    Caches written before qvol existed lack the key: surge mode refuses them
    with a --refresh hint instead of silently misfiring.
    """
    market = to_binance_symbol(symbol)
    if "/" not in symbol:
        raise ValueError(f"bad --symbols entry: {symbol!r} (want BASE/USDT:USDT)")
    cache_path = (cache_dir or (ROOT / "data" / "bt_cache")) / f"{market}_{interval}_{total}.json"
    if not refresh and cache_path.exists():
        return json.loads(cache_path.read_text(encoding="utf-8"))
    out: list[dict] = []
    end_ms: int | None = None
    while len(out) < total:
        limit = min(1500, total - len(out))
        url = f"{BINANCE_FAPI}/fapi/v1/klines?symbol={urllib.parse.quote(market, safe='')}&interval={interval}&limit={limit}"
        if end_ms is not None:
            url += f"&endTime={end_ms}"
        try:
            rows = _request_json(url)
        except RuntimeError as exc:
            raise RuntimeError(f"klines fetch failed [{market}]: {exc}") from exc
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
                    "qvol": float(row[7]),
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


def fetch_funding(
    symbol: str,
    cache_dir: Path | None = None,
    refresh: bool = False,
    max_records: int = 5000,
) -> list[tuple[int, float]]:
    """All available 8h funding records for a USDT-M market, ascending.

    Returns [(fundingTime_ms, rate)] where rate is a fraction (0.0001 = 1bp),
    paid by longs when positive. Public endpoint, cached as JSON.
    """
    market = to_binance_symbol(symbol)
    if "/" not in symbol:
        raise ValueError(f"bad --symbols entry: {symbol!r} (want BASE/USDT:USDT)")
    cache_path = (cache_dir or (ROOT / "data" / "bt_cache")) / f"{market}_funding.json"
    if not refresh and cache_path.exists():
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return [(int(ts), float(rate)) for ts, rate in raw["records"]]
    out: list[tuple[int, float]] = []
    seen: set[int] = set()
    end_ms: int | None = None
    pages = 0
    # NOTE: paginate until no fresh rows, not until a short page: the
    # endpoint may cap a page below `limit` while older history remains.
    while len(out) < max_records and pages < 50:
        pages += 1
        url = f"{BINANCE_FAPI}/fapi/v1/fundingRate?symbol={urllib.parse.quote(market, safe='')}&limit=1000"
        if end_ms is not None:
            url += f"&endTime={end_ms}"
        try:
            rows = _request_json(url)
        except RuntimeError as exc:
            raise RuntimeError(f"funding fetch failed [{market}]: {exc}") from exc
        if not rows:
            break
        fresh = [
            (int(r["fundingTime"]), float(r["fundingRate"]))
            for r in rows
            if int(r["fundingTime"]) not in seen
        ]
        if not fresh:
            break
        for ts, rate in fresh:
            seen.add(ts)
            out.append((ts, rate))
        end_ms = min(seen) - 1
        time.sleep(0.25)
    out.sort()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps({"records": out}), encoding="utf-8")
    return out


def _utc_day(ts_ms: int):
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).date()


def compute_entry(
    closes: list[float],
    highs: list[float],
    lows: list[float],
    p: BacktestParams,
    ts_ms: int | None = None,
    funding_rate: float | None = None,
) -> tuple[str, float, float, str] | None:
    """(side, stop_dist, tp_dist, reason) or None when no entry now.

    Cross/pullback use the trailing `window` (the live lookback);
    breakout uses the trailing `donchian_n + 1` candles.
    Session needs the signal candle's `ts_ms`; funding needs the latest
    known `funding_rate` (None = unknown = no entry).
    """
    if p.entry_mode == "turtle":
        n = max(2, p.turtle_entry_n)
        if len(closes) < n + 1:
            return None
        price = closes[-1]
        atr = atr_series(highs[-p.window :], lows[-p.window :], closes[-p.window :], p.atr_period)[-1]
        if atr is None or atr <= 0:
            return None
        if price > max(highs[-n - 1 : -1]):
            return ("long", atr * p.stop_mult, atr * p.tp_mult, f"turtle long, {n}bar high")
        if price < min(lows[-n - 1 : -1]):
            return ("short", atr * p.stop_mult, atr * p.tp_mult, f"turtle short, {n}bar low")
        return None
    if p.entry_mode == "fear":
        w_closes = closes[-p.window :]
        rsi = rsi_series(w_closes, p.rsi_period)[-1]
        atr = atr_series(highs[-p.window :], lows[-p.window :], w_closes, p.atr_period)[-1]
        if rsi is None or atr is None or atr <= 0:
            return None
        if rsi < p.fear_rsi_long:
            return ("long", atr * p.stop_mult, atr * p.tp_mult, f"fear long, RSI {rsi:.1f}")
        if rsi > p.fear_rsi_short:
            return ("short", atr * p.stop_mult, atr * p.tp_mult, f"fear short, RSI {rsi:.1f}")
        return None
    if p.entry_mode == "funding":
        if funding_rate is None:
            return None
        thr = p.funding_thr_bps / 1e4
        atr = atr_series(highs[-p.window :], lows[-p.window :], closes[-p.window :], p.atr_period)[-1]
        if atr is None or atr <= 0:
            return None
        if funding_rate > thr:
            return ("short", atr * p.stop_mult, atr * p.tp_mult,
                    f"funding short, rate {funding_rate * 1e4:+.1f}bps")
        if funding_rate < -thr:
            return ("long", atr * p.stop_mult, atr * p.tp_mult,
                    f"funding long, rate {funding_rate * 1e4:+.1f}bps")
        return None
    mode = p.entry_mode
    if mode == "session":
        if ts_ms is None:
            return None
        hour = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).hour
        if not (p.session_start_h <= hour < p.session_end_h):
            return None
        mode = "breakout"
    if mode == "breakout":
        n = max(2, p.donchian_n)
        if len(closes) < n + 1:
            return None
        price = closes[-1]
        atr = atr_series(highs[-p.window :], lows[-p.window :], closes[-p.window :], p.atr_period)[-1]
        if atr is None or atr <= 0:
            return None
        if price > max(highs[-n - 1 : -1]):
            return ("long", atr * p.stop_mult, atr * p.tp_mult, f"breakout long, {n}bar high")
        if price < min(lows[-n - 1 : -1]):
            return ("short", atr * p.stop_mult, atr * p.tp_mult, f"breakout short, {n}bar low")
        return None
    window = p.window
    closes, highs, lows = closes[-window:], highs[-window:], lows[-window:]
    if p.entry_mode == "pullback":
        fast = ema_series(closes, p.ema_fast)[-1]
        slow = ema_series(closes, p.ema_slow)[-1]
        rsi = rsi_series(closes, p.rsi_period)[-1]
        atr = atr_series(highs, lows, closes, p.atr_period)[-1]
        if fast is None or slow is None or rsi is None or atr is None or atr <= 0:
            return None
        if fast > slow and rsi < p.pullback_rsi_long:
            return ("long", atr * p.stop_mult, atr * p.tp_mult,
                    f"pullback long, EMA{p.ema_fast}/{p.ema_slow} + RSI {rsi:.1f}")
        if fast < slow and rsi > p.pullback_rsi_short:
            return ("short", atr * p.stop_mult, atr * p.tp_mult,
                    f"pullback short, EMA{p.ema_fast}/{p.ema_slow} + RSI {rsi:.1f}")
        return None
    sig = generate_signal(
        closes, highs, lows,
        ema_fast=p.ema_fast, ema_slow=p.ema_slow, rsi_period=p.rsi_period,
        atr_period=p.atr_period, stop_mult=p.stop_mult, tp_mult=p.tp_mult,
    )
    if sig is None or sig.side == "flat":
        return None
    return (sig.side, sig.stop_dist, sig.tp_dist, sig.reason)


def is_flip_exit(
    pos_side: str, closes: list[float], highs: list[float], lows: list[float], p: BacktestParams
) -> bool:
    """True when the position's trend reversed: opposite cross (cross mode),
    lost EMA alignment (pullback mode), opposite Donchian break (breakout,
    session), or opposite turtle-exit-channel break (turtle mode).
    Fear/funding never flip (stop/tp/time exits only).
    """
    if p.entry_mode == "turtle":
        m = max(2, p.turtle_exit_n)
        if len(closes) < m + 1:
            return False
        price = closes[-1]
        if pos_side == "long":
            return price < min(lows[-m - 1 : -1])
        return price > max(highs[-m - 1 : -1])
    if p.entry_mode in ("breakout", "session"):
        n = max(2, p.donchian_n)
        if len(closes) < n + 1:
            return False
        price = closes[-1]
        if pos_side == "long":
            return price < min(lows[-n - 1 : -1])
        return price > max(highs[-n - 1 : -1])
    if p.entry_mode in ("fear", "funding"):
        return False
    window = p.window
    closes, highs, lows = closes[-window:], highs[-window:], lows[-window:]
    if p.entry_mode == "pullback":
        fast = ema_series(closes, p.ema_fast)[-1]
        slow = ema_series(closes, p.ema_slow)[-1]
        if fast is None or slow is None:
            return False
        return (pos_side == "long" and fast < slow) or (pos_side == "short" and fast > slow)
    sig = generate_signal(
        closes, highs, lows,
        ema_fast=p.ema_fast, ema_slow=p.ema_slow, rsi_period=p.rsi_period,
        atr_period=p.atr_period, stop_mult=p.stop_mult, tp_mult=p.tp_mult,
    )
    if sig is None:
        return False
    return (pos_side == "long" and sig.side == "short") or (
        pos_side == "short" and sig.side == "long"
    )


def run_backtest(
    klines_by_symbol: dict[str, list[dict]],
    p: BacktestParams,
    funding_by_symbol: dict[str, list[tuple[int, float]]] | None = None,
    btc_klines: list[dict] | None = None,
    macro_events_ms: list[int] | None = None,
) -> dict:
    """Replay klines through the live strategy. Pure function (no I/O).

    `funding_by_symbol` maps symbol -> sorted [(fundingTime_ms, rate)];
    when given, real funding P&L is added on top of the flat
    --funding-bps-8h estimate (leave that at 0 to avoid double counting).
    Surge mode additionally reads `btc_klines` (regime, ts-aligned) and
    `macro_events_ms` (blackout): pass BTC klines explicitly or include
    BTC/USDT:USDT in `klines_by_symbol`.
    """
    symbols = list(klines_by_symbol)
    closes: dict[str, list[float]] = {s: [] for s in symbols}
    highs: dict[str, list[float]] = {s: [] for s in symbols}
    lows: dict[str, list[float]] = {s: [] for s in symbols}
    opens_px: dict[str, list[float]] = {s: [] for s in symbols}
    volumes: dict[str, list[float]] = {s: [] for s in symbols}
    opens: dict[str, _Open | None] = {s: None for s in symbols}
    trades: list[ClosedTrade] = []
    curve: list[tuple[int, float]] = []
    skipped_cap = 0
    skipped_zero = 0
    skipped_halt = 0
    skipped_adx = 0
    skipped_btc = 0
    skipped_panic = 0
    skipped_cool = 0
    skipped_flip = 0
    skipped_macro = 0

    surge = p.entry_mode == "surge"
    sp = p.surge_params() if surge else None
    step_btc: list[float] = []  # BTC close aligned to each loop step
    btc_ema_f: list[float | None] = []
    btc_ema_s: list[float | None] = []
    if surge:
        assert sp is not None
        for s in symbols:
            kl = klines_by_symbol[s]
            if kl and "qvol" not in kl[0]:
                raise RuntimeError(
                    f"surge mode needs quote volume per candle; {s} cache is stale"
                    " -> re-run with --refresh"
                )
        if btc_klines is None:
            for s in symbols:
                if s.split("/", 1)[0].upper() == "BTC":
                    btc_klines = klines_by_symbol[s]
                    break
        if not btc_klines:
            raise RuntimeError("surge mode needs BTC klines (fetch BTC/USDT:USDT too)")
        bts = [int(k["ts"]) for k in btc_klines]
        bpx = [float(k["close"]) for k in btc_klines]
        n_steps = min((len(v) for v in klines_by_symbol.values()), default=0)
        ptr = 0
        for i in range(n_steps):
            # min-ts across legs: never let BTC run ahead of a traded bar.
            step_ts = min(int(klines_by_symbol[s][i]["ts"]) for s in symbols)
            while ptr + 1 < len(bts) and bts[ptr + 1] <= step_ts:
                ptr += 1
            if bts[ptr] > step_ts:
                raise RuntimeError("BTC klines start after the traded grid -> re-run with --refresh")
            step_btc.append(bpx[ptr])
        btc_ema_f = ema_series(step_btc, sp.btc_ema_fast)
        btc_ema_s = ema_series(step_btc, sp.btc_ema_slow)
    last_exit: dict[str, tuple[int, str, float] | None] = {s: None for s in symbols}
    entry_trig: dict[str, float] = {}
    flips_day: dict[str, int] = {s: 0 for s in symbols}
    panic_until = -1
    surge_ctx: dict[int, tuple] = {}

    def stage_at(i: int):
        """(btc_direction, MarketStage, btc_1bar_roc) for loop step i."""
        assert sp is not None
        hit = surge_ctx.get(i)
        if hit is not None:
            return hit
        if p.btc_gate_on:
            bdir = direction_from_emas(btc_ema_f[i], btc_ema_s[i], sp.btc_gate_deadband_pct)
        else:
            bdir = "both"
        broc1 = (
            (step_btc[i] / step_btc[i - 1] - 1.0) * 100.0
            if i >= 1 and step_btc[i - 1]
            else None
        )
        mrocs: list[float] = []
        ups = 0
        tot = 0
        look = max(sp.breadth_bars, sp.btc_roc_bars)
        if i >= look:
            for s in symbols:
                kl = klines_by_symbol[s]
                base = s.split("/", 1)[0].upper()
                prev_r = float(kl[i - sp.btc_roc_bars]["close"])
                prev_b = float(kl[i - sp.breadth_bars]["close"])
                now = float(kl[i]["close"])
                if prev_r and base != "BTC" and is_major(s):
                    mrocs.append((now / prev_r - 1.0) * 100.0)
                if prev_b and base != "BTC":
                    tot += 1
                    if (now / prev_b - 1.0) * 100.0 >= sp.breadth_roc_pct:
                        ups += 1
        breadth = (ups / tot * 100.0) if tot >= 3 else None
        st = market_stage(step_btc[max(0, i - sp.btc_roc_bars) : i + 1], sp,
                          majors_roc=mrocs or None, breadth=breadth)
        surge_ctx[i] = (bdir, st, broc1)
        return surge_ctx[i]
    adx_full: dict[str, list[float | None]] = {}
    if p.adx_min > 0:
        for s in symbols:
            kl = klines_by_symbol[s]
            adx_full[s] = adx_series(
                [float(k["high"]) for k in kl],
                [float(k["low"]) for k in kl],
                [float(k["close"]) for k in kl],
                p.adx_period,
            )

    fund_recs = funding_by_symbol or {}
    fund_idx: dict[str, int] = {s: 0 for s in symbols}
    fund_cur: dict[str, float | None] = {s: None for s in symbols}

    closed_eq = p.start_equity
    peak = p.start_equity
    max_dd = 0.0
    day = None
    day_start_eq = p.start_equity
    realized_today = 0.0

    fee_rate = p.fee_bps / 1e4
    slip_rate = p.slippage_bps / 1e4
    fund_rate = p.funding_bps_8h / 1e4

    def close_trade(symbol: str, pos: _Open, exit_ts: int, exit_px: float, reason: str) -> None:
        nonlocal closed_eq, realized_today
        direction = 1.0 if pos.side == "long" else -1.0
        gross = direction * (exit_px - pos.entry) * pos.qty
        slip = pos.qty * slip_rate * (pos.entry + exit_px)
        if pos.side == "long":
            entry_fill, exit_fill = pos.entry * (1 + slip_rate), exit_px * (1 - slip_rate)
        else:
            entry_fill, exit_fill = pos.entry * (1 - slip_rate), exit_px * (1 + slip_rate)
        fee = (pos.qty * entry_fill + pos.qty * exit_fill) * fee_rate
        hours = max(0.0, (exit_ts - pos.entry_ts) / 3_600_000)
        funding = direction * fund_rate * (hours / 8.0) * pos.qty * entry_fill
        recs = (funding_by_symbol or {}).get(symbol) or []
        if recs:
            settled = sum(rate for fts, rate in recs if pos.entry_ts < fts <= exit_ts)
            funding += direction * pos.qty * entry_fill * settled
        net = gross - slip - fee - funding
        trades.append(
            ClosedTrade(
                symbol, pos.side, round(pos.qty, 6), pos.entry_ts,
                round(entry_fill, 8), exit_ts, round(exit_fill, 8), reason,
                round(gross, 4), round(fee, 4), round(slip, 4),
                round(funding, 4), round(net, 4),
            )
        )
        closed_eq += net
        realized_today += net

    steps = min((len(v) for v in klines_by_symbol.values()), default=0)
    for i in range(steps):
        if surge:
            assert sp is not None
            _, _, broc1 = stage_at(i)
            if broc1 is not None and broc1 <= -sp.btc_panic_pct:
                panic_until = i + sp.btc_panic_bars
        for symbol in symbols:
            candle = klines_by_symbol[symbol][i]
            ts = int(candle["ts"])
            if day is None:
                day = _utc_day(ts)
            elif _utc_day(ts) != day:
                day = _utc_day(ts)
                day_start_eq = closed_eq
                realized_today = 0.0
                if surge:
                    for s in symbols:
                        flips_day[s] = 0
            closes[symbol].append(float(candle["close"]))
            highs[symbol].append(float(candle["high"]))
            lows[symbol].append(float(candle["low"]))
            opens_px[symbol].append(float(candle["open"]))
            if surge:
                volumes[symbol].append(float(candle["qvol"]))
            recs = fund_recs.get(symbol)
            if recs:
                j = fund_idx[symbol]
                while j < len(recs) and recs[j][0] <= ts:
                    fund_cur[symbol] = recs[j][1]
                    j += 1
                fund_idx[symbol] = j

            pos = opens[symbol]
            if pos is not None and pos.entry_step < i:
                hit = exit_for_candle(pos.side, pos.stop, pos.tp, float(candle["high"]), float(candle["low"]))
                if hit is not None:
                    opens[symbol] = None
                    close_trade(symbol, pos, ts, pos.stop if hit == "stop" else pos.tp, hit)
                    if surge:
                        last_exit[symbol] = (i, pos.side, abs(entry_trig.get(symbol, 0.0)))
                    pos = None
                else:
                    eff_hold = pos.max_hold or p.max_hold_bars
                    if eff_hold > 0 and (i - pos.entry_step) >= eff_hold:
                        opens[symbol] = None
                        close_trade(symbol, pos, ts, float(candle["close"]), "time")
                        if surge:
                            last_exit[symbol] = (i, pos.side, abs(entry_trig.get(symbol, 0.0)))
                        pos = None

            need = p.surge_need if surge else p.need
            if len(closes[symbol]) < need:
                continue
            w_closes = closes[symbol]
            w_highs = highs[symbol]
            w_lows = lows[symbol]
            price = float(candle["close"])
            risk_for_size = p.risk_pct
            hold_for_pos = 0
            trig_for_pos = 0.0
            flipped_new_side = False
            if surge:
                assert sp is not None
                w = min(len(w_closes), sp.window)
                btc_win = step_btc[i - w + 1 : i + 1]
            if pos is not None:
                if surge:
                    # raw opposite trigger flips fast: exits skip confirmation.
                    trig_now = surge_trigger(
                        w_closes[-w:], w_highs[-w:], w_lows[-w:],
                        volumes[symbol][-w:], btc_win, sp,
                    )
                    do_flip = trig_now is not None and trig_now.side != pos.side
                else:
                    do_flip = is_flip_exit(pos.side, w_closes, w_highs, w_lows, p)
                if do_flip:
                    opens[symbol] = None
                    close_trade(symbol, pos, ts, price, "flip")
                    if surge:
                        last_exit[symbol] = (i, pos.side, abs(entry_trig.get(symbol, 0.0)))
                continue
            if surge:
                assert sp is not None
                if in_macro_blackout(ts, macro_events_ms or [], p.macro_blackout_h):
                    skipped_macro += 1
                    continue
                bdir, st, _ = stage_at(i)
                roc_mult = 1.0 if is_major(symbol) else st.alt_roc_mult
                entry5 = surge_entry_at(
                    w_closes[-w:], w_highs[-w:], w_lows[-w:],
                    opens_px[symbol][-w:], volumes[symbol][-w:], btc_win, sp,
                    stop_mult=p.stop_mult, tp_mult=p.tp_mult, roc_mult=roc_mult,
                )
                if entry5 is None:
                    continue
                side, stop_dist, tp_dist = entry5.side, entry5.stop_dist, entry5.tp_dist
                if side == "long" and i <= panic_until:
                    # v2: panic blocks longs only (dumps drag alts down,
                    # so shorts stay allowed).
                    skipped_panic += 1
                    continue
                if (bdir == "long_only" and side != "long") or (
                    bdir == "short_only" and side != "short"
                ):
                    skipped_btc += 1
                    continue
                if side == "long" and st.block_longs:
                    skipped_btc += 1
                    continue
                lx = last_exit[symbol]
                if lx is not None:
                    lx_step, lx_side, lx_roc = lx
                    if lx_side == side and (i - lx_step) < p.surge_cooldown_bars:
                        if abs(entry5.trig_roc) < p.surge_grow_mult * lx_roc:
                            skipped_cool += 1
                            continue
                    if lx_side != side:
                        if flips_day[symbol] >= p.surge_max_flips_day:
                            skipped_flip += 1
                            continue
                        flipped_new_side = True
                risk_for_size = p.risk_pct * st.risk_mult
                hold_for_pos = st.hold_bars
                trig_for_pos = entry5.trig_roc
            else:
                entry = compute_entry(w_closes, w_highs, w_lows, p,
                                      ts_ms=ts, funding_rate=fund_cur[symbol])
                if entry is None:
                    continue
                side, stop_dist, tp_dist, _reason = entry
            halted = daily_halted(
                realized_today_usdt=realized_today,
                day_start_equity=day_start_eq,
                stop_pct=p.daily_stop_pct,
            )
            if halted:
                skipped_halt += 1
                continue
            if sum(1 for v in opens.values() if v is not None) >= max(1, p.max_positions):
                skipped_cap += 1
                continue
            if p.adx_min > 0:
                aval = adx_full[symbol][i] if i < len(adx_full[symbol]) else None
                if aval is None or aval < p.adx_min:
                    skipped_adx += 1
                    continue
            qty = position_qty(
                equity_usdt=closed_eq, risk_pct=risk_for_size, stop_dist=stop_dist,
                mark_price=price, leverage=p.leverage,
            )
            qty = round(qty, 6)
            if qty <= 0:
                skipped_zero += 1
                continue
            if side == "long":
                stop, tp = price - stop_dist, price + tp_dist
            else:
                stop, tp = price + stop_dist, price - tp_dist
            opens[symbol] = _Open(side, qty, price, stop, tp, ts, i, hold_for_pos)
            if surge:
                entry_trig[symbol] = trig_for_pos
                if flipped_new_side:
                    flips_day[symbol] += 1

        mtm = closed_eq
        for symbol in symbols:
            pos = opens[symbol]
            if pos is None:
                continue
            mark = closes[symbol][-1]
            mtm += (mark - pos.entry) * pos.qty if pos.side == "long" else (pos.entry - mark) * pos.qty
        last_ts = max(int(klines_by_symbol[s][i]["ts"]) for s in symbols)
        curve.append((last_ts, round(mtm, 2)))
        peak = max(peak, mtm)
        max_dd = max(max_dd, peak - mtm)

    return {
        "trades": trades,
        "curve": curve,
        "max_drawdown": round(max_dd, 2),
        "skipped": {"cap": skipped_cap, "zero_qty": skipped_zero, "halted": skipped_halt,
                    "adx": skipped_adx, "btc": skipped_btc, "panic": skipped_panic,
                    "cooldown": skipped_cool, "flipcap": skipped_flip,
                    "macro": skipped_macro},
        "open_left": sum(1 for v in opens.values() if v is not None),
    }


def summarize(trades: list[ClosedTrade], start_equity: float) -> dict:
    """Win rate / profit factor / expectancy on NET pnl (costs included)."""
    nets = [t.net for t in trades]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n < 0]
    gross_profit = sum(wins)
    gross_loss = -sum(losses)
    if gross_loss > 0:
        pf = gross_profit / gross_loss
    else:
        pf = float("inf") if gross_profit > 0 else 0.0
    decided = wins + losses
    if len(nets) > 1:
        sd = statistics.stdev(nets)
        mean = sum(nets) / len(nets)
        t = mean / (sd / (len(nets) ** 0.5)) if sd > 0 else 0.0
    else:
        t = None
    return {
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "flats": len(trades) - len(decided),
        "win_rate": round(len(wins) / len(decided) * 100, 1) if decided else None,
        "gross_usdt": round(sum(t.gross for t in trades), 2),
        "fee_usdt": round(sum(t.fee for t in trades), 2),
        "slip_usdt": round(sum(t.slip for t in trades), 2),
        "funding_usdt": round(sum(t.funding for t in trades), 2),
        "net_usdt": round(sum(nets), 2),
        "profit_factor": round(pf, 2) if pf != float("inf") else "inf",
        "avg_win": round(sum(wins) / len(wins), 2) if wins else None,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else None,
        "expectancy": round(sum(nets) / len(nets), 2) if nets else None,
        "t_stat": round(t, 2) if t is not None else None,
        "return_pct": round(sum(nets) / start_equity * 100, 2) if start_equity else None,
    }


def _mode_tag(p: BacktestParams) -> str:
    if p.entry_mode == "turtle":
        return f" ({p.turtle_entry_n}/{p.turtle_exit_n})"
    if p.entry_mode == "fear":
        return f" (RSI<{p.fear_rsi_long}/>{p.fear_rsi_short} hold<={p.max_hold_bars})"
    if p.entry_mode == "session":
        return f" ({p.session_start_h:02d}-{p.session_end_h:02d}UTC donchian {p.donchian_n})"
    if p.entry_mode == "funding":
        return f" (thr {p.funding_thr_bps}bps hold<={p.max_hold_bars})"
    if p.entry_mode == "surge":
        return (f" (roc {p.surge_roc_pct}% rvol {p.surge_rvol_mult}x"
                f" rel {p.surge_rel_pct}pp confirm<={p.surge_confirm_bars}"
                f" hold<={p.surge_hold_bars})")
    if p.entry_mode == "breakout":
        return f" (donchian {p.donchian_n})"
    return ""


def print_report(result: dict, p: BacktestParams, interval: str, candles: int) -> None:
    trades: list[ClosedTrade] = result["trades"]
    total = summarize(trades, p.start_equity)
    dd = result["max_drawdown"]
    first = trades[0].entry_ts if trades else None
    last = trades[-1].exit_ts if trades else None

    def fmt_ts(ts: int | None) -> str:
        if ts is None:
            return "-"
        return datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

    print(f"\n=== backtest ({interval} x{candles}, lookback {p.window}) ===")
    print(f"period with trades: {fmt_ts(first)} -> {fmt_ts(last)} (UTC)")
    print(
        f"costs: fee {p.fee_bps}bps/side, slip {p.slippage_bps}bps/side, "
        f"funding {p.funding_bps_8h}bps/8h, risk {p.risk_pct}%, maxpos {p.max_positions}, "
        f"stop {p.stop_mult}x / tp {p.tp_mult}x ATR, adx>={p.adx_min} (n={p.adx_period}), "
        f"entry {p.entry_mode}{_mode_tag(p)}"
    )
    print(
        f"\ntrades {total['trades']} (W {total['wins']} / L {total['losses']} / flat {total['flats']})"
        f"  win {total['win_rate']}%  PF {total['profit_factor']}  exp {total['expectancy']} USDT/trade"
        f"  t {total['t_stat']}"
    )
    print(
        f"gross {total['gross_usdt']:+.2f}  fee -{total['fee_usdt']:.2f}  slip -{total['slip_usdt']:.2f}"
        f"  funding {total['funding_usdt']:+.2f}  => net {total['net_usdt']:+.2f} USDT"
        f" ({total['return_pct']:+.2f}%)"
    )
    print(f"max drawdown (MTM): -{dd:.2f} USDT")
    sk = result["skipped"]
    extra = "".join(f", {k} {sk[k]}"
                    for k in ("btc", "panic", "cooldown", "flipcap", "macro") if sk.get(k))
    print(f"skipped entries: cap {sk['cap']}, zero-qty {sk['zero_qty']},"
          f" halted {sk['halted']}, adx {sk['adx']}{extra}"
          f"  | open at end: {result['open_left']} (ignored)")

    by_sym: dict[str, list[ClosedTrade]] = {}
    for t in trades:
        by_sym.setdefault(t.symbol.split("/", 1)[0], []).append(t)
    print("\n--- per symbol (net) ---")
    for sym in sorted(by_sym):
        s = summarize(by_sym[sym], p.start_equity)
        print(
            f"{sym:>10}: n={s['trades']:>3} win={str(s['win_rate']):>5}% PF={str(s['profit_factor']):>5}"
            f" net={s['net_usdt']:>+10.2f} exp={s['expectancy']}"
        )
    reasons: dict[str, int] = {}
    for t in trades:
        reasons[t.reason] = reasons.get(t.reason, 0) + 1
    print("\n--- exit reasons ---")
    print(" ".join(f"{k}={v}" for k, v in sorted(reasons.items())) or "(no trades)")
    print()


def write_trades_csv(path: Path, trades: list[ClosedTrade]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            ["symbol", "side", "qty", "entry_ts", "entry_px", "exit_ts", "exit_px",
             "reason", "gross", "fee", "slip", "funding", "net"]
        )
        for t in trades:
            w.writerow(
                [t.symbol, t.side, t.qty, t.entry_ts, t.entry_px, t.exit_ts, t.exit_px,
                 t.reason, t.gross, t.fee, t.slip, t.funding, t.net]
            )
    print(f"wrote {len(trades)} trades -> {path}")


def select_symbols(symbols_arg: str, exclude_arg: str = "") -> list[str]:
    """Parse --symbols and drop --exclude shorts (case-insensitive)."""
    symbols = [s.strip() for s in symbols_arg.split(",") if s.strip()]
    dropped = {e.strip().upper() for e in exclude_arg.split(",") if e.strip()}
    if not dropped:
        return symbols
    return [s for s in symbols if s.split("/", 1)[0].upper() not in dropped]


def select_universe(n: int) -> list[str]:
    """Top-n USDT-M perpetuals by 24h quote volume -> BASE/USDT:USDT keys."""
    try:
        info_rows = _request_json(f"{BINANCE_FAPI}/fapi/v1/exchangeInfo")["symbols"]
        tickers = _request_json(f"{BINANCE_FAPI}/fapi/v1/ticker/24hr")
    except Exception as exc:
        raise RuntimeError(f"universe fetch failed: {exc}") from exc
    info = {s.get("symbol"): s for s in info_rows}
    cands: list[tuple[float, str]] = []
    for t in tickers:
        meta = info.get(t.get("symbol"))
        if meta is None:
            continue
        if meta.get("quoteAsset") != "USDT":
            continue
        if meta.get("contractType") != "PERPETUAL":
            continue
        if meta.get("status") != "TRADING":
            continue
        try:
            qv = float(t.get("quoteVolume") or 0.0)
        except (TypeError, ValueError):
            continue
        base = meta.get("baseAsset") or t["symbol"].replace("USDT", "")
        cands.append((qv, f"{base}/USDT:USDT"))
    cands.sort(key=lambda c: c[0], reverse=True)
    return [s for _, s in cands[:max(0, n)]]


def scan_universe(
    symbols: list[str],
    p: BacktestParams,
    interval: str,
    candles: int,
    refresh: bool,
    equity_total: float,
    btc_klines: list[dict] | None = None,
    macro_events_ms: list[int] | None = None,
) -> dict:
    """Per-symbol backtests over a broad universe (screening, not a portfolio).

    Each symbol runs standalone with equity_total/len(symbols) and
    max_positions=1, so sizing stays conservative. Aggregate trades are
    sorted by entry time. Survivors-only: delisted coins are absent.
    One symbol's fetch failure never aborts the scan (see "errors").
    Surge legs share one BTC regime series; breadth needs 3+ legs, so the
    late-stage brake only applies in portfolio runs, not here.
    """
    legs = max(1, len(symbols))
    per_leg = equity_total / legs
    all_trades: list[ClosedTrade] = []
    per_symbol: dict[str, dict] = {}
    skipped = {"cap": 0, "zero_qty": 0, "halted": 0, "adx": 0,
               "btc": 0, "panic": 0, "cooldown": 0, "flipcap": 0, "macro": 0}
    errors: list[str] = []
    for idx, sym in enumerate(symbols, 1):
        try:
            kl = fetch_klines(sym, interval, candles, refresh=refresh)
            fund = None
            if p.entry_mode == "funding":
                fund = fetch_funding(sym, refresh=refresh)
            leg = replace(p, start_equity=per_leg, max_positions=1)
            r = run_backtest({sym: kl}, leg,
                             funding_by_symbol=({sym: fund} if fund else None),
                             btc_klines=btc_klines,
                             macro_events_ms=macro_events_ms)
        except Exception as exc:
            errors.append(f"{sym}: {exc}")
            print(f"[{idx}/{legs}] {sym} ERROR {exc}", flush=True)
            continue
        all_trades.extend(r["trades"])
        per_symbol[sym] = summarize(r["trades"], per_leg)
        for k in skipped:
            skipped[k] += r["skipped"][k]
        print(f"[{idx}/{legs}] {sym} n={len(r['trades'])} klines={len(kl)}", flush=True)
    all_trades.sort(key=lambda t: t.entry_ts)
    return {
        "trades": all_trades,
        "per_symbol": per_symbol,
        "skipped": skipped,
        "errors": errors,
        "symbols": list(symbols),
    }


def print_scan_report(scan: dict, p: BacktestParams, equity_total: float) -> None:
    total = summarize(scan["trades"], equity_total)
    print(f"\n=== universe scan ({len(scan['symbols'])} symbols, equity split) ===")
    print(
        f"costs: fee {p.fee_bps}bps/side, slip {p.slippage_bps}bps/side, "
        f"risk {p.risk_pct}%/leg, stop {p.stop_mult}x / tp {p.tp_mult}x ATR, "
        f"entry {p.entry_mode}{_mode_tag(p)}"
    )
    print(
        f"\ntrades {total['trades']} (W {total['wins']} / L {total['losses']} / flat {total['flats']})"
        f"  win {total['win_rate']}%  PF {total['profit_factor']}  exp {total['expectancy']} USDT/trade"
        f"  t {total['t_stat']}"
    )
    print(
        f"gross {total['gross_usdt']:+.2f}  fee -{total['fee_usdt']:.2f}  slip -{total['slip_usdt']:.2f}"
        f"  funding {total['funding_usdt']:+.2f}  => net {total['net_usdt']:+.2f} USDT"
        f" ({total['return_pct']:+.2f}%)"
    )
    print(f"skipped entries: {scan['skipped']}  | errors: {len(scan['errors'])}")
    for err in scan["errors"][:10]:
        print(f"  ERR {err}")
    rows = sorted(scan["per_symbol"].items(), key=lambda kv: kv[1]["net_usdt"], reverse=True)
    traded = [(s, v) for s, v in rows if v["trades"] > 0]
    print(f"\n--- traded {len(traded)}/{len(rows)} symbols (net) ---")
    for sym, v in traded[:15]:
        short = sym.split("/", 1)[0]
        print(f"{short:>12}: n={v['trades']:>3} win={str(v['win_rate']):>5}% PF={str(v['profit_factor']):>5} net={v['net_usdt']:>+10.2f}")
    if len(traded) > 20:
        print("  ...")
        for sym, v in traded[-5:]:
            short = sym.split("/", 1)[0]
            print(f"{short:>12}: n={v['trades']:>3} win={str(v['win_rate']):>5}% PF={str(v['profit_factor']):>5} net={v['net_usdt']:>+10.2f}")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest the futures v1 strategy on Binance klines.")
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--exclude", default="",
                        help="comma-separated shorts to drop, e.g. XRP,LINK")
    parser.add_argument("--interval", default="1h")
    parser.add_argument("--candles", type=int, default=3000)
    parser.add_argument("--stop-mult", type=float, default=1.5)
    parser.add_argument("--tp-mult", type=float, default=2.5)
    parser.add_argument("--lookback", type=int, default=None)
    parser.add_argument("--fee-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument("--funding-bps-8h", type=float, default=0.0)
    parser.add_argument("--adx-period", type=int, default=14)
    parser.add_argument("--adx-min", type=float, default=0.0)
    parser.add_argument("--entry-mode", default="cross",
                        choices=["cross", "pullback", "breakout", "turtle", "fear",
                                 "session", "funding", "surge"])
    parser.add_argument("--turtle-entry", type=int, default=55)
    parser.add_argument("--turtle-exit", type=int, default=20)
    parser.add_argument("--fear-rsi-long", type=float, default=15.0)
    parser.add_argument("--fear-rsi-short", type=float, default=85.0)
    parser.add_argument("--session-start", type=int, default=12)
    parser.add_argument("--session-end", type=int, default=20)
    parser.add_argument("--funding-thr-bps", type=float, default=5.0)
    parser.add_argument("--max-hold-bars", type=int, default=0)
    parser.add_argument("--surge-roc", type=float, default=2.0)
    parser.add_argument("--surge-rvol", type=float, default=3.0)
    parser.add_argument("--surge-rel", type=float, default=1.5)
    parser.add_argument("--surge-confirm", type=int, default=3)
    parser.add_argument("--surge-cooldown", type=int, default=8)
    parser.add_argument("--surge-hold", type=int, default=8)
    parser.add_argument("--no-btc-gate", action="store_true",
                        help="surge: disable the BTC direction gate (both sides always)")
    parser.add_argument("--macro-events", default="",
                        help="surge: JSON list of macro event times (epoch ms or YYYY-MM-DDTHH:MMZ)")
    parser.add_argument("--macro-blackout-h", type=float, default=1.0)
    parser.add_argument("--universe", type=int, default=0,
                        help="top-N USDT-M perps by 24h volume (0 = use --symbols)")
    parser.add_argument("--risk-pct", type=float, default=1.0)
    parser.add_argument("--max-positions", type=int, default=3)
    parser.add_argument("--equity", type=float, default=10000.0)
    parser.add_argument("--out", default=None, help="trades CSV path, e.g. data/bt_trades.csv")
    parser.add_argument("--refresh", action="store_true", help="ignore cached klines")
    args = parser.parse_args()

    p = BacktestParams(
        stop_mult=args.stop_mult, tp_mult=args.tp_mult,
        lookback=args.lookback, risk_pct=args.risk_pct, max_positions=args.max_positions,
        start_equity=args.equity, fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps, funding_bps_8h=args.funding_bps_8h,
        adx_period=args.adx_period, adx_min=args.adx_min,
        entry_mode=args.entry_mode, turtle_entry_n=args.turtle_entry,
        turtle_exit_n=args.turtle_exit, fear_rsi_long=args.fear_rsi_long,
        fear_rsi_short=args.fear_rsi_short, session_start_h=args.session_start,
        session_end_h=args.session_end, funding_thr_bps=args.funding_thr_bps,
        max_hold_bars=args.max_hold_bars,
        surge_roc_pct=args.surge_roc, surge_rvol_mult=args.surge_rvol,
        surge_rel_pct=args.surge_rel, surge_confirm_bars=args.surge_confirm,
        surge_cooldown_bars=args.surge_cooldown, surge_hold_bars=args.surge_hold,
        btc_gate_on=(not args.no_btc_gate),
        macro_blackout_h=args.macro_blackout_h,
    )
    symbols = select_symbols(args.symbols, args.exclude)
    if not symbols:
        print("no symbols left after --exclude")
        return
    if args.universe > 0:
        symbols = select_universe(args.universe)
        print(f"universe top {args.universe}: {len(symbols)} symbols")
        uni_path = ROOT / "data" / "bt_cache" / (
            f"universe_top{args.universe}_"
            f"{datetime.now(tz=timezone.utc).strftime('%Y%m%d')}.json"
        )
        uni_path.parent.mkdir(parents=True, exist_ok=True)
        uni_path.write_text(json.dumps(symbols), encoding="utf-8")
        print(f"  universe list -> {uni_path}")
        btc_kl = None
        macro_ms: list[int] = []
        if p.entry_mode == "surge":
            macro_ms = load_macro_events(args.macro_events)
            print(f"macro events: {len(macro_ms)} ({args.macro_events or 'off'})")
            print(f"fetch BTC/USDT:USDT {args.interval} x{args.candles} (regime) ...", flush=True)
            btc_kl = fetch_klines("BTC/USDT:USDT", args.interval, args.candles, refresh=args.refresh)
        scan = scan_universe(symbols, p, args.interval, args.candles,
                             args.refresh, args.equity,
                             btc_klines=btc_kl, macro_events_ms=macro_ms)
        print_scan_report(scan, p, args.equity)
        if args.out:
            write_trades_csv(Path(args.out), scan["trades"])
        return
    klines: dict[str, list[dict]] = {}
    for symbol in symbols:
        print(f"fetch {symbol} {args.interval} x{args.candles} ...", flush=True)
        klines[symbol] = fetch_klines(symbol, args.interval, args.candles, refresh=args.refresh)
        print(f"  got {len(klines[symbol])}", flush=True)
    funding: dict[str, list[tuple[int, float]]] | None = None
    if args.entry_mode == "funding":
        funding = {}
        for symbol in symbols:
            print(f"fetch {symbol} funding ...", flush=True)
            funding[symbol] = fetch_funding(symbol, refresh=args.refresh)
            print(f"  got {len(funding[symbol])} records", flush=True)
    btc_kl = None
    macro_ms: list[int] = []
    if p.entry_mode == "surge":
        macro_ms = load_macro_events(args.macro_events)
        print(f"macro events: {len(macro_ms)} ({args.macro_events or 'off'})")
        if not any(s.split("/", 1)[0].upper() == "BTC" for s in symbols):
            print(f"fetch BTC/USDT:USDT {args.interval} x{args.candles} (regime) ...", flush=True)
            btc_kl = fetch_klines("BTC/USDT:USDT", args.interval, args.candles, refresh=args.refresh)
    result = run_backtest(klines, p, funding_by_symbol=funding,
                          btc_klines=btc_kl, macro_events_ms=macro_ms)
    print_report(result, p, args.interval, args.candles)
    if args.out:
        write_trades_csv(Path(args.out), result["trades"])


if __name__ == "__main__":
    main()

