from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Optional

from wbt_arb.models import Balances, MarketRules, OrderBook, OrderRequest, OrderResult


class ExchangeClient(ABC):
    name: str

    @abstractmethod
    def fetch_market_rules(self, symbol: str) -> MarketRules:
        raise NotImplementedError

    @abstractmethod
    def fetch_order_book(self, symbol: str, limit: int) -> OrderBook:
        raise NotImplementedError

    @abstractmethod
    def fetch_fees(self, symbol: str, rules: MarketRules) -> tuple[Decimal, Decimal]:
        """Return (maker, taker) as decimal ratios."""
        raise NotImplementedError

    @abstractmethod
    def fetch_balances(self, base: str, quote: str) -> Balances:
        raise NotImplementedError

    @abstractmethod
    def place_order(self, request: OrderRequest) -> OrderResult:
        raise NotImplementedError

    def has_credentials(self) -> bool:
        return False

    def close(self) -> None:
        return None
