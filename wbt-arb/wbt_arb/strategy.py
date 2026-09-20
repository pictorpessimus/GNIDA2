from __future__ import annotations

from decimal import Decimal
from typing import Mapping, Optional

from wbt_arb.models import (
    ArbOpportunity,
    Balances,
    Decision,
    MarketRules,
    OrderBook,
    ZERO,
)
from wbt_arb.orderbook import walk_book_for_base, walk_book_for_quote
from wbt_arb.precision import floor_to_step, to_decimal


HUNDRED = Decimal("100")


def fee_adjusted_buy(vwap: Decimal, taker_fee: Decimal) -> Decimal:
    return vwap * (Decimal("1") + taker_fee)


def fee_adjusted_sell(vwap: Decimal, taker_fee: Decimal) -> Decimal:
    return vwap * (Decimal("1") - taker_fee)


def net_spread_pct(effective_buy: Decimal, effective_sell: Decimal) -> Decimal:
    if effective_buy <= ZERO:
        return ZERO
    return (effective_sell - effective_buy) / effective_buy * HUNDRED


def gross_spread_pct(buy_vwap: Decimal, sell_vwap: Decimal) -> Decimal:
    if buy_vwap <= ZERO:
        return ZERO
    return (sell_vwap - buy_vwap) / buy_vwap * HUNDRED


def _usable(balance: Optional[Decimal], cap: Decimal) -> Decimal:
    if balance is None:
        return cap
    if balance < ZERO:
        return ZERO
    return balance if balance < cap else cap


def _common_base_step(buy_rules: MarketRules, sell_rules: MarketRules) -> Decimal:
    steps = [s for s in (buy_rules.base_step, sell_rules.base_step) if s > ZERO]
    if not steps:
        return Decimal("0.00000001")
    return max(steps)


def _target_base(
    *,
    trade_size_wbt: Optional[Decimal],
    trade_size_usdt: Optional[Decimal],
    buy_asks: list,
    step: Decimal,
) -> tuple[Optional[Decimal], str]:
    if trade_size_wbt is not None and trade_size_wbt > ZERO:
        qty = floor_to_step(trade_size_wbt, step)
        if qty <= ZERO:
            return None, "trade_size_wbt is below both venues' size step"
        return qty, "trade_size_wbt"
    if trade_size_usdt is None or trade_size_usdt <= ZERO:
        return None, "no trade size configured"
    fill = walk_book_for_quote(buy_asks, trade_size_usdt)
    if fill is None:
        return None, "not enough ask depth to convert trade_size_usdt"
    qty = floor_to_step(fill.base, step)
    if qty <= ZERO:
        return None, "converted trade size is below both venues' size step"
    return qty, "trade_size_usdt"


def evaluate_direction(
    *,
    buy_venue: str,
    sell_venue: str,
    buy_book: OrderBook,
    sell_book: OrderBook,
    buy_rules: MarketRules,
    sell_rules: MarketRules,
    buy_fee: Decimal,
    sell_fee: Decimal,
    buy_quote_budget: Decimal,
    sell_base_budget: Decimal,
    buy_base_room: Optional[Decimal],
    trade_size_wbt: Optional[Decimal],
    trade_size_usdt: Optional[Decimal],
    min_spread_pct: Decimal,
) -> ArbOpportunity | Decision:
    step = _common_base_step(buy_rules, sell_rules)
    qty, size_source = _target_base(
        trade_size_wbt=trade_size_wbt,
        trade_size_usdt=trade_size_usdt,
        buy_asks=buy_book.asks,
        step=step,
    )
    if qty is None:
        return Decision(action="skip", reason=f"{buy_venue}->{sell_venue}: {size_source}")

    qty = qty if qty < sell_base_budget else floor_to_step(sell_base_budget, step)
    if buy_base_room is not None:
        qty = qty if qty < buy_base_room else floor_to_step(buy_base_room, step)

    if qty <= ZERO:
        return Decision(
            action="skip",
            reason=f"{buy_venue}->{sell_venue}: allocation or inventory cap is zero",
        )

    buy_fill = walk_book_for_base(buy_book.asks, qty)
    if buy_fill is None:
        return Decision(
            action="skip",
            reason=f"{buy_venue}->{sell_venue}: insufficient ask depth for {qty} {buy_rules.base}",
        )
    if buy_fill.quote > buy_quote_budget:
        affordable = walk_book_for_quote(buy_book.asks, buy_quote_budget)
        if affordable is None:
            return Decision(
                action="skip",
                reason=f"{buy_venue}->{sell_venue}: USDT budget {buy_quote_budget} cannot fill the book",
            )
        qty = floor_to_step(affordable.base, step)
        if sell_base_budget < qty:
            qty = floor_to_step(sell_base_budget, step)
        if qty <= ZERO:
            return Decision(
                action="skip",
                reason=f"{buy_venue}->{sell_venue}: USDT cap too small for min step",
            )
        buy_fill = walk_book_for_base(buy_book.asks, qty)
        if buy_fill is None:
            return Decision(
                action="skip",
                reason=f"{buy_venue}->{sell_venue}: book changed while shrinking to USDT cap",
            )

    sell_fill = walk_book_for_base(sell_book.bids, qty)
    if sell_fill is None:
        return Decision(
            action="skip",
            reason=f"{buy_venue}->{sell_venue}: insufficient bid depth for {qty} {sell_rules.base}",
        )

    min_base = buy_rules.min_base if buy_rules.min_base > sell_rules.min_base else sell_rules.min_base
    min_quote = buy_rules.min_quote if buy_rules.min_quote > sell_rules.min_quote else sell_rules.min_quote
    if qty < min_base:
        return Decision(
            action="skip",
            reason=f"{buy_venue}->{sell_venue}: qty {qty} < min base {min_base}",
        )
    if buy_fill.quote < min_quote or sell_fill.quote < min_quote:
        return Decision(
            action="skip",
            reason=(
                f"{buy_venue}->{sell_venue}: notional below min quote "
                f"(buy {buy_fill.quote}, sell {sell_fill.quote}, min {min_quote})"
            ),
        )

    if buy_rules.max_quote is not None and buy_fill.quote > buy_rules.max_quote:
        return Decision(
            action="skip",
            reason=f"{buy_venue}->{sell_venue}: buy notional exceeds venue max {buy_rules.max_quote}",
        )
    if sell_rules.max_quote is not None and sell_fill.quote > sell_rules.max_quote:
        return Decision(
            action="skip",
            reason=f"{buy_venue}->{sell_venue}: sell notional exceeds venue max {sell_rules.max_quote}",
        )

    eff_buy = fee_adjusted_buy(buy_fill.vwap, buy_fee)
    eff_sell = fee_adjusted_sell(sell_fill.vwap, sell_fee)
    net = net_spread_pct(eff_buy, eff_sell)
    gross = gross_spread_pct(buy_fill.vwap, sell_fill.vwap)
    buy_cost = qty * eff_buy
    sell_proceeds = qty * eff_sell
    reason = (
        f"net {net:.4f}% >= min {min_spread_pct}%"
        if net >= min_spread_pct
        else f"net {net:.4f}% < min {min_spread_pct}%"
    )
    return ArbOpportunity(
        buy_venue=buy_venue,
        sell_venue=sell_venue,
        base_qty=qty,
        buy_fill=buy_fill,
        sell_fill=sell_fill,
        buy_fee=buy_fee,
        sell_fee=sell_fee,
        effective_buy=eff_buy,
        effective_sell=eff_sell,
        gross_spread_pct=gross,
        net_spread_pct=net,
        buy_quote_needed=buy_cost,
        sell_quote_expected=sell_proceeds,
        reason=reason,
    )


def decide(
    books: Mapping[str, OrderBook],
    rules: Mapping[str, MarketRules],
    fees: Mapping[str, Decimal],
    *,
    min_spread_pct: Decimal,
    trade_size_usdt: Optional[Decimal],
    trade_size_wbt: Optional[Decimal],
    caps: Mapping[str, tuple[Decimal, Decimal]],
    balances: Optional[Mapping[str, Balances]] = None,
) -> Decision:
    """Pick the better fee-adjusted inventory-arb cycle, or skip."""
    required = ("whitebit", "mexc")
    for name in required:
        if name not in books or name not in rules:
            return Decision(action="skip", reason=f"missing book or rules for {name}")

    candidates: list[ArbOpportunity] = []
    skip_reasons: list[str] = []

    directions = (("whitebit", "mexc"), ("mexc", "whitebit"))
    for buy_venue, sell_venue in directions:
        buy_bal = balances.get(buy_venue) if balances else None
        sell_bal = balances.get(sell_venue) if balances else None
        buy_cap_usdt, buy_cap_wbt = caps[buy_venue]
        sell_cap_usdt, sell_cap_wbt = caps[sell_venue]
        buy_quote_budget = _usable(buy_bal.quote if buy_bal else None, buy_cap_usdt)
        sell_base_budget = _usable(sell_bal.base if sell_bal else None, sell_cap_wbt)
        buy_base_room = None
        if buy_bal is not None:
            room = buy_cap_wbt - buy_bal.base
            buy_base_room = room if room > ZERO else ZERO

        result = evaluate_direction(
            buy_venue=buy_venue,
            sell_venue=sell_venue,
            buy_book=books[buy_venue],
            sell_book=books[sell_venue],
            buy_rules=rules[buy_venue],
            sell_rules=rules[sell_venue],
            buy_fee=to_decimal(fees[buy_venue]),
            sell_fee=to_decimal(fees[sell_venue]),
            buy_quote_budget=buy_quote_budget,
            sell_base_budget=sell_base_budget,
            buy_base_room=buy_base_room,
            trade_size_wbt=trade_size_wbt,
            trade_size_usdt=trade_size_usdt,
            min_spread_pct=min_spread_pct,
        )
        if isinstance(result, Decision):
            skip_reasons.append(result.reason)
            continue
        candidates.append(result)

    if not candidates:
        return Decision(
            action="skip",
            reason="; ".join(skip_reasons) or "no evaluable direction",
        )

    best = max(candidates, key=lambda opp: opp.net_spread_pct)
    if best.net_spread_pct < min_spread_pct:
        detail = " | ".join(
            f"{c.buy_venue}->{c.sell_venue} net={c.net_spread_pct:.4f}%"
            for c in candidates
        )
        return Decision(
            action="skip",
            reason=f"best net spread below threshold ({detail}; min={min_spread_pct}%)",
            opportunity=best,
            candidates=candidates,
        )
    return Decision(action="trade", reason=best.reason, opportunity=best, candidates=candidates)


def fill_snapshot(fill: Fill) -> str:
    return (
        f"qty={fill.base} quote={fill.quote} vwap={fill.vwap} "
        f"worst={fill.worst_price} levels={fill.levels_used}"
    )
