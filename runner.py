"""Poll loop: EMA-cross entries, ATR stop/TP exits, daily-loss halt.

Up to `max_positions` concurrent positions over a fixed symbol universe.
In dry-run mode everything is simulated: no orders reach the exchange,
but exits are still managed virtually so the journal shows what would
have happened.

Runs 24/7 including weekends — never gated by KOSPI hours, weekdays,
or the stock bot. One symbol's failure never blocks the other symbols.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime

from exchange import FuturesClient
from indicators import atr_series, rsi_series
from journal import Journal
from newsfeed import NewsState, classify, extract_tickers, fetch_latest
from newsfeed import fresh as fresh_news
from newsfeed import resolve_symbols
from notifier import Notifier
from patterns import pattern_signal
from risk import daily_halted, position_qty
from strategy import FuturesSignal, generate_signal
from weblink import read_pause, take_command, write_status


TRADING_HOURS = "24/7"


@dataclass
class OpenTrade:
    side: str  # "long" | "short"
    qty: float
    entry: float
    stop: float
    tp: float
    atr: float
    opened_at: float = 0.0  # epoch seconds (time exit)
    max_hold_sec: float = 0.0  # 0 = no time exit


def short_symbol(symbol: str) -> str:
    """BTC/USDT:USDT -> BTC (logs and status lines)."""
    return (symbol.split("/", 1)[0] or symbol).upper()


class FuturesRunner:
    def __init__(self, settings, client=None, journal=None, notifier=None) -> None:
        self.s = settings
        self.client = client or FuturesClient(settings)
        self.journal = journal or Journal(settings.journal_path)
        self.notify = notifier or Notifier.from_settings(settings)
        self.trades: dict[str, OpenTrade] = {}
        self._cooldown_until: dict[str, float] = {}
        self.day: date = date.today()
        self.day_start_equity: float | None = None
        self.halted_notified = False
        self._last_marks: dict[str, float] = {}
        self.news_state = NewsState(self.journal.path.parent / "news_seen.json")
        self._pending_news: dict[str, tuple] = {}
        self._news_status = "news: off"
        self._news_ok = True

    # -- helpers ------------------------------------------------------

    def _ensure_day(self) -> None:
        today = date.today()
        if today != self.day or self.day_start_equity is None:
            self.day = today
            self.halted_notified = False
            if self.s.dry_run:
                # Paper mode needs no exchange auth (futures testnet is dead).
                self.day_start_equity = self.s.dry_start_equity
            else:
                try:
                    self.day_start_equity = self.client.equity_usdt()
                except Exception:
                    if self.day_start_equity is None:
                        self.day_start_equity = 0.0

    def _live_position(self, symbol: str):
        if self.s.dry_run:
            trade = self.trades.get(symbol)
            if trade is None:
                return None
            return {"side": trade.side, "contracts": trade.qty, "entry_price": trade.entry}
        try:
            return self.client.get_position(symbol)
        except Exception as exc:
            return {"error": str(exc)}

    def _refresh_news(self) -> None:
        """Poll announcements into _pending_news. Never raises."""
        s = self.s
        if s.signal_mode != "chartnews" or not s.news_enabled:
            self._news_status = "news: off"
            return
        try:
            items = fetch_latest()
        except Exception as exc:
            if self._news_ok:
                self._news_ok = False
                self.journal.log("warn", detail=f"news feed failed: {exc}"[:200])
            self._news_status = "news: feed error"
            return
        self._news_ok = True
        now = int(time.time() * 1000)
        max_age_ms = s.news_max_age_min * 60_000
        for sym in list(self._pending_news):
            _, _, nid, nts = self._pending_news[sym]
            if now - nts > max_age_ms:
                self.news_state.mark(nid, nts)
                del self._pending_news[sym]
        n_fresh = 0
        for it in fresh_news(items, self.news_state, s.news_max_age_min, now):
            n_fresh += 1
            cat, side = classify(it["title"], trade_listing=s.news_trade_listing)
            tickers = extract_tickers(it["title"])
            matched = resolve_symbols(tickers, s.symbols) if side else []
            if side is None or not matched:
                self.news_state.mark(it["id"], it["ts"])
                if side is not None and tickers and not matched:
                    self.journal.log("watch", detail=f"news [{cat}] {','.join(tickers)} outside universe: {it['title']}"[:200])
                continue
            reason = f"news {side}: [{cat}] {it['title']}"[:160]
            for sym in matched:
                self._pending_news[sym] = (side, reason, it["id"], it["ts"])
        self._news_status = f"news: ok ({n_fresh} fresh, {len(self._pending_news)} pending)"

    def _consume_news(self, symbol: str) -> None:
        pend = self._pending_news.pop(symbol, None)
        if pend is not None:
            self.news_state.mark(pend[2], pend[3])

    def _signal(self, symbol: str) -> FuturesSignal | None:
        if self.s.signal_mode == "chartnews":
            return self._signal_chartnews(symbol)
        klines = self.client.klines(symbol, limit=self.s.ema_slow + 10)
        closes = [k["close"] for k in klines]
        highs = [k["high"] for k in klines]
        lows = [k["low"] for k in klines]
        return generate_signal(
            closes,
            highs,
            lows,
            ema_fast=self.s.ema_fast,
            ema_slow=self.s.ema_slow,
            rsi_period=self.s.rsi_period,
            atr_period=self.s.atr_period,
            stop_mult=self.s.stop_atr_mult,
            tp_mult=self.s.tp_atr_mult,
        )

    def _signal_chartnews(self, symbol: str) -> FuturesSignal | None:
        s = self.s
        limit = max(s.pattern_box_n, s.pattern_pivot_n, s.rsi_period, s.atr_period) + 25
        klines = self.client.klines(symbol, limit=limit)
        closes = [k["close"] for k in klines]
        highs = [k["high"] for k in klines]
        lows = [k["low"] for k in klines]
        opens = [k["open"] for k in klines]
        volumes = [k["volume"] for k in klines]
        pend = self._pending_news.get(symbol)
        if pend is not None:
            side, reason, _, _ = pend
            need = max(s.rsi_period, s.atr_period) + 2
            if len(closes) < need:
                return None
            atr = atr_series(highs[-need:], lows[-need:], closes[-need:], s.atr_period)[-1]
            rsi = rsi_series(closes[-need:], s.rsi_period)[-1]
            if atr is None or atr <= 0 or rsi is None:
                return None
            return FuturesSignal(side, float(closes[-1]), atr, rsi,
                                 atr * s.stop_atr_mult, atr * s.tp_atr_mult, reason)
        return pattern_signal(
            closes, highs, lows, opens, volumes,
            box_n=s.pattern_box_n, pivot_n=s.pattern_pivot_n,
            rvol_min=s.pattern_rvol_min,
            bounce_rvol_min=s.pattern_bounce_rvol_min,
            rsi_period=s.rsi_period, atr_period=s.atr_period,
            stop_mult=s.stop_atr_mult, tp_mult=s.tp_atr_mult,
            adx_min=s.chop_adx_min,
        )

    def _today_opens(self) -> int:
        """New entries logged today in the current mode (dry/live)."""
        try:
            events = self.journal.read_all()
        except Exception:
            return 0
        count = 0
        for e in events:
            if e.get("event") != "open":
                continue
            if bool(e.get("dry_run")) != bool(self.s.dry_run):
                continue
            try:
                if datetime.fromisoformat(str(e.get("ts"))).date() != self.day:
                    continue
            except ValueError:
                continue
            count += 1
        return count

    def _data_dir(self):
        return self.journal.path.parent

    def _paused(self) -> bool:
        try:
            return read_pause(self._data_dir())
        except Exception:
            return False

    def _poll_command(self) -> str | None:
        """Execute a one-shot web command (flatten). None = nothing pending."""
        try:
            cmd = take_command(self._data_dir())
        except Exception:
            return None
        if not cmd:
            return None
        if not self.trades:
            self.journal.log("cmd", action="flatten", result="no-position")
            return "cmd: flatten (no position)"
        closed = []
        for symbol in list(self.trades):
            try:
                price = self.client.mark_price(symbol)
            except Exception as exc:
                return f"cmd: flatten failed ({exc})"
            closed.append(self._close_now(symbol, price, "manual-flatten"))
        self.journal.log("cmd", action="flatten", result=f"closed {len(closed)}")
        return "cmd: " + "; ".join(closed)

    def _open_unrealized(self) -> float:
        """Total floating P&L of tracked positions. Never raises (0.0 fallback).

        Dry-run refreshes marks from the public ticker (and caches them for
        the status snapshot); live mode reads the exchange position feed.
        """
        total = 0.0
        for symbol, trade in self.trades.items():
            try:
                if self.s.dry_run:
                    try:
                        mark = self.client.mark_price(symbol)
                    except Exception:
                        mark = self._last_marks.get(symbol)
                    if mark is None:
                        continue
                    self._last_marks[symbol] = mark
                    upnl = (mark - trade.entry) * trade.qty
                    if trade.side == "short":
                        upnl = -upnl
                    total += upnl
                else:
                    live = self.client.get_position(symbol)
                    if not live or live.get("unrealized_pnl") is None:
                        continue
                    total += float(live["unrealized_pnl"])
            except Exception:
                continue
        return total

    def _halt_check(self) -> tuple[bool, float, float]:
        """Equity-based daily-stop check: (halted, realized, unrealized)."""
        realized = self.journal.realized_today(self.day, include_dry_run=self.s.dry_run)
        unrealized = self._open_unrealized() if self.trades else 0.0
        if not self.day_start_equity:
            return False, realized, unrealized
        return (
            daily_halted(
                realized_today_usdt=realized,
                unrealized_usdt=unrealized,
                day_start_equity=self.day_start_equity,
                stop_pct=self.s.daily_loss_stop_pct,
            ),
            realized,
            unrealized,
        )

    def _write_status(self, result: str, error: str | None) -> None:
        """Best-effort snapshot for the web dashboard. Never raises."""
        s = self.s
        try:
            paused = read_pause(self._data_dir())
        except Exception:
            paused = False
        if s.dry_run:
            equity = s.dry_start_equity
        else:
            try:
                equity = self.client.equity_usdt()
            except Exception:
                equity = None
        positions = []
        for symbol, trade in self.trades.items():
            if s.dry_run:
                mark = self._last_marks.get(symbol)
                upnl = None
                if mark:
                    upnl = (mark - trade.entry) * trade.qty
                    if trade.side == "short":
                        upnl = -upnl
                positions.append(
                    {
                        "symbol": symbol,
                        "side": trade.side,
                        "contracts": trade.qty,
                        "entry_price": trade.entry,
                        "mark_price": mark,
                        "unrealized_pnl": round(upnl, 4) if upnl is not None else None,
                        "stop": trade.stop,
                        "tp": trade.tp,
                    }
                )
            else:
                try:
                    live = self.client.get_position(symbol)
                except Exception:
                    live = None
                if live:
                    positions.append(
                        {
                            "symbol": symbol,
                            "side": live.get("side"),
                            "contracts": live.get("contracts"),
                            "entry_price": live.get("entry_price"),
                            "mark_price": live.get("mark_price"),
                            "unrealized_pnl": live.get("unrealized_pnl"),
                            "stop": trade.stop,
                            "tp": trade.tp,
                        }
                    )
        try:
            realized = round(self.journal.realized_today(self.day, include_dry_run=s.dry_run), 4)
        except Exception:
            realized = None
        try:
            halted = self._halt_check()[0]
        except Exception:
            halted = False
        payload = {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "mode": "dry-run" if s.dry_run else ("testnet" if s.testnet else "live"),
            "signal_mode": s.signal_mode,
            "news": self._news_status,
            "news_pending": len(self._pending_news),
            "trading_hours": TRADING_HOURS,
            "symbol": s.primary_symbol,
            "symbols": list(s.symbols),
            "max_positions": s.max_positions,
            "timeframe": s.timeframe,
            "leverage": s.leverage,
            "dry_run": s.dry_run,
            "testnet": s.testnet,
            "paused": paused,
            "halted": halted,
            "equity_usdt": equity,
            "position": positions[0] if positions else None,
            "positions": positions,
            "realized_today_usdt": realized,
            "last_result": result,
            "error": error,
        }
        try:
            write_status(self._data_dir(), payload)
        except Exception:
            pass

    def _close_now(self, symbol: str, price: float, reason: str) -> str:
        trade = self.trades.pop(symbol)
        if trade.side == "long":
            pnl = (price - trade.entry) * trade.qty
        else:
            pnl = (trade.entry - price) * trade.qty
        notional = (trade.entry + price) * trade.qty
        fee = notional * self.s.taker_fee_bps / 10000.0 if self.s.taker_fee_bps > 0 else 0.0
        slip = notional * self.s.slippage_bps / 10000.0 if (self.s.dry_run and self.s.slippage_bps > 0) else 0.0
        net = pnl - fee - slip
        if self.s.dry_run:
            self.journal.log(
                "close", dry_run=True, symbol=symbol, side=trade.side, qty=trade.qty,
                entry=trade.entry, exit=price, pnl_usdt=round(pnl, 4),
                fee_usdt=round(fee, 4), slip_usdt=round(slip, 4),
                net_pnl_usdt=round(net, 4), reason=reason,
            )
        else:
            try:
                self.client.cancel_orders(symbol)
            except Exception:
                pass
            self.client.market_close(symbol, trade.side, trade.qty)
            self.journal.log(
                "close", symbol=symbol, side=trade.side, qty=trade.qty,
                entry=trade.entry, exit=price, pnl_usdt=round(pnl, 4),
                fee_usdt=round(fee, 4), net_pnl_usdt=round(net, 4), reason=reason,
            )
        if self.s.exit_cooldown_min > 0 and (
            reason == "stop" or (reason == "flip" and not self.s.flip_enabled)
        ):
            self._cooldown_until[symbol] = time.time() + self.s.exit_cooldown_min * 60.0
        tag = short_symbol(symbol)
        self.notify.send(f"[futures] close {tag} {trade.side} {reason} {pnl:+.2f} USDT")
        return f"closed {tag} {trade.side} ({reason}) {pnl:+.2f} USDT"

    # -- main step ----------------------------------------------------

    def step(self) -> str:
        """One poll cycle. Records a status snapshot for the web dashboard."""
        try:
            result = self._step()
        except Exception as exc:
            self._write_status(f"error: {exc}", error=str(exc)[:300])
            raise
        self._write_status(result, error=None)
        return result

    def _step(self) -> str:
        s = self.s
        self._ensure_day()
        self._refresh_news()

        cmd_result = self._poll_command()
        if cmd_result is not None:
            return cmd_result

        halted, realized, unrealized = self._halt_check()
        if halted:
            if not self.halted_notified:
                self.halted_notified = True
                self.journal.log(
                    "halt",
                    realized_usdt=round(realized, 4),
                    unrealized_usdt=round(unrealized, 4),
                    day_start_equity=self.day_start_equity,
                    stop_pct=s.daily_loss_stop_pct,
                )
                self.notify.send("[futures] daily loss stop hit, no new entries today")
            if self.trades:
                outs = []
                for symbol in list(self.trades):
                    price = self.client.mark_price(symbol)
                    outs.append(self._close_now(symbol, price, "daily-halt"))
                return "; ".join(outs) + " [HALTED]"
            return "halted: daily loss stop"

        paused = self._paused()
        # 24/7: isolate per-symbol failures so one bad market (delisted
        # symbol, thin weekend book, network blip) never blocks the rest.
        # If every symbol failed, re-raise the first error so a totally
        # failed cycle still propagates (step() records error status).
        results = []
        errors = []
        for symbol in s.symbols:
            try:
                results.append(self._step_symbol(symbol, paused=paused))
            except Exception as exc:
                errors.append(exc)
                results.append(f"{short_symbol(symbol)}: wait: {exc}")
        if errors and len(errors) == len(results):
            raise errors[0]
        return "; ".join(results)

    def _step_symbol(self, symbol: str, *, paused: bool) -> str:
        s = self.s
        tag = short_symbol(symbol)
        pos = self._live_position(symbol)
        if isinstance(pos, dict) and "error" in pos:
            return f"{tag}: wait: {pos['error']}"

        try:
            sig = self._signal(symbol)
        except Exception as exc:
            return f"{tag}: wait: signal failed: {exc}"
        if sig is None:
            return f"{tag}: wait: insufficient candles"
        try:
            price = self.client.mark_price(symbol)
        except Exception as exc:
            return f"{tag}: wait: price failed: {exc}"
        self._last_marks[symbol] = price

        trade = self.trades.get(symbol)
        # Adopt an exchange position we did not open (e.g. after restart).
        if pos is not None and trade is None and not s.dry_run:
            side = pos.get("side")
            if side not in ("long", "short"):
                return f"{tag}: wait: unknown position side"
            entry = float(pos.get("entry_price") or price)
            if side == "long":
                stop, tp = entry - sig.stop_dist, entry + sig.tp_dist
            else:
                stop, tp = entry + sig.stop_dist, entry - sig.tp_dist
            self.trades[symbol] = OpenTrade(side, float(pos["contracts"]), entry, stop, tp, sig.atr,
                                                opened_at=time.time(), max_hold_sec=s.time_exit_min * 60)
            self.journal.log("adopt", symbol=symbol, side=side, qty=self.trades[symbol].qty, entry=entry)
            return f"{tag}: adopted {side} @ {entry}"

        # Position vanished on the exchange (e.g. disaster stop filled).
        if pos is None and trade is not None and not s.dry_run:
            self.trades.pop(symbol)
            self.journal.log("close", symbol=symbol, side=trade.side, qty=trade.qty, entry=trade.entry, exit=price, reason="external")
            self.notify.send(f"[futures] position gone on exchange ({tag} {trade.side}), tracking cleared")
            return f"{tag}: externally closed"

        if trade is not None:
            return f"{tag}: " + self._manage(symbol, trade, price, sig)
        if paused:
            return f"{tag}: paused: no new entries"
        if len(self.trades) >= max(1, int(s.max_positions)):
            return f"{tag}: max positions ({len(self.trades)}/{s.max_positions})"
        cap = int(s.max_trades_per_day)
        if cap > 0:
            opens = self._today_opens()
            if opens >= cap:
                return f"{tag}: daily cap ({opens}/{cap})"
        if time.time() < self._cooldown_until.get(symbol, 0.0):
            return f"{tag}: cooling down after exit"
        if sig.side == "flat":
            return f"{tag}: flat: {sig.reason}"
        same_side = sum(1 for t in self.trades.values() if t.side == sig.side)
        same_cap = max(1, int(s.max_same_side))
        if same_side >= same_cap:
            return f"{tag}: max {sig.side} positions ({same_side}/{s.max_same_side})"
        return f"{tag}: " + self._enter(symbol, price, sig)

    def _manage(self, symbol: str, trade: OpenTrade, price: float, sig: FuturesSignal) -> str:
        if trade.max_hold_sec > 0 and time.time() - trade.opened_at >= trade.max_hold_sec:
            return self._close_now(symbol, price, "time")
        if trade.side == "long":
            if price <= trade.stop:
                return self._close_now(symbol, price, "stop")
            if price >= trade.tp:
                return self._close_now(symbol, price, "take-profit")
            if sig.side == "short":
                closed = self._close_now(symbol, price, "flip")
                return closed + (" (short next cycle)" if self.s.flip_enabled else " (no auto re-entry)")
            return f"holding long {trade.qty} @ {trade.entry} (stop {trade.stop:.1f} / tp {trade.tp:.1f})"
        if price >= trade.stop:
            return self._close_now(symbol, price, "stop")
        if price <= trade.tp:
            return self._close_now(symbol, price, "take-profit")
        if sig.side == "long":
            closed = self._close_now(symbol, price, "flip")
            return closed + (" (long next cycle)" if self.s.flip_enabled else " (no auto re-entry)")
        return f"holding short {trade.qty} @ {trade.entry} (stop {trade.stop:.1f} / tp {trade.tp:.1f})"

    def _enter(self, symbol: str, price: float, sig: FuturesSignal) -> str:
        s = self.s
        if s.dry_run:
            equity = s.dry_start_equity
        else:
            equity = self.client.equity_usdt()
        qty = position_qty(
            equity_usdt=equity,
            risk_pct=s.risk_pct,
            stop_dist=sig.stop_dist,
            mark_price=price,
            leverage=s.leverage,
        )
        try:
            qty = self.client.round_qty(symbol, qty)
        except Exception:
            pass
        if qty <= 0:
            return "skip: position size rounds to zero"
        if not s.dry_run:
            get_min = getattr(self.client, "min_notional", None)
            min_notional = get_min(symbol) if callable(get_min) else 0.0
            notional = qty * price
            if min_notional and notional < min_notional:
                detail = (
                    f"skip: notional {notional:.2f} USDT < min {min_notional:.2f} "
                    f"(equity {equity:.2f} USDT, add funds or raise RISK_PCT)"
                )
                self.journal.log("warn", symbol=symbol, detail=detail)
                return detail
        if sig.side == "long":
            stop, tp = price - sig.stop_dist, price + sig.tp_dist
        else:
            stop, tp = price + sig.stop_dist, price - sig.tp_dist
        tag = short_symbol(symbol)
        if s.dry_run:
            self.trades[symbol] = OpenTrade(sig.side, qty, price, stop, tp, sig.atr,
                                            opened_at=time.time(), max_hold_sec=s.time_exit_min * 60)
            self._consume_news(symbol)
            self.journal.log(
                "open", dry_run=True, symbol=symbol, side=sig.side, qty=qty, entry=price,
                stop=stop, tp=tp, reason=sig.reason,
            )
            return f"dry-open {sig.side} {qty} @ {price} ({sig.reason})"
        self.client.market_entry(symbol, sig.side, qty)
        try:
            disaster = price - sig.atr * s.disaster_atr_mult if sig.side == "long" else price + sig.atr * s.disaster_atr_mult
            self.client.place_disaster_stop(symbol, sig.side, qty, disaster)
        except Exception as exc:
            self.journal.log("warn", symbol=symbol, detail=f"disaster stop failed: {exc}")
        self.trades[symbol] = OpenTrade(sig.side, qty, price, stop, tp, sig.atr,
                                        opened_at=time.time(), max_hold_sec=s.time_exit_min * 60)
        self._consume_news(symbol)
        self.journal.log(
            "open", symbol=symbol, side=sig.side, qty=qty, entry=price,
            stop=stop, tp=tp, reason=sig.reason,
        )
        self.notify.send(f"[futures] open {tag} {sig.side} {qty} @ {price} ({sig.reason})")
        return f"opened {sig.side} {qty} @ {price} ({sig.reason})"

    # -- loop ----------------------------------------------------------

    def run_forever(self) -> None:
        s = self.s
        if not s.dry_run:
            for symbol in s.symbols:
                try:
                    self.client.setup_margin(symbol)
                except Exception:
                    pass
        mode = "DRY-RUN" if s.dry_run else ("TESTNET" if s.testnet else "LIVE")
        universe = ", ".join(short_symbol(sym) for sym in s.symbols)
        print(f"futures bot start [{mode}/{s.signal_mode}] {universe} {s.timeframe} x{s.leverage} (Ctrl+C to stop)")
        sent = self.notify.send(f"[futures] bot start [{mode}/{s.signal_mode}] {universe} {s.timeframe} x{s.leverage}")
        if not sent and self.notify.enabled:
            print("telegram start message failed (check TELEGRAM_* in .env)", flush=True)
            self.journal.log("warn", detail="telegram start message failed (check TELEGRAM_* in .env)")
        try:
            while True:
                try:
                    print(f"[{date.today().isoformat()}] {self.step()}", flush=True)
                except KeyboardInterrupt:
                    raise
                except Exception as exc:  # never let one bad cycle kill the loop
                    print(f"cycle error: {exc}", flush=True)
                    self.journal.log("error", detail=str(exc)[:300])
                time.sleep(s.poll_sec)
        except KeyboardInterrupt:
            print("bot stopped")
