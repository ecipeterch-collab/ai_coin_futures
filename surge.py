"""Surge-scan entries with BTC regime + rotation stages (backtest-only).

Research mode, not live: entries need a volume-confirmed price surge
followed by a pullback confirmation. BTC acts as the market gate:

* direction gate — BTC fast/slow EMA alignment allows longs only,
  shorts only, or both (deadband = chop);
* dump block — BTC down hard over 4 bars blocks new longs everywhere
  (BTC falls -> alts fall);
* BTC-lead boost — BTC strong while majors lag: alt triggers need a
  higher bar (money still sits in BTC);
* late-stage brake — too many coins already up: half risk + fast exit;
* panic halt — BTC single-bar crash blocks new longs briefly (shorts stay
  allowed: dumps drag alts down).

No third-party dependencies. All helpers are pure functions.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from indicators import atr_series, ema_series


@dataclass(frozen=True)
class SurgeParams:
    roc_pct: float = 2.0  # 1-bar trigger move (%)
    rvol_n: int = 20  # quote-volume lookback for the spike multiple
    rvol_mult: float = 3.0  # trigger bar qvol vs prior-n mean
    atr_mult: float = 1.5  # |close change| vs ATR(atr_period)
    atr_period: int = 14
    rel_pct: float = 1.5  # trigger ROC minus BTC ROC (% points)
    confirm_bars: int = 3  # pullback window after the trigger bar
    pullback_ema: int = 9  # dip must hold this EMA, then close back up
    cooldown_bars: int = 8  # same-side re-entry block after an exit
    grow_mult: float = 1.5  # ... unless the new trigger is this much bigger
    max_flips_day: int = 2  # opposite-side re-entries per symbol per UTC day
    hold_bars: int = 8  # time exit (bars)
    late_hold_bars: int = 4
    late_risk_mult: float = 0.5
    breadth_pct: float = 30.0  # % of coins up -> late stage
    breadth_roc_pct: float = 3.0  # ... over breadth_bars
    breadth_bars: int = 4
    alt_boost: float = 1.25  # alt trigger threshold x this while BTC leads
    btc_ema_fast: int = 80  # ~= 1h EMA20 on a 15m grid
    btc_ema_slow: int = 240  # ~= 1h EMA60 on a 15m grid
    btc_gate_deadband_pct: float = 0.05  # inside -> chop -> both sides
    btc_panic_pct: float = 1.5  # 1-bar BTC drop blocking new longs (%)
    btc_panic_bars: int = 2
    btc_dump_roc_pct: float = 3.0  # 4-bar BTC drop blocking longs (%)
    btc_roc_bars: int = 4
    btc_lead_roc_pct: float = 2.0  # BTC strong ...
    btc_lead_lag_pct: float = 1.0  # ... while majors lag by this much

    @property
    def window(self) -> int:
        """Trailing bars an entry check needs (trigger + confirm room)."""
        need = max(self.rvol_n + 1, self.atr_period + 1, self.pullback_ema, 2)
        return need + self.confirm_bars + 1


MAJORS = ("ETH", "SOL", "BNB", "XRP", "DOGE")


def is_major(symbol: str) -> bool:
    """BTC majors (rotation leaders) by base asset name."""
    return symbol.split("/", 1)[0].upper() in MAJORS or symbol.split("/", 1)[0].upper() == "BTC"


def bar_roc(closes: list[float], n: int = 1) -> float | None:
    """Percent change of the last close vs n bars back. None when short."""
    if n <= 0 or len(closes) <= n:
        return None
    prev = float(closes[-1 - n])
    if prev == 0:
        return None
    return (float(closes[-1]) / prev - 1.0) * 100.0


def rvol(qvols: list[float], n: int = 20) -> float | None:
    """Last bar quote volume vs the prior-n mean. None when short."""
    if n <= 0 or len(qvols) <= n:
        return None
    base = qvols[-n - 1 : -1]
    mean = sum(float(v) for v in base) / len(base)
    if mean <= 0:
        return None
    return float(qvols[-1]) / mean


@dataclass(frozen=True)
class SurgeTrigger:
    side: str  # "long" | "short"
    roc: float  # trigger-bar ROC (%)
    rvol: float
    rel: float  # ROC minus BTC ROC (% points)


def surge_trigger(
    closes: list[float],
    highs: list[float],
    lows: list[float],
    qvols: list[float],
    btc_closes: list[float],
    p: SurgeParams,
    *,
    roc_mult: float = 1.0,
) -> SurgeTrigger | None:
    """Raw surge at the last bar (entry needs pullback confirmation too).

    All series end at the same bar. Long needs: ROC >= thr, RVOL >= mult,
    |move| >= ATR x mult, and ROC ahead of BTC by rel_pct. Mirror for short.
    """
    need = max(p.atr_period + 1, p.rvol_n + 1, 2)
    if len(closes) < need or len(qvols) < need or len(btc_closes) < 2:
        return None
    if len(highs) < need or len(lows) < need:
        return None
    roc = bar_roc(closes, 1)
    btc_roc = bar_roc(btc_closes, 1)
    rv = rvol(qvols, p.rvol_n)
    atr = atr_series(highs[-need:], lows[-need:], closes[-need:], p.atr_period)[-1]
    if roc is None or btc_roc is None or rv is None or atr is None or atr <= 0:
        return None
    move = abs(float(closes[-1]) - float(closes[-2]))
    if move < atr * p.atr_mult:
        return None
    if rv < p.rvol_mult:
        return None
    rel = roc - btc_roc
    thr = p.roc_pct * roc_mult
    if roc >= thr and rel >= p.rel_pct:
        return SurgeTrigger("long", roc, rv, rel)
    if roc <= -thr and rel <= -p.rel_pct:
        return SurgeTrigger("short", roc, rv, rel)
    return None


@dataclass(frozen=True)
class SurgeEntry:
    side: str
    stop_dist: float
    tp_dist: float
    reason: str
    trig_roc: float  # trigger-bar ROC (for the grow-through cooldown rule)


def surge_entry_at(
    closes: list[float],
    highs: list[float],
    lows: list[float],
    opens: list[float],
    qvols: list[float],
    btc_closes: list[float],
    p: SurgeParams,
    *,
    stop_mult: float,
    tp_mult: float,
    roc_mult: float = 1.0,
) -> SurgeEntry | None:
    """Pullback-confirmed entry at the last bar, or None.

    Scans the last `confirm_bars` bars for a fresh trigger, then demands:
    no close below the pullback EMA since the trigger (setup dead),
    and the current bar touched the EMA but closed back above it
    (below/above mirrored for shorts). Stateless: history in, entry out.
    """
    n = len(closes)
    if n < 2 or len(btc_closes) != n:
        return None
    ema = ema_series(closes, p.pullback_ema)
    if ema[-1] is None:
        return None
    for age in range(1, p.confirm_bars + 1):
        j = n - 1 - age  # trigger bar candidate
        if j < 1:
            break
        trig = surge_trigger(
            closes[: j + 1], highs[: j + 1], lows[: j + 1],
            qvols[: j + 1], btc_closes[: j + 1], p, roc_mult=roc_mult,
        )
        if trig is None:
            continue
        if any(e is None for e in ema[j + 1 :]):
            return None  # same for every older j: EMA not ready yet
        if trig.side == "long":
            if any(float(closes[k]) < float(ema[k]) for k in range(j + 1, n - 1)):
                continue  # lost the EMA mid-setup: dead, try an older trigger
            touched = float(lows[-1]) <= float(ema[-1])
            held = float(closes[-1]) > float(ema[-1])
            up = float(closes[-1]) > float(opens[-1])
            if touched and held and up:
                return _entry(trig, closes, highs, lows, p, stop_mult, tp_mult, age)
        else:
            if any(float(closes[k]) > float(ema[k]) for k in range(j + 1, n - 1)):
                continue
            touched = float(highs[-1]) >= float(ema[-1])
            held = float(closes[-1]) < float(ema[-1])
            down = float(closes[-1]) < float(opens[-1])
            if touched and held and down:
                return _entry(trig, closes, highs, lows, p, stop_mult, tp_mult, age)
    return None


def _entry(trig, closes, highs, lows, p, stop_mult, tp_mult, age) -> SurgeEntry | None:
    need = max(p.atr_period + 1, 2)
    atr = atr_series(highs[-need:], lows[-need:], closes[-need:], p.atr_period)[-1]
    if atr is None or atr <= 0:
        return None
    return SurgeEntry(
        trig.side, atr * stop_mult, atr * tp_mult,
        f"surge {trig.side}, roc {trig.roc:+.2f}% rvol {trig.rvol:.1f}x "
        f"rel {trig.rel:+.2f}pp confirm {age}bar",
        trig.roc,
    )


def direction_from_emas(
    fast_val: float | None, slow_val: float | None, deadband_pct: float
) -> str:
    """"long_only" | "short_only" | "both" from one pair of EMA values."""
    if fast_val is None or slow_val is None or slow_val == 0:
        return "both"
    gap_pct = abs(fast_val - slow_val) / abs(slow_val) * 100.0
    if gap_pct < deadband_pct:
        return "both"
    return "long_only" if fast_val > slow_val else "short_only"


def btc_direction(
    btc_closes: list[float],
    *,
    fast: int = 80,
    slow: int = 240,
    deadband_pct: float = 0.05,
) -> str:
    """"long_only" | "short_only" | "both" from BTC EMA alignment.

    Fail-open ("both") until both EMAs exist: no gate during warmup.
    """
    ema_f = ema_series(btc_closes, fast)
    ema_s = ema_series(btc_closes, slow)
    if not ema_f or not ema_s:
        return "both"
    return direction_from_emas(ema_f[-1], ema_s[-1], deadband_pct)


def btc_panic_fired(btc_closes: list[float], p: SurgeParams) -> bool:
    """True on a single-bar BTC crash bar (loop holds entries briefly)."""
    roc = bar_roc(btc_closes, 1)
    return roc is not None and roc <= -p.btc_panic_pct


@dataclass(frozen=True)
class MarketStage:
    name: str  # "dump" | "btc_lead" | "late" | "normal"
    block_longs: bool
    risk_mult: float
    hold_bars: int
    alt_roc_mult: float


def market_stage(
    btc_closes: list[float],
    p: SurgeParams,
    *,
    majors_roc: list[float] | None = None,
    breadth: float | None = None,
) -> MarketStage:
    """Rotation stage from BTC + (when available) majors and breadth.

    * dump: BTC down hard -> block longs everywhere (alts follow BTC down).
    * btc_lead: BTC strong, majors lagging -> alts need a higher trigger bar.
    * late: breadth already hot -> half risk + fast exit.
    Stages combine: dump can coincide with late (blocked longs + small shorts).
    """
    btc_roc = bar_roc(btc_closes, p.btc_roc_bars)
    block_longs = btc_roc is not None and btc_roc <= -p.btc_dump_roc_pct
    alt_mult = 1.0
    name = "dump" if block_longs else "normal"
    if (
        btc_roc is not None
        and btc_roc >= p.btc_lead_roc_pct
        and majors_roc
    ):
        med = sorted(majors_roc)[len(majors_roc) // 2]
        if med < btc_roc - p.btc_lead_lag_pct:
            alt_mult = p.alt_boost
            if not block_longs:
                name = "btc_lead"
    risk_mult = 1.0
    hold_bars = p.hold_bars
    if breadth is not None and breadth >= p.breadth_pct:
        risk_mult = p.late_risk_mult
        hold_bars = p.late_hold_bars
        if not block_longs:
            name = "late"
    return MarketStage(name, block_longs, risk_mult, hold_bars, alt_mult)


def in_macro_blackout(ts_ms: int, events_ms: list[int], blackout_h: float) -> bool:
    """True when a macro event (FOMC/CPI/...) is within +-blackout_h."""
    if blackout_h <= 0 or not events_ms:
        return False
    window_ms = blackout_h * 3_600_000
    return any(abs(ts_ms - ev) <= window_ms for ev in events_ms)


def load_macro_events(path: str | Path | None) -> list[int]:
    """Load macro event times: JSON list of epoch-ms or "YYYY-MM-DDTHH:MMZ".

    Missing path / missing file / empty list = gate off (no error).
    """
    if not path:
        return []
    fp = Path(path)
    if not fp.exists():
        return []
    raw = json.loads(fp.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"macro events must be a JSON list: {fp}")
    out: list[int] = []
    for item in raw:
        if isinstance(item, (int, float)):
            out.append(int(item))
            continue
        if isinstance(item, str):
            text = item.strip().removesuffix("Z").replace("Z", "")
            try:
                dt = datetime.fromisoformat(text)
            except ValueError:
                raise ValueError(f"bad macro event {item!r} (want epoch ms or YYYY-MM-DDTHH:MMZ)") from None
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            out.append(int(dt.timestamp() * 1000))
            continue
        raise ValueError(f"bad macro event {item!r} (want epoch ms or YYYY-MM-DDTHH:MMZ)")
    return sorted(out)
