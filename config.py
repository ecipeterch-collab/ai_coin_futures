"""Settings loaded from environment variables and an optional .env file.

No third-party dependencies: the .env parser below handles KEY=VALUE lines.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines into os.environ (existing vars win)."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = value


def _get(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _bool(name: str, default: bool) -> bool:
    raw = _get(name, "")
    if not raw:
        return default
    return raw.lower() in ("1", "true", "yes", "y", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(float(_get(name, "")))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_get(name, ""))
    except ValueError:
        return default


def keys_required(command: str, settings: "Settings") -> bool:
    """Whether `command` touches private endpoints (dry-run `run` doesn't)."""
    if command in ("balance", "close", "funding"):
        return True
    if command == "run":
        return not settings.dry_run
    return False


DEFAULT_SYMBOLS = (
    "BTC/USDT:USDT",
    "XRP/USDT:USDT",
    "DOGE/USDT:USDT",
    "NMR/USDT:USDT",
    "1000PEPE/USDT:USDT",
    "SUI/USDT:USDT",
    "LINK/USDT:USDT",
)
# NOTE: Binance USDT-M perpetual uses 1000PEPE (not PEPE).
# Futures trades 24/7 including weekends — never gated by KOSPI hours.


def _symbols(raw: str) -> tuple:
    items = tuple(s.strip() for s in raw.split(",") if s.strip())
    return items or DEFAULT_SYMBOLS


def _signal_mode(raw: str) -> str:
    mode = (raw or "cross").strip().lower()
    if mode not in ("cross", "chartnews"):
        raise ValueError(f"bad SIGNAL_MODE: {raw!r} (want cross|chartnews)")
    return mode


@dataclass(frozen=True)
class Settings:
    api_key: str = ""
    api_secret: str = ""
    testnet: bool = True
    dry_run: bool = True
    dry_start_equity: float = 10000.0
    symbols: tuple = DEFAULT_SYMBOLS
    max_positions: int = 3
    max_same_side: int = 2  # concurrent positions allowed on one side (long/short)
    timeframe: str = "1h"
    leverage: int = 3
    margin_mode: str = "isolated"
    risk_pct: float = 1.0
    daily_loss_stop_pct: float = 3.0
    flip_enabled: bool = False  # opposite signal closes only (no auto re-entry)
    max_trades_per_day: int = 3  # new entries per day, 0 = unlimited
    exit_cooldown_min: float = 60.0  # per-symbol re-entry block after stop/flip, 0 = off
    chop_adx_min: float = 20.0  # block pattern entries below this ADX(14), 0 = off
    taker_fee_bps: float = 5.0  # per-side fee estimate logged on every close, 0 = off
    slippage_bps: float = 2.0  # dry-run one-way slip assumption, 0 = off
    poll_sec: int = 30
    ema_fast: int = 20
    ema_slow: int = 60
    rsi_period: int = 14
    atr_period: int = 14
    stop_atr_mult: float = 3.0
    tp_atr_mult: float = 2.5
    disaster_atr_mult: float = 6.0
    signal_mode: str = "cross"  # cross | chartnews
    pattern_box_n: int = 20
    pattern_pivot_n: int = 20
    pattern_rvol_min: float = 2.0
    pattern_bounce_rvol_min: float = 1.5
    news_enabled: bool = True
    news_max_age_min: float = 10.0
    news_trade_listing: bool = False
    time_exit_min: float = 0.0  # 0 = no time exit
    telegram_enabled: bool = False
    telegram_token: str = ""
    telegram_chat_id: str = ""
    root: Path = Path(".")

    @property
    def primary_symbol(self) -> str:
        return self.symbols[0] if self.symbols else DEFAULT_SYMBOLS[0]

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def journal_path(self) -> Path:
        return self.data_dir / "futures_trades.jsonl"

    @classmethod
    def from_env(cls, root: Path, *, require_keys: bool = False) -> "Settings":
        load_dotenv(root / ".env")
        api_key = _get("BINANCE_API_KEY")
        api_secret = _get("BINANCE_API_SECRET")
        if require_keys and (not api_key or not api_secret):
            raise ValueError("BINANCE_API_KEY / BINANCE_API_SECRET이 .env에 필요합니다.")
        return cls(
            api_key=api_key,
            api_secret=api_secret,
            testnet=_bool("TESTNET", True),
            dry_run=_bool("DRY_RUN", True),
            dry_start_equity=_float("DRY_START_EQUITY", 10000.0),
            symbols=_symbols(_get("SYMBOLS", "")),
            max_positions=_int("MAX_POSITIONS", 3),
            max_same_side=_int("MAX_SAME_SIDE", 2),
            timeframe=_get("TIMEFRAME", "1h"),
            leverage=_int("LEVERAGE", 3),
            margin_mode=_get("MARGIN_MODE", "isolated"),
            risk_pct=_float("RISK_PCT", 1.0),
            daily_loss_stop_pct=_float("DAILY_LOSS_STOP_PCT", 3.0),
            flip_enabled=_bool("FLIP_ENABLED", False),
            max_trades_per_day=_int("MAX_TRADES_PER_DAY", 3),
            exit_cooldown_min=_float("EXIT_COOLDOWN_MIN", 60.0),
            chop_adx_min=_float("CHOP_ADX_MIN", 20.0),
            taker_fee_bps=_float("TAKER_FEE_BPS", 5.0),
            slippage_bps=_float("SLIPPAGE_BPS", 2.0),
            poll_sec=_int("POLL_SEC", 30),
            ema_fast=_int("EMA_FAST", 20),
            ema_slow=_int("EMA_SLOW", 60),
            rsi_period=_int("RSI_PERIOD", 14),
            atr_period=_int("ATR_PERIOD", 14),
            stop_atr_mult=_float("STOP_ATR_MULT", 3.0),
            tp_atr_mult=_float("TP_ATR_MULT", 2.5),
            disaster_atr_mult=_float("DISASTER_ATR_MULT", 6.0),
            signal_mode=_signal_mode(_get("SIGNAL_MODE", "cross")),
            pattern_box_n=_int("PATTERN_BOX_N", 20),
            pattern_pivot_n=_int("PATTERN_PIVOT_N", 20),
            pattern_rvol_min=_float("PATTERN_RVOL_MIN", 2.0),
            pattern_bounce_rvol_min=_float("PATTERN_BOUNCE_RVOL_MIN", 1.5),
            news_enabled=_bool("NEWS_ENABLED", True),
            news_max_age_min=_float("NEWS_MAX_AGE_MIN", 10.0),
            news_trade_listing=_bool("NEWS_TRADE_LISTING", False),
            time_exit_min=_float("TIME_EXIT_MIN", 0.0),
            telegram_enabled=_bool("TELEGRAM_ENABLED", False),
            telegram_token=_get("TELEGRAM_TOKEN"),
            telegram_chat_id=_get("TELEGRAM_CHAT_ID"),
            root=root,
        )
