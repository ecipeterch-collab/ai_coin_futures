# AI Coin Futures — Binance USDT-M bot (testnet-first)

Binance USDT perpetual futures bot. Trend-following entries (EMA cross + RSI
filter), ATR stop / take-profit exits, one position at a time.

## Safety order (read first)

1. Start with `DRY_RUN=true`: no orders reach the exchange, exits are
   simulated so the journal shows what would have happened.
2. Then `DRY_RUN=false` on `TESTNET=true`: real orders with fake money.
3. Real money only after testnet proves out. Futures + leverage can liquidate.

Every live entry also places an exchange-side disaster stop-market so a dead
bot still has protection. The loop additionally halts new entries for the day
after -3% realized loss (default).

Dry-run reads live public market data and needs no API keys. (The legacy
futures testnet was migrated to Binance demo trading, so paper mode no longer
touches testnet hosts.)

## Setup

```powershell
cd C:\Muse\ai_coin_futures
pip install -r requirements.txt
copy .env.example .env
# DRY_RUN=true 그대로 두면 키 없이 모의 가동 (선물 테스트넷은 바이낸스/ccxt가 폐지함)
```

## Commands

```powershell
python main.py price                       # no keys needed
python main.py klines --limit 5            # no keys needed
python main.py signal --symbol XRP/USDT:USDT  # no keys needed
python main.py balance                     # keys needed, all symbols
python main.py run                         # no keys in DRY_RUN=true (live public data)
python main.py close                       # keys needed: cancel all + flatten all
python -m pytest tests/ -q                 # unit tests (no network, no keys)
```

## Backtest (v1 strategy on Binance 1h klines)

```powershell
python backtest.py --candles 3000
python backtest.py --candles 5000 --funding-bps-8h 1 --out data\bt_trades.csv
python backtest.py --candles 3000 --stop-mult 2 --tp-mult 3.5
python backtest.py --candles 8000 --stop-mult 2 --tp-mult 3.5 --exclude XRP,LINK --adx-min 25
python backtest.py --entry-mode turtle --interval 4h --candles 2000 --stop-mult 2 --tp-mult 3.5
python backtest.py --entry-mode fear --candles 8000 --stop-mult 1 --tp-mult 1 --max-hold-bars 24
python backtest.py --entry-mode session --candles 8000 --stop-mult 2 --tp-mult 3.5
python backtest.py --entry-mode funding --candles 8000 --stop-mult 2 --tp-mult 3.5 --max-hold-bars 72
python backtest.py --entry-mode funding --candles 8000 --stop-mult 2 --tp-mult 3.5 --max-hold-bars 72 --universe 150
python backtest.py --entry-mode surge --interval 15m --candles 8000 --stop-mult 1 --tp-mult 2 --risk-pct 0.5
python backtest.py --entry-mode surge --interval 15m --candles 8000 --stop-mult 1 --tp-mult 2 --risk-pct 0.5 --universe 100
```

No API keys needed (public futures klines, cached under `data/bt_cache/`).
Same signal/sizing code as live, taker fees (5bps/side) + slippage (2bps/side)
on every trade, stop-first on ambiguous candles, daily -3% halt reproduced.
Funding is excluded by default — pass `--funding-bps-8h 1` to include a flat
estimate. Report shows win rate, profit factor, expectancy, max drawdown and
per-symbol stats. `--adx-min 25` gates entries on Wilder ADX trend strength
(exits never gated; 0 = disabled, the live behavior).
`--entry-mode pullback` buys dips in a trend (EMA aligned + RSI faded)
instead of crosses — research only, the live bot does cross.
`--entry-mode breakout` buys 20-bar highs / shorts 20-bar lows (Donchian).
`--entry-mode turtle` is Donchian-55 entry with Donchian-20 flip exits.
`--entry-mode fear` buys RSI below 15 / shorts above 85 with time exits.
`--entry-mode session` gates breakout entries to 12-20 UTC (US hours).
`--entry-mode funding` fades extreme funding rates with real funding P&L.
`--entry-mode surge` scans volume-confirmed pumps/dumps on 15m, enters on a
pullback confirmation, and gates everything on BTC (EMA direction, dump
long-block, panic halt, BTC-lead alt boost, breadth brake) plus an optional
macro blackout file (`--macro-events`, see `macro_events.example.json`).
Surge needs BTC klines (auto-fetched) and qvol candles: first run uses
`--refresh` to rewrite stale caches. Pre-registered bar: top-100 universe,
15m x8000, PF > 1.2 and t > 1.5 or the mode is killed.
New modes are research-only; the live bot does cross.
`--universe 150` screens the top-150 USDT-M perpetuals by 24h volume with
split equity per symbol. Survivors-only (delisted coins absent) and ranked
by today's volume, so treat a pass as screening, not proof.

## Carry backtest (delta-neutral funding harvest)

```powershell
python carry.py --candles 8000 --universe 50
python carry.py --candles 8000 --universe 50 --mean-window 3
python carry.py --candles 8000 --symbols BTC/USDT:USDT,ETH/USDT:USDT
```

Long spot + short perp in equal USD size. Enters at funding >= 3bps/8h,
exits below 1bp. No stops, no leverage, no rebalancing (v1). Reports PF,
t-stat, daily-MTM drawdown, max concurrency and avg hold next to the P&L.
Caveat: closed candles only — the live bot polls the forming candle every
30s, so live fills will differ somewhat.

## Strategy (v1)

- Universe (fixed): BTC, XRP, DOGE, NMR, 1000PEPE, SUI, LINK — change via
  `SYMBOLS` (comma-separated `BASE/USDT:USDT`). Up to 3 concurrent
  positions (`MAX_POSITIONS`), at most 2 on the same side (`MAX_SAME_SIDE`),
  1% equity risk each.
- Hours: 24/7 (weekends included, KOSPI closed or not). The loop never
  checks weekdays or stock-market hours; one symbol's error never blocks
  the other symbols.
- Entry: EMA20/60 cross on 1h + RSI zone (long needs RSI > 50,
  short needs RSI < 50). No cross means flat.
- Exits: stop 1.5x ATR, take-profit 2.5x ATR, opposite cross flips
  (close now, re-enter next cycle).
- Daily stop: realised + open floating P&L at -3% (`DAILY_LOSS_STOP_PCT`)
  flattens everything and blocks new entries for the day.
- Sizing: 1% equity risk per trade, notional capped at equity x leverage.
- Margin: isolated, 3x default.

## Files

```
config.py      # env/.env settings
exchange.py    # ccxt Binance USDT-M wrapper
strategy.py    # EMA-cross + RSI signals
indicators.py  # EMA/RSI/ATR on plain lists
risk.py        # sizing + daily halt math
runner.py      # poll loop, exits, journaling
journal.py     # JSONL trades (data/futures_trades.jsonl)
notifier.py    # Telegram (stdlib only)
main.py        # CLI
tests/         # unit tests, no network
```

## 웹 대시보드 연동 (ai-stock 선물 탭)

ai-stock 웹과 같은 VM에서 파일을 주고받는다 (`weblink.py`).

| 파일 | 방향 | 내용 |
|------|------|------|
| `data/futures_status.json` | 봇 → 웹 | 매 사이클 기록: 모드·에쿼티·포지션·일시중지·에러 |
| `data/futures_pause.json` | 웹 → 봇 | `{"paused": true}`면 신규 진입 중단 (보유분 관리는 계속) |
| `data/futures_cmd.json` | 웹 → 봇 | `{"action": "flatten"}` 일회성 청산 (실행 후 삭제) |

```powershell
python main.py status   # 상태 파일 조회 (키 불필요)
python main.py pause    # 신규 진입 중단 (키 불필요)
python main.py resume   # 재개 (키 불필요)
python main.py flatten  # 다음 사이클에 청산 요청 (키 불필요)
```

## Oracle VM 배포

ai-stock 웹과 같은 VM(`/home/ubuntu/apps/ai_coin_futures`)에 둔다.

```powershell
# PC: GitHub에 private 리포(ai_coin_futures) 만든 뒤
cd C:\Muse\ai_coin_futures
git init; git add -A; git commit -m "Binance futures bot with web link"
git branch -M main
git remote add origin https://github.com/<계정>/ai_coin_futures.git
git push -u origin main
```

```bash
# VM (ubuntu)
cd /home/ubuntu/apps
git clone https://github.com/<계정>/ai_coin_futures.git
cd ai_coin_futures
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# DRY_RUN=true면 키 없이 모의 가동. 실전 전환 시 실전 키 입력 (선물 테스트넷은 폐지됨)
sudo cp deploy/futures-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now futures-bot
# 확인
systemctl status futures-bot --no-pager
cat data/futures_status.json
```
