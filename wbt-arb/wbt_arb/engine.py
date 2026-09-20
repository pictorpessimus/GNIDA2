from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal
from typing import Optional

from wbt_arb.config import AppConfig
from wbt_arb.exchanges.base import ExchangeClient
from wbt_arb.models import (
    ArbOpportunity,
    Balances,
    Decision,
    MarketRules,
    OrderBook,
    OrderRequest,
    OrderResult,
)
from wbt_arb.orderbook import top_of_book
from wbt_arb.precision import floor_to_step
from wbt_arb.strategy import decide, fill_snapshot

LOGGER = logging.getLogger("wbt_arb")


class ArbEngine:
    def __init__(self, cfg: AppConfig, clients: dict[str, ExchangeClient]) -> None:
        self.cfg = cfg
        self.clients = clients
        self.rules: dict[str, MarketRules] = {}
        self.fees: dict[str, Decimal] = {}
        self._balance_cache: dict[str, tuple[float, Balances]] = {}

    def bootstrap(self) -> None:
        LOGGER.info(
            "Starting WBT arb pair=%s dry_run=%s min_spread=%s%% order_style=%s",
            self.cfg.pair,
            self.cfg.dry_run,
            self.cfg.min_spread_pct,
            self.cfg.order_style,
        )
        LOGGER.info(
            "Symbols: WhiteBIT %s | MEXC %s",
            self.cfg.whitebit_symbol,
            self.cfg.mexc_symbol,
        )
        LOGGER.info(
            "Allocations: whitebit max_usdt=%s max_wbt=%s | mexc max_usdt=%s max_wbt=%s",
            self.cfg.whitebit.max_usdt,
            self.cfg.whitebit.max_wbt,
            self.cfg.mexc.max_usdt,
            self.cfg.mexc.max_wbt,
        )
        LOGGER.info(
            "v1 does not transfer coins between exchanges — rebalance inventory manually.",
        )
        if not self.cfg.dry_run and not self.cfg.secrets.both_ready():
            raise RuntimeError(
                "Live mode requires WHITEBIT_API_KEY/SECRET and MEXC_API_KEY/SECRET"
            )

        symbols = {
            "whitebit": self.cfg.whitebit_symbol,
            "mexc": self.cfg.mexc_symbol,
        }
        for name, client in self.clients.items():
            rules = client.fetch_market_rules(symbols[name])
            self.rules[name] = rules
            maker, taker = self._resolve_fees(name, client, rules)
            self.fees[name] = taker
            LOGGER.info(
                "%s rules symbol=%s step=%s tick=%s min_base=%s min_quote=%s "
                "maker=%s taker=%s (using taker for crossing)",
                name,
                rules.symbol,
                rules.base_step,
                rules.price_tick,
                rules.min_base,
                rules.min_quote,
                maker,
                taker,
            )

    def _resolve_fees(
        self, name: str, client: ExchangeClient, rules: MarketRules
    ) -> tuple[Decimal, Decimal]:
        limits = self.cfg.venue_limits(name)
        maker, taker = rules.maker_fee, rules.taker_fee
        try:
            fetched = client.fetch_fees(rules.symbol, rules)
            maker, taker = fetched
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("%s fee lookup failed (%s); using market-info defaults", name, exc)
        if limits.maker_fee is not None:
            maker = limits.maker_fee
        if limits.taker_fee is not None:
            taker = limits.taker_fee
        return maker, taker

    def _symbol(self, venue: str) -> str:
        return self.cfg.whitebit_symbol if venue == "whitebit" else self.cfg.mexc_symbol

    def fetch_books(self) -> dict[str, OrderBook]:
        books: dict[str, OrderBook] = {}
        errors: list[str] = []

        def _one(name: str) -> tuple[str, OrderBook]:
            return name, self.clients[name].fetch_order_book(
                self._symbol(name), self.cfg.book_limit
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_one, name) for name in self.clients]
            for future in as_completed(futures):
                try:
                    name, book = future.result()
                    books[name] = book
                except Exception as exc:  # noqa: BLE001
                    errors.append(str(exc))
                    LOGGER.error("order book fetch failed: %s", exc)
        if errors and len(books) < 2:
            raise RuntimeError("; ".join(errors))
        return books

    def fetch_balances(self) -> Optional[dict[str, Balances]]:
        missing = [name for name, client in self.clients.items() if not client.has_credentials()]
        if missing:
            LOGGER.info(
                "Balance fetch skipped for %s (no keys); using configured caps only",
                ", ".join(missing),
            )
            if len(missing) == len(self.clients):
                return None
        now = time.monotonic()
        out: dict[str, Balances] = {}
        for name, client in self.clients.items():
            if not client.has_credentials():
                continue
            cached = self._balance_cache.get(name)
            if cached and now - cached[0] < self.cfg.balance_cache_sec:
                out[name] = cached[1]
                continue
            try:
                bal = client.fetch_balances(self.cfg.base, self.cfg.quote)
            except Exception as exc:  # noqa: BLE001
                LOGGER.error("%s balance fetch failed: %s", name, exc)
                continue
            self._balance_cache[name] = (now, bal)
            out[name] = bal
            LOGGER.info(
                "balance %s %s=%s %s=%s (locked %s/%s)",
                name,
                self.cfg.base,
                bal.base,
                self.cfg.quote,
                bal.quote,
                bal.base_locked,
                bal.quote_locked,
            )
        return out or None

    def evaluate(self, books: dict[str, OrderBook]) -> Decision:
        caps = {
            "whitebit": (self.cfg.whitebit.max_usdt, self.cfg.whitebit.max_wbt),
            "mexc": (self.cfg.mexc.max_usdt, self.cfg.mexc.max_wbt),
        }
        balances = self.fetch_balances()
        if not self.cfg.dry_run:
            needed = {"whitebit", "mexc"}
            have = set(balances or {})
            if have != needed:
                return Decision(
                    action="skip",
                    reason=(
                        "live mode needs balances from both venues; "
                        f"got {sorted(have) or 'none'}"
                    ),
                )
        return decide(
            books,
            self.rules,
            self.fees,
            min_spread_pct=self.cfg.min_spread_pct,
            trade_size_usdt=self.cfg.trade_size_usdt,
            trade_size_wbt=self.cfg.trade_size_wbt,
            caps=caps,
            balances=balances,
        )

    def log_books(self, books: dict[str, OrderBook]) -> None:
        levels = self.cfg.log_book_levels
        for name in ("whitebit", "mexc"):
            book = books.get(name)
            if book is None:
                continue
            LOGGER.info("book %s %s %s", name, book.symbol, top_of_book(book, levels))

    def log_decision(self, decision: Decision) -> None:
        for opp in decision.candidates:
            LOGGER.info(
                "candidate buy=%s sell=%s qty=%s buy_vwap=%s sell_vwap=%s "
                "eff_buy=%s eff_sell=%s gross=%s%% net=%s%% pnl≈%s %s",
                opp.buy_venue,
                opp.sell_venue,
                opp.base_qty,
                opp.buy_fill.vwap,
                opp.sell_fill.vwap,
                opp.effective_buy,
                opp.effective_sell,
                opp.gross_spread_pct,
                opp.net_spread_pct,
                opp.expected_pnl_quote,
                self.cfg.quote,
            )
        if decision.opportunity:
            opp = decision.opportunity
            LOGGER.info("buy fill  %s %s", opp.buy_venue, fill_snapshot(opp.buy_fill))
            LOGGER.info("sell fill %s %s", opp.sell_venue, fill_snapshot(opp.sell_fill))
        LOGGER.info("decision %s — %s", decision.action, decision.reason)

    def _order_requests(self, opp: ArbOpportunity) -> list[OrderRequest]:
        buy_rules = self.rules[opp.buy_venue]
        sell_rules = self.rules[opp.sell_venue]
        qty_buy = floor_to_step(opp.base_qty, buy_rules.base_step)
        qty_sell = floor_to_step(opp.base_qty, sell_rules.base_step)
        qty = qty_buy if qty_buy < qty_sell else qty_sell
        buy_quote = floor_to_step(opp.buy_fill.quote, buy_rules.quote_step)
        buy_price = floor_to_step(opp.buy_fill.worst_price, buy_rules.price_tick)
        sell_price = floor_to_step(opp.sell_fill.worst_price, sell_rules.price_tick)
        style = self.cfg.order_style
        return [
            OrderRequest(
                venue=opp.buy_venue,
                symbol=self._symbol(opp.buy_venue),
                side="buy",
                style=style,
                base_qty=qty,
                quote_qty=buy_quote,
                price=buy_price,
            ),
            OrderRequest(
                venue=opp.sell_venue,
                symbol=self._symbol(opp.sell_venue),
                side="sell",
                style=style,
                base_qty=qty,
                price=sell_price,
            ),
        ]

    def execute(self, opp: ArbOpportunity) -> list[OrderResult]:
        requests = self._order_requests(opp)
        if self.cfg.dry_run:
            results = []
            for req in requests:
                LOGGER.info(
                    "DRY-RUN would %s %s %s base=%s quote=%s price=%s style=%s",
                    req.side,
                    req.venue,
                    req.symbol,
                    req.base_qty,
                    req.quote_qty,
                    req.price,
                    req.style,
                )
                results.append(
                    OrderResult(
                        venue=req.venue,
                        dry_run=True,
                        ok=True,
                        side=req.side,
                        message="dry_run",
                    )
                )
            return results

        results: list[OrderResult] = []

        def _place(req: OrderRequest) -> OrderResult:
            LOGGER.info(
                "LIVE %s %s %s base=%s quote=%s price=%s style=%s",
                req.side,
                req.venue,
                req.symbol,
                req.base_qty,
                req.quote_qty,
                req.price,
                req.style,
            )
            try:
                return self.clients[req.venue].place_order(req)
            except Exception as exc:  # noqa: BLE001
                LOGGER.exception("order error on %s", req.venue)
                return OrderResult(
                    venue=req.venue,
                    dry_run=False,
                    ok=False,
                    side=req.side,
                    message=str(exc),
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_place, req) for req in requests]
            for future in as_completed(futures):
                result = future.result()
                results.append(result)
                LOGGER.info(
                    "order result venue=%s side=%s ok=%s id=%s msg=%s raw=%s",
                    result.venue,
                    result.side,
                    result.ok,
                    result.order_id,
                    result.message,
                    result.raw,
                )
        if any(not item.ok for item in results):
            LOGGER.error(
                "LEG RISK: one or both orders failed. Inventory is uneven — "
                "rebalance manually. Do not assume the other leg filled."
            )
        return results

    def cycle(self) -> Decision:
        books = self.fetch_books()
        self.log_books(books)
        decision = self.evaluate(books)
        self.log_decision(decision)
        if decision.action == "trade" and decision.opportunity:
            self.execute(decision.opportunity)
        return decision

    def run(self, *, once: bool = False) -> None:
        self.bootstrap()
        try:
            while True:
                started = time.monotonic()
                try:
                    self.cycle()
                except Exception as exc:  # noqa: BLE001
                    LOGGER.error("cycle error: %s", exc)
                if once:
                    return
                elapsed = time.monotonic() - started
                sleep_for = self.cfg.poll_interval_sec - elapsed
                if sleep_for > 0:
                    time.sleep(sleep_for)
        except KeyboardInterrupt:
            LOGGER.info("Interrupted — shutting down cleanly")
