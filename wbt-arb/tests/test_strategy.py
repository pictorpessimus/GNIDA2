from decimal import Decimal

from wbt_arb.models import Balances, MarketRules, OrderBook, PriceLevel
from wbt_arb.strategy import decide, fee_adjusted_buy, fee_adjusted_sell, net_spread_pct


def _rules(venue: str, **overrides) -> MarketRules:
    data = dict(
        venue=venue,
        symbol="WBTUSDT",
        base="WBT",
        quote="USDT",
        base_step=Decimal("0.01"),
        quote_step=Decimal("0.001"),
        price_tick=Decimal("0.001"),
        min_base=Decimal("0.01"),
        min_quote=Decimal("1"),
        max_quote=Decimal("100000"),
        maker_fee=Decimal("0.001"),
        taker_fee=Decimal("0.001"),
    )
    data.update(overrides)
    return MarketRules(**data)


def _book(venue: str, bids, asks) -> OrderBook:
    return OrderBook(
        venue=venue,
        symbol="WBTUSDT",
        bids=[PriceLevel(Decimal(str(p)), Decimal(str(q))) for p, q in bids],
        asks=[PriceLevel(Decimal(str(p)), Decimal(str(q))) for p, q in asks],
    )


def test_fee_adjusted_prices_and_net_spread():
    buy = fee_adjusted_buy(Decimal("100"), Decimal("0.001"))
    sell = fee_adjusted_sell(Decimal("101"), Decimal("0.001"))
    assert buy == Decimal("100.1")
    assert sell == Decimal("100.899")
    net = net_spread_pct(buy, sell)
    assert net > 0
    # (100.899 - 100.1) / 100.1 * 100 ≈ 0.7982%
    assert Decimal("0.79") < net < Decimal("0.81")


def test_trade_when_net_spread_exceeds_threshold():
    # Cheap asks on whitebit, rich bids on mexc.
    books = {
        "whitebit": _book(
            "whitebit",
            bids=[("99.0", "10")],
            asks=[("100.0", "10")],
        ),
        "mexc": _book(
            "mexc",
            bids=[("101.0", "10")],
            asks=[("102.0", "10")],
        ),
    }
    rules = {"whitebit": _rules("whitebit"), "mexc": _rules("mexc")}
    fees = {"whitebit": Decimal("0.001"), "mexc": Decimal("0.0005")}
    caps = {
        "whitebit": (Decimal("200"), Decimal("5")),
        "mexc": (Decimal("200"), Decimal("5")),
    }
    decision = decide(
        books,
        rules,
        fees,
        min_spread_pct=Decimal("0.10"),
        trade_size_usdt=Decimal("50"),
        trade_size_wbt=None,
        caps=caps,
    )
    assert decision.action == "trade"
    assert decision.opportunity is not None
    assert decision.opportunity.buy_venue == "whitebit"
    assert decision.opportunity.sell_venue == "mexc"
    assert decision.opportunity.net_spread_pct >= Decimal("0.10")
    assert decision.opportunity.base_qty == Decimal("0.50")  # 50 USDT / 100


def test_skip_when_fees_eat_the_spread():
    books = {
        "whitebit": _book("whitebit", bids=[("100.0", "10")], asks=[("100.10", "10")]),
        "mexc": _book("mexc", bids=[("100.20", "10")], asks=[("100.30", "10")]),
    }
    rules = {"whitebit": _rules("whitebit"), "mexc": _rules("mexc")}
    # 0.1% + 0.1% taker > 0.10% gross
    fees = {"whitebit": Decimal("0.001"), "mexc": Decimal("0.001")}
    caps = {
        "whitebit": (Decimal("200"), Decimal("5")),
        "mexc": (Decimal("200"), Decimal("5")),
    }
    decision = decide(
        books,
        rules,
        fees,
        min_spread_pct=Decimal("0.05"),
        trade_size_usdt=None,
        trade_size_wbt=Decimal("1"),
        caps=caps,
    )
    assert decision.action == "skip"
    assert decision.opportunity is not None
    assert decision.opportunity.net_spread_pct < Decimal("0")


def test_allocation_cap_shrinks_size():
    books = {
        "whitebit": _book("whitebit", bids=[("99", "50")], asks=[("100", "50")]),
        "mexc": _book("mexc", bids=[("110", "50")], asks=[("111", "50")]),
    }
    rules = {"whitebit": _rules("whitebit"), "mexc": _rules("mexc")}
    fees = {"whitebit": Decimal("0"), "mexc": Decimal("0")}
    caps = {
        "whitebit": (Decimal("20"), Decimal("5")),  # only 20 USDT allowed
        "mexc": (Decimal("200"), Decimal("5")),
    }
    decision = decide(
        books,
        rules,
        fees,
        min_spread_pct=Decimal("0.10"),
        trade_size_usdt=Decimal("50"),
        trade_size_wbt=None,
        caps=caps,
    )
    assert decision.action == "trade"
    assert decision.opportunity is not None
    assert decision.opportunity.buy_fill.quote <= Decimal("20")
    assert decision.opportunity.base_qty == Decimal("0.20")


def test_balance_cap_uses_min_of_wallet_and_config():
    books = {
        "whitebit": _book("whitebit", bids=[("99", "50")], asks=[("100", "50")]),
        "mexc": _book("mexc", bids=[("110", "50")], asks=[("111", "50")]),
    }
    rules = {"whitebit": _rules("whitebit"), "mexc": _rules("mexc")}
    fees = {"whitebit": Decimal("0"), "mexc": Decimal("0")}
    caps = {
        "whitebit": (Decimal("1000"), Decimal("50")),
        "mexc": (Decimal("1000"), Decimal("50")),
    }
    balances = {
        "whitebit": Balances("whitebit", base=Decimal("0"), quote=Decimal("15")),
        "mexc": Balances("mexc", base=Decimal("0.10"), quote=Decimal("0")),
    }
    decision = decide(
        books,
        rules,
        fees,
        min_spread_pct=Decimal("0.10"),
        trade_size_wbt=Decimal("1"),
        trade_size_usdt=None,
        caps=caps,
        balances=balances,
    )
    assert decision.action == "trade"
    assert decision.opportunity is not None
    # Limited by MEXC WBT inventory 0.10, and WhiteBIT 15 USDT (0.15 WBT)
    assert decision.opportunity.base_qty == Decimal("0.10")


def test_does_not_exceed_max_wbt_inventory_on_buy_venue():
    books = {
        "whitebit": _book("whitebit", bids=[("99", "50")], asks=[("100", "50")]),
        "mexc": _book("mexc", bids=[("110", "50")], asks=[("111", "50")]),
    }
    rules = {"whitebit": _rules("whitebit"), "mexc": _rules("mexc")}
    fees = {"whitebit": Decimal("0"), "mexc": Decimal("0")}
    caps = {
        "whitebit": (Decimal("1000"), Decimal("1.00")),
        "mexc": (Decimal("1000"), Decimal("50")),
    }
    balances = {
        "whitebit": Balances("whitebit", base=Decimal("0.95"), quote=Decimal("500")),
        "mexc": Balances("mexc", base=Decimal("10"), quote=Decimal("0")),
    }
    decision = decide(
        books,
        rules,
        fees,
        min_spread_pct=Decimal("0.10"),
        trade_size_wbt=Decimal("1"),
        trade_size_usdt=None,
        caps=caps,
        balances=balances,
    )
    assert decision.action == "trade"
    assert decision.opportunity.base_qty == Decimal("0.05")


def test_skip_if_book_too_thin():
    books = {
        "whitebit": _book("whitebit", bids=[("99", "0.01")], asks=[("100", "0.01")]),
        "mexc": _book("mexc", bids=[("110", "0.01")], asks=[("111", "0.01")]),
    }
    rules = {"whitebit": _rules("whitebit"), "mexc": _rules("mexc")}
    fees = {"whitebit": Decimal("0"), "mexc": Decimal("0")}
    caps = {
        "whitebit": (Decimal("200"), Decimal("5")),
        "mexc": (Decimal("200"), Decimal("5")),
    }
    decision = decide(
        books,
        rules,
        fees,
        min_spread_pct=Decimal("0.10"),
        trade_size_wbt=Decimal("1"),
        trade_size_usdt=None,
        caps=caps,
    )
    assert decision.action == "skip"
    assert "depth" in decision.reason
