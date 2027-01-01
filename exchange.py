"""Binance USDT-M futures via ccxt (testnet-first).

ccxt is imported lazily: strategy/risk code and unit tests work without it.
Only FuturesClient construction requires `pip install ccxt`.
"""

from __future__ import annotations

try:
    import ccxt
except ImportError:  # pragma: no cover
    ccxt = None  # type: ignore[assignment]


class FuturesClient:
    """Thin wrapper over ccxt.binanceusdm with the calls the bot needs."""

    def __init__(self, settings) -> None:
        if ccxt is None:
            raise RuntimeError("ccxt가 필요합니다: pip install ccxt")
        self.settings = settings
        self.ex = ccxt.binanceusdm(
            {
                "apiKey": settings.api_key,
                "secret": settings.api_secret,
                "enableRateLimit": True,
                "options": {"defaultType": "future"},
            }
        )
        # Dry-run uses public endpoints only, so it reads live market data:
        # the legacy futures testnet was migrated to demo trading and its
        # old hosts are unreliable. Only real order flow uses sandbox mode.
        if settings.testnet and not settings.dry_run:
            self.ex.set_sandbox_mode(True)
        self.ex.load_markets()

    # -- market data (public) -------------------------------------------

    def klines(self, symbol: str | None = None, timeframe: str | None = None, limit: int = 120) -> list[dict]:
        ohlcv = self.ex.fetch_ohlcv(
            symbol or self.settings.primary_symbol,
            timeframe or self.settings.timeframe,
            limit=limit,
        )
        return [
            {"ts": c[0], "open": c[1], "high": c[2], "low": c[3], "close": c[4], "volume": c[5]}
            for c in ohlcv
        ]

    def mark_price(self, symbol: str | None = None) -> float:
        ticker = self.ex.fetch_ticker(symbol or self.settings.primary_symbol)
        return float(ticker["last"])

    # -- account ---------------------------------------------------------

    def equity_usdt(self) -> float:
        bal = self.ex.fetch_balance()
        usdt = bal.get("USDT") or {}
        total = usdt.get("total")
        return float(total) if total is not None else 0.0

    def setup_margin(self, symbol: str | None = None) -> None:
        sym = symbol or self.settings.primary_symbol
        try:
            self.ex.set_margin_mode(self.settings.margin_mode, sym)
        except Exception:
            pass  # already set, or a position is open
        try:
            self.ex.set_leverage(self.settings.leverage, sym)
        except Exception:
            pass

    def get_position(self, symbol: str | None = None) -> dict | None:
        sym = symbol or self.settings.primary_symbol
        for p in self.ex.fetch_positions([sym]):
            contracts = p.get("contracts")
            try:
                contracts = float(contracts) if contracts is not None else 0.0
            except (TypeError, ValueError):
                continue
            if contracts > 0:
                return {
                    "symbol": p.get("symbol", sym),
                    "side": p.get("side"),  # "long" | "short"
                    "contracts": contracts,
                    "entry_price": float(p.get("entryPrice") or 0.0),
                    "mark_price": float(p.get("markPrice") or 0.0),
                    "unrealized_pnl": float(p.get("unrealizedPnl") or 0.0),
                    "liquidation_price": p.get("liquidationPrice"),
                    "leverage": p.get("leverage"),
                }
        return None

    # -- orders ----------------------------------------------------------

    def round_qty(self, symbol: str, qty: float) -> float:
        return float(self.ex.amount_to_precision(symbol, qty))

    def round_price(self, symbol: str, price: float) -> float:
        return float(self.ex.price_to_precision(symbol, price))

    def min_notional(self, symbol: str | None = None) -> float:
        """Minimum order notional in USDT for `symbol` (exchange MIN_NOTIONAL)."""
        try:
            market = self.ex.markets.get(symbol or self.settings.primary_symbol) or {}
            minimum = ((market.get("limits") or {}).get("cost") or {}).get("min")
            if minimum:
                return float(minimum)
        except Exception:
            pass
        return 50.0

    def market_entry(self, symbol: str, side: str, qty: float) -> dict:
        if side == "long":
            return self.ex.create_market_buy_order(symbol, qty)
        return self.ex.create_market_sell_order(symbol, qty)

    def market_close(self, symbol: str, side: str, qty: float) -> dict:
        """Close `side` position with an opposite reduce-only market order."""
        params = {"reduceOnly": True}
        if side == "long":
            return self.ex.create_market_sell_order(symbol, qty, params)
        return self.ex.create_market_buy_order(symbol, qty, params)

    def place_disaster_stop(self, symbol: str, side: str, qty: float, stop_price: float) -> dict:
        """Exchange-side stop-market that closes the whole position.

        Safety net if the bot dies. Cancelled on every managed exit.
        """
        params = {
            "stopPrice": self.round_price(symbol, stop_price),
            "closePosition": True,
            "workingType": "MARK_PRICE",
        }
        if side == "long":
            return self.ex.create_order(symbol, "STOP_MARKET", "sell", qty, None, params)
        return self.ex.create_order(symbol, "STOP_MARKET", "buy", qty, None, params)

    def cancel_orders(self, symbol: str | None = None):
        return self.ex.cancel_all_orders(symbol or self.settings.primary_symbol)

    def income_history(self, income_type: str | None = None, days: int = 30) -> list[dict]:
        """Binance futures income records (REALIZED_PNL, COMMISSION, FUNDING_FEE...).

        Reads GET /fapi/v1/income via ccxt's implicit endpoint. Raises
        RuntimeError when the endpoint is unavailable on this ccxt build.
        """
        import time as _time

        endpoint = getattr(self.ex, "fapiPrivateGetIncome", None)
        if not callable(endpoint):
            raise RuntimeError("ccxt 빌드가 income 엔드포인트를 지원하지 않습니다.")
        params: dict = {"limit": 1000}
        if income_type:
            params["incomeType"] = income_type
        if days > 0:
            params["startTime"] = int((_time.time() - days * 86400) * 1000)
        rows = endpoint(params)
        return list(rows) if isinstance(rows, list) else []
