from decimal import Decimal

from wbt_arb.config import build_config
from wbt_arb.engine import ArbEngine
from wbt_arb.exchanges.base import ExchangeClient
from wbt_arb.models import Balances, MarketRules, OrderBook, OrderRequest, OrderResult, PriceLevel


class FakeClient(ExchangeClient):
    def __init__(self, name: str, book: OrderBook, rules: MarketRules) -> None:
        self.name = name
        self._book = book
        self._rules = rules
        self.placed: list[OrderRequest] = []

    def has_credentials(self) -> bool:
        return False

    def fetch_market_rules(self, symbol: str) -> MarketRules:
        return self._rules

    def fetch_order_book(self, symbol: str, limit: int) -> OrderBook:
        return self._book

    def fetch_fees(self, symbol: str, rules: MarketRules):
        return rules.maker_fee, rules.taker_fee

    def fetch_balances(self, base: str, quote: str) -> Balances:
        return Balances(self.name, base=Decimal("10"), quote=Decimal("1000"))

    def place_order(self, request: OrderRequest) -> OrderResult:
        self.placed.append(request)
        return OrderResult(self.name, dry_run=False, ok=True, side=request.side, order_id="1")


def _rules(venue: str, symbol: str) -> MarketRules:
    return MarketRules(
        venue=venue,
        symbol=symbol,
        base="WBT",
        quote="USDT",
        base_step=Decimal("0.01"),
        quote_step=Decimal("0.001"),
        price_tick=Decimal("0.001"),
        min_base=Decimal("0.01"),
        min_quote=Decimal("1"),
        max_quote=Decimal("100000"),
        maker_fee=Decimal("0"),
        taker_fee=Decimal("0"),
    )


def test_dry_run_does_not_place_orders():
    wb_book = OrderBook(
        "whitebit",
        "WBT_USDT",
        bids=[PriceLevel(Decimal("99"), Decimal("10"))],
        asks=[PriceLevel(Decimal("100"), Decimal("10"))],
    )
    mx_book = OrderBook(
        "mexc",
        "WBTUSDT",
        bids=[PriceLevel(Decimal("110"), Decimal("10"))],
        asks=[PriceLevel(Decimal("111"), Decimal("10"))],
    )
    cfg = build_config(
        {
            "dry_run": True,
            "min_spread_pct": 0.10,
            "trade_size_wbt": 0.5,
            "whitebit": {"max_usdt": 200, "max_wbt": 5},
            "mexc": {"max_usdt": 200, "max_wbt": 5},
        }
    )
    wb = FakeClient("whitebit", wb_book, _rules("whitebit", "WBT_USDT"))
    mx = FakeClient("mexc", mx_book, _rules("mexc", "WBTUSDT"))
    engine = ArbEngine(cfg, {"whitebit": wb, "mexc": mx})
    engine.rules = {
        "whitebit": wb._rules,
        "mexc": mx._rules,
    }
    engine.fees = {"whitebit": Decimal("0"), "mexc": Decimal("0")}
    decision = engine.evaluate({"whitebit": wb_book, "mexc": mx_book})
    assert decision.action == "trade"
    results = engine.execute(decision.opportunity)
    assert all(item.dry_run and item.ok for item in results)
    assert wb.placed == []
    assert mx.placed == []
