from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
from decimal import Decimal
from typing import Any, Optional

from wbt_arb.exchanges.base import ExchangeClient
from wbt_arb.http_util import HttpClient
from wbt_arb.models import Balances, MarketRules, OrderBook, OrderRequest, OrderResult, ZERO
from wbt_arb.orderbook import normalize_book, parse_levels
from wbt_arb.precision import format_decimal, infer_step_from_precision, to_decimal

LOGGER = logging.getLogger("wbt_arb.whitebit")

BASE_URL = "https://whitebit.com"


def _percent_to_ratio(value: Decimal) -> Decimal:
    """WhiteBIT public/private fees are percent strings (``0.1`` = 0.1%)."""
    return value / Decimal("100")


class WhitebitClient(ExchangeClient):
    name = "whitebit"

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        timeout: float = 10.0,
        http: Optional[HttpClient] = None,
    ) -> None:
        self.api_key = api_key
        self.api_secret = api_secret
        self.http = http or HttpClient(
            name="whitebit",
            timeout=timeout,
            min_interval_sec=0.12,
        )
        self._nonce = int(time.time() * 1000)

    def has_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _next_nonce(self) -> int:
        now = int(time.time() * 1000)
        if now <= self._nonce:
            self._nonce += 1
        else:
            self._nonce = now
        return self._nonce

    def _signed_post(self, path: str, extra: Optional[dict[str, Any]] = None) -> Any:
        if not self.has_credentials():
            raise RuntimeError("WhiteBIT private call requires WHITEBIT_API_KEY/SECRET")
        body: dict[str, Any] = {
            "request": path,
            "nonce": self._next_nonce(),
            "nonceWindow": True,
        }
        if extra:
            body.update(extra)
        raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        payload = base64.b64encode(raw.encode("utf-8"))
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            payload,
            hashlib.sha512,
        ).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "X-TXC-APIKEY": self.api_key,
            "X-TXC-PAYLOAD": payload.decode("ascii"),
            "X-TXC-SIGNATURE": signature,
        }
        return self.http.request(
            "POST",
            f"{BASE_URL}{path}",
            data=raw,
            headers=headers,
        )

    def fetch_market_rules(self, symbol: str) -> MarketRules:
        markets = self.http.request("GET", f"{BASE_URL}/api/v4/public/markets")
        if not isinstance(markets, list):
            raise RuntimeError(f"unexpected WhiteBIT markets payload: {type(markets)}")
        match = next((m for m in markets if m.get("name") == symbol), None)
        if match is None:
            raise RuntimeError(f"WhiteBIT market {symbol} not found")
        stock_prec = int(match.get("stockPrec") or 8)
        money_prec = int(match.get("moneyPrec") or 8)
        step = (
            to_decimal(match["stepSize"])
            if match.get("stepSize")
            else infer_step_from_precision(stock_prec)
        )
        tick = (
            to_decimal(match["tickSize"])
            if match.get("tickSize")
            else infer_step_from_precision(money_prec)
        )
        max_total = to_decimal(match["maxTotal"]) if match.get("maxTotal") not in (None, "", "0") else None
        maker = _percent_to_ratio(to_decimal(match.get("makerFee", "0.1")))
        taker = _percent_to_ratio(to_decimal(match.get("takerFee", "0.1")))
        if not match.get("tradesEnabled", True):
            LOGGER.warning("WhiteBIT market %s has tradesEnabled=false", symbol)
        return MarketRules(
            venue=self.name,
            symbol=symbol,
            base=str(match.get("stock") or "WBT"),
            quote=str(match.get("money") or "USDT"),
            base_step=step,
            quote_step=tick,
            price_tick=tick,
            min_base=to_decimal(match.get("minAmount") or "0"),
            min_quote=to_decimal(match.get("minTotal") or "0"),
            max_quote=max_total,
            maker_fee=maker,
            taker_fee=taker,
            order_types=("market", "limit", "ioc_limit"),
        )

    def fetch_order_book(self, symbol: str, limit: int) -> OrderBook:
        payload = self.http.request(
            "GET",
            f"{BASE_URL}/api/v4/public/orderbook/{symbol}",
            params={"limit": int(limit), "level": 0},
        )
        ts = payload.get("timestamp") or 0
        ts_ms = int(to_decimal(ts) * 1000) if ts and int(ts) < 10**12 else int(ts or 0)
        book = OrderBook(
            venue=self.name,
            symbol=symbol,
            bids=parse_levels(payload.get("bids")),
            asks=parse_levels(payload.get("asks")),
            timestamp_ms=ts_ms,
        )
        return normalize_book(book)

    def fetch_fees(self, symbol: str, rules: MarketRules) -> tuple[Decimal, Decimal]:
        if not self.has_credentials():
            return rules.maker_fee, rules.taker_fee
        try:
            payload = self._signed_post("/api/v4/market/fee", {"market": symbol})
        except Exception as exc:  # noqa: BLE001 — fallback to public schedule
            LOGGER.warning("WhiteBIT private fee lookup failed, using public fees: %s", exc)
            return rules.maker_fee, rules.taker_fee
        maker = payload.get("maker", rules.maker_fee)
        taker = payload.get("taker", rules.taker_fee)
        return _percent_to_ratio(to_decimal(maker)), _percent_to_ratio(to_decimal(taker))

    def fetch_balances(self, base: str, quote: str) -> Balances:
        payload = self._signed_post("/api/v4/trade-account/balance")
        if not isinstance(payload, dict):
            raise RuntimeError("unexpected WhiteBIT balance payload")

        def _pick(ticker: str) -> tuple[Decimal, Decimal]:
            row = payload.get(ticker) or {}
            if not isinstance(row, dict):
                return ZERO, ZERO
            return to_decimal(row.get("available") or 0), to_decimal(row.get("freeze") or 0)

        base_free, base_locked = _pick(base)
        quote_free, quote_locked = _pick(quote)
        return Balances(
            venue=self.name,
            base=base_free,
            quote=quote_free,
            base_locked=base_locked,
            quote_locked=quote_locked,
        )

    def place_order(self, request: OrderRequest) -> OrderResult:
        if request.style == "ioc_limit":
            return self._place_ioc_limit(request)
        return self._place_market(request)

    def _place_market(self, request: OrderRequest) -> OrderResult:
        # stock_market always takes base amount — keeps buy/sell qty matched.
        if request.base_qty is None or request.base_qty <= ZERO:
            raise ValueError("WhiteBIT market order requires base_qty")
        path = "/api/v4/order/stock_market"
        extra = {
            "market": request.symbol,
            "side": request.side,
            "amount": format_decimal(request.base_qty),
        }
        payload = self._signed_post(path, extra)
        return _parse_order_result(self.name, request.side, payload)

    def _place_ioc_limit(self, request: OrderRequest) -> OrderResult:
        if request.base_qty is None or request.price is None:
            raise ValueError("WhiteBIT IOC limit requires base_qty and price")
        extra = {
            "market": request.symbol,
            "side": request.side,
            "amount": format_decimal(request.base_qty),
            "price": format_decimal(request.price),
            "ioc": True,
        }
        payload = self._signed_post("/api/v4/order/new", extra)
        return _parse_order_result(self.name, request.side, payload)


def _parse_order_result(venue: str, side: str, payload: Any) -> OrderResult:
    if not isinstance(payload, dict):
        return OrderResult(
            venue=venue,
            dry_run=False,
            ok=False,
            side=side,
            raw=payload,
            message="unexpected order response",
        )
    if payload.get("code") and not payload.get("orderId"):
        return OrderResult(
            venue=venue,
            dry_run=False,
            ok=False,
            side=side,
            raw=payload,
            message=str(payload.get("message") or payload),
        )
    order_id = payload.get("orderId")
    return OrderResult(
        venue=venue,
        dry_run=False,
        ok=order_id is not None,
        side=side,
        raw=payload,
        order_id=str(order_id) if order_id is not None else None,
        message=str(payload.get("status") or "accepted"),
    )
