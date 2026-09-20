from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional


ZERO = Decimal("0")


@dataclass(frozen=True)
class PriceLevel:
    price: Decimal
    quantity: Decimal


@dataclass
class OrderBook:
    venue: str
    symbol: str
    bids: list[PriceLevel]
    asks: list[PriceLevel]
    timestamp_ms: int = 0

    @property
    def best_bid(self) -> Optional[PriceLevel]:
        return self.bids[0] if self.bids else None

    @property
    def best_ask(self) -> Optional[PriceLevel]:
        return self.asks[0] if self.asks else None


@dataclass(frozen=True)
class Fill:
    base: Decimal
    quote: Decimal
    vwap: Decimal
    worst_price: Decimal
    levels_used: int

    @property
    def complete(self) -> bool:
        return self.base > ZERO and self.quote > ZERO


@dataclass
class MarketRules:
    venue: str
    symbol: str
    base: str
    quote: str
    base_step: Decimal
    quote_step: Decimal
    price_tick: Decimal
    min_base: Decimal
    min_quote: Decimal
    max_quote: Optional[Decimal]
    maker_fee: Decimal
    taker_fee: Decimal
    order_types: tuple[str, ...] = ()


@dataclass
class Balances:
    venue: str
    base: Decimal
    quote: Decimal
    base_locked: Decimal = ZERO
    quote_locked: Decimal = ZERO


@dataclass
class OrderRequest:
    venue: str
    symbol: str
    side: str  # buy | sell
    style: str  # market | ioc_limit
    base_qty: Optional[Decimal] = None
    quote_qty: Optional[Decimal] = None
    price: Optional[Decimal] = None


@dataclass
class OrderResult:
    venue: str
    dry_run: bool
    ok: bool
    side: str
    raw: object = None
    order_id: Optional[str] = None
    message: str = ""


@dataclass
class ArbOpportunity:
    buy_venue: str
    sell_venue: str
    base_qty: Decimal
    buy_fill: Fill
    sell_fill: Fill
    buy_fee: Decimal
    sell_fee: Decimal
    effective_buy: Decimal
    effective_sell: Decimal
    gross_spread_pct: Decimal
    net_spread_pct: Decimal
    buy_quote_needed: Decimal
    sell_quote_expected: Decimal
    reason: str = "trade"

    @property
    def expected_pnl_quote(self) -> Decimal:
        return self.sell_quote_expected - self.buy_quote_needed


@dataclass
class Decision:
    action: str  # trade | skip
    reason: str
    opportunity: Optional[ArbOpportunity] = None
    candidates: list[ArbOpportunity] = field(default_factory=list)
