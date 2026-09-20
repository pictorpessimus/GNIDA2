from __future__ import annotations

import hashlib
import hmac
import logging
import time
from decimal import Decimal
from typing import Any, Optional
from urllib.parse import urlencode

from wbt_arb.exchanges.base import ExchangeClient
from wbt_arb.http_util import HttpClient
from wbt_arb.models import Balances, MarketRules, OrderBook, OrderRequest, OrderResult, ZERO
from wbt_arb.orderbook import normalize_book, parse_levels
from wbt_arb.precision import format_decimal, infer_step_from_precision, to_decimal

LOGGER = logging.getLogger("wbt_arb.mexc")

BASE_URL = "https://api.mexc.com"


class MexcClient(ExchangeClient):
    name = "mexc"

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
            name="mexc",
            timeout=timeout,
            min_interval_sec=0.15,
        )

    def has_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _sign(self, params: dict[str, Any]) -> dict[str, Any]:
        payload = dict(params)
        payload["timestamp"] = int(time.time() * 1000)
        payload.setdefault("recvWindow", 5000)
        query = urlencode(payload, doseq=True)
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        payload["signature"] = signature
        return payload

    def _signed(
        self,
        method: str,
        path: str,
        params: Optional[dict[str, Any]] = None,
    ) -> Any:
        if not self.has_credentials():
            raise RuntimeError("MEXC private call requires MEXC_API_KEY/SECRET")
        signed = self._sign(params or {})
        headers = {"X-MEXC-APIKEY": self.api_key}
        if method.upper() == "GET":
            return self.http.request(
                "GET",
                f"{BASE_URL}{path}",
                params=signed,
                headers=headers,
            )
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        return self.http.request(
            method.upper(),
            f"{BASE_URL}{path}",
            data=signed,
            headers=headers,
        )

    def fetch_market_rules(self, symbol: str) -> MarketRules:
        payload = self.http.request(
            "GET",
            f"{BASE_URL}/api/v3/exchangeInfo",
            params={"symbol": symbol},
        )
        symbols = payload.get("symbols") if isinstance(payload, dict) else None
        if not symbols:
            raise RuntimeError(f"MEXC market {symbol} not found")
        match = next((row for row in symbols if row.get("symbol") == symbol), None)
        if match is None:
            raise RuntimeError(f"MEXC market {symbol} not found")

        base_prec = int(match.get("baseAssetPrecision") or 8)
        quote_prec = int(match.get("quoteAssetPrecision") or match.get("quotePrecision") or 8)
        base_step = (
            to_decimal(match["baseSizePrecision"])
            if match.get("baseSizePrecision")
            else infer_step_from_precision(base_prec)
        )
        quote_step = infer_step_from_precision(quote_prec)
        min_quote = to_decimal(
            match.get("quoteAmountPrecisionMarket")
            or match.get("quoteAmountPrecision")
            or "0"
        )
        max_quote_raw = match.get("maxQuoteAmountMarket") or match.get("maxQuoteAmount")
        max_quote = to_decimal(max_quote_raw) if max_quote_raw not in (None, "", "0") else None
        maker = to_decimal(match.get("makerCommission") or 0)
        taker = to_decimal(match.get("takerCommission") or "0.0005")
        if str(match.get("status")) not in {"1", "ENABLED", "TRADING", "1.0"}:
            LOGGER.warning("MEXC market %s status=%s", symbol, match.get("status"))
        return MarketRules(
            venue=self.name,
            symbol=symbol,
            base=str(match.get("baseAsset") or "WBT"),
            quote=str(match.get("quoteAsset") or "USDT"),
            base_step=base_step,
            quote_step=quote_step,
            price_tick=quote_step,
            min_base=base_step,
            min_quote=min_quote,
            max_quote=max_quote,
            maker_fee=maker,
            taker_fee=taker,
            order_types=tuple(match.get("orderTypes") or ("LIMIT", "MARKET")),
        )

    def fetch_order_book(self, symbol: str, limit: int) -> OrderBook:
        payload = self.http.request(
            "GET",
            f"{BASE_URL}/api/v3/depth",
            params={"symbol": symbol, "limit": int(limit)},
        )
        book = OrderBook(
            venue=self.name,
            symbol=symbol,
            bids=parse_levels(payload.get("bids")),
            asks=parse_levels(payload.get("asks")),
            timestamp_ms=int(payload.get("timestamp") or 0),
        )
        return normalize_book(book)

    def fetch_fees(self, symbol: str, rules: MarketRules) -> tuple[Decimal, Decimal]:
        if not self.has_credentials():
            return rules.maker_fee, rules.taker_fee
        try:
            payload = self._signed("GET", "/api/v3/tradeFee", {"symbol": symbol})
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("MEXC private fee lookup failed, using public fees: %s", exc)
            return rules.maker_fee, rules.taker_fee
        data = payload.get("data") if isinstance(payload, dict) else None
        row = data if isinstance(data, dict) else payload
        if not isinstance(row, dict):
            return rules.maker_fee, rules.taker_fee
        maker = row.get("makerCommission", rules.maker_fee)
        taker = row.get("takerCommission", rules.taker_fee)
        return to_decimal(maker), to_decimal(taker)

    def fetch_balances(self, base: str, quote: str) -> Balances:
        payload = self._signed("GET", "/api/v3/account")
        rows = payload.get("balances") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise RuntimeError("unexpected MEXC account payload")
        by_asset = {str(row.get("asset")): row for row in rows if isinstance(row, dict)}

        def _pick(asset: str) -> tuple[Decimal, Decimal]:
            row = by_asset.get(asset) or {}
            free = row.get("available")
            if free in (None, ""):
                free = row.get("free") or 0
            locked = row.get("locked") or 0
            return to_decimal(free), to_decimal(locked)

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
        params: dict[str, Any] = {
            "symbol": request.symbol,
            "side": request.side.upper(),
        }
        # WBTUSDT currently lists LIMIT/MARKET/LIMIT_MAKER; IOC is best-effort.
        if request.style == "ioc_limit" and request.price is not None and request.base_qty is not None:
            # Prefer IOC when the user asked for it; MEXC may reject if unsupported.
            params["type"] = "IMMEDIATE_OR_CANCEL"
            params["quantity"] = format_decimal(request.base_qty)
            params["price"] = format_decimal(request.price)
            try:
                payload = self._signed("POST", "/api/v3/order", params)
                return _parse_order_result(self.name, request.side, payload)
            except RuntimeError as exc:
                LOGGER.warning(
                    "MEXC IOC limit rejected (%s); falling back to MARKET",
                    exc,
                )

        params = {
            "symbol": request.symbol,
            "side": request.side.upper(),
            "type": "MARKET",
        }
        if request.side == "buy":
            quote_qty = request.quote_qty
            if quote_qty is None and request.base_qty is not None and request.price is not None:
                quote_qty = request.base_qty * request.price
            if quote_qty is None or quote_qty <= ZERO:
                raise ValueError("MEXC market buy requires quote_qty")
            params["quoteOrderQty"] = format_decimal(quote_qty)
        else:
            if request.base_qty is None or request.base_qty <= ZERO:
                raise ValueError("MEXC market sell requires base_qty")
            params["quantity"] = format_decimal(request.base_qty)
        payload = self._signed("POST", "/api/v3/order", params)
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
    if payload.get("code") not in (None, 0, "0") and not payload.get("orderId"):
        return OrderResult(
            venue=venue,
            dry_run=False,
            ok=False,
            side=side,
            raw=payload,
            message=str(payload.get("msg") or payload),
        )
    order_id = payload.get("orderId")
    return OrderResult(
        venue=venue,
        dry_run=False,
        ok=order_id is not None,
        side=side,
        raw=payload,
        order_id=str(order_id) if order_id is not None else None,
        message=str(payload.get("status") or payload.get("type") or "accepted"),
    )
