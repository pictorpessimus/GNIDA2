from __future__ import annotations

from decimal import Decimal

from wbt_arb.models import Fill, OrderBook, PriceLevel, ZERO
from wbt_arb.precision import to_decimal


def parse_levels(raw_levels: object) -> list[PriceLevel]:
    levels: list[PriceLevel] = []
    if not raw_levels:
        return levels
    for item in raw_levels:
        if isinstance(item, dict):
            price = item.get("price")
            qty = item.get("quantity") or item.get("qty") or item.get("amount")
        else:
            price, qty = item[0], item[1]
        price_d = to_decimal(price)
        qty_d = to_decimal(qty)
        if price_d <= ZERO or qty_d <= ZERO:
            continue
        levels.append(PriceLevel(price=price_d, quantity=qty_d))
    return levels


def normalize_book(book: OrderBook) -> OrderBook:
    book.bids = sorted(book.bids, key=lambda lvl: lvl.price, reverse=True)
    book.asks = sorted(book.asks, key=lambda lvl: lvl.price)
    return book


def walk_book_for_base(levels: list[PriceLevel], base_qty: Decimal) -> Fill | None:
    """Consume ``base_qty`` from bids (sell) or asks (buy)."""
    if base_qty <= ZERO:
        return None
    remaining = base_qty
    quote = ZERO
    filled = ZERO
    worst = ZERO
    used = 0
    for level in levels:
        if remaining <= ZERO:
            break
        take = level.quantity if level.quantity <= remaining else remaining
        quote += take * level.price
        filled += take
        remaining -= take
        worst = level.price
        used += 1
    if remaining > ZERO or filled <= ZERO:
        return None
    return Fill(
        base=filled,
        quote=quote,
        vwap=quote / filled,
        worst_price=worst,
        levels_used=used,
    )


def walk_book_for_quote(levels: list[PriceLevel], quote_qty: Decimal) -> Fill | None:
    """Spend or receive ``quote_qty`` walking asks (buy) or bids (sell)."""
    if quote_qty <= ZERO:
        return None
    remaining_quote = quote_qty
    filled = ZERO
    spent = ZERO
    worst = ZERO
    used = 0
    for level in levels:
        if remaining_quote <= ZERO:
            break
        level_quote = level.quantity * level.price
        if level_quote <= remaining_quote:
            take_base = level.quantity
            take_quote = level_quote
        else:
            take_base = remaining_quote / level.price
            take_quote = remaining_quote
        filled += take_base
        spent += take_quote
        remaining_quote -= take_quote
        worst = level.price
        used += 1
    if remaining_quote > ZERO or filled <= ZERO:
        return None
    return Fill(
        base=filled,
        quote=spent,
        vwap=spent / filled,
        worst_price=worst,
        levels_used=used,
    )


def top_of_book(book: OrderBook, levels: int = 3) -> str:
    bid_part = ", ".join(
        f"{lvl.price}×{lvl.quantity}" for lvl in book.bids[:levels]
    ) or "—"
    ask_part = ", ".join(
        f"{lvl.price}×{lvl.quantity}" for lvl in book.asks[:levels]
    ) or "—"
    return f"bid[{bid_part}] ask[{ask_part}]"
