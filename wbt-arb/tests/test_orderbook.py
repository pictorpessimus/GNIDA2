from decimal import Decimal

from wbt_arb.models import OrderBook, PriceLevel
from wbt_arb.orderbook import (
    normalize_book,
    parse_levels,
    walk_book_for_base,
    walk_book_for_quote,
)


def _book():
    return normalize_book(
        OrderBook(
            venue="test",
            symbol="WBT_USDT",
            bids=[
                PriceLevel(Decimal("10.00"), Decimal("2")),
                PriceLevel(Decimal("9.90"), Decimal("5")),
                PriceLevel(Decimal("9.50"), Decimal("10")),
            ],
            asks=[
                PriceLevel(Decimal("10.10"), Decimal("1")),
                PriceLevel(Decimal("10.20"), Decimal("4")),
                PriceLevel(Decimal("10.50"), Decimal("20")),
            ],
        )
    )


def test_parse_and_sort_levels():
    levels = parse_levels([["10.2", "1"], ["10.1", "2"], ["0", "5"], ["9", "0"]])
    book = normalize_book(OrderBook("x", "WBTUSDT", levels, list(levels)))
    assert [lvl.price for lvl in book.asks] == [Decimal("10.1"), Decimal("10.2")]
    assert [lvl.price for lvl in book.bids] == [Decimal("10.2"), Decimal("10.1")]


def test_buy_walk_uses_ask_depth_not_top():
    fill = walk_book_for_base(_book().asks, Decimal("3"))
    assert fill is not None
    # 1 @ 10.10 + 2 @ 10.20 = 10.10 + 20.40 = 30.50; vwap = 10.1666...
    assert fill.base == Decimal("3")
    assert fill.quote == Decimal("30.50")
    assert fill.vwap == Decimal("30.50") / Decimal("3")
    assert fill.worst_price == Decimal("10.20")
    assert fill.levels_used == 2


def test_sell_walk_uses_bid_depth_not_top():
    fill = walk_book_for_base(_book().bids, Decimal("4"))
    assert fill is not None
    # 2 @ 10.00 + 2 @ 9.90 = 20 + 19.80 = 39.80
    assert fill.quote == Decimal("39.80")
    assert fill.vwap == Decimal("39.80") / Decimal("4")
    assert fill.worst_price == Decimal("9.90")


def test_walk_for_quote_partial_level():
    fill = walk_book_for_quote(_book().asks, Decimal("20.30"))
    assert fill is not None
    # 1 @ 10.10 = 10.10, remaining 10.20 => exactly 1 more @ 10.20
    assert fill.base == Decimal("2")
    assert fill.quote == Decimal("20.30")
    assert fill.vwap == Decimal("10.15")


def test_insufficient_depth_returns_none():
    assert walk_book_for_base(_book().asks, Decimal("1000")) is None
    assert walk_book_for_quote(_book().bids, Decimal("100000")) is None
    assert walk_book_for_base([], Decimal("1")) is None
