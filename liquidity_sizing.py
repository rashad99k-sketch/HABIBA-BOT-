"""Adaptive market-order sizing against a fresh executable order book.

The requested quantity is an upper bound. This module never changes strategy
levels; it only determines the largest quantity supported by visible depth,
with a reserve and a bounded estimated VWAP slippage.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Iterable


@dataclass(frozen=True)
class LiquidityCapacity:
    accepted: bool
    reason: str
    quantity: float
    requested_quantity: float
    minimum_quantity: float
    depth_capacity: float
    spread_pct: float
    slippage_pct: float
    depth_reserve_multiplier: float


def _positive(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def _levels(raw: Iterable[Any]) -> list[tuple[float, float]]:
    result: list[tuple[float, float]] = []
    for level in raw or ():
        if not isinstance(level, (list, tuple)) or len(level) < 2:
            continue
        price, quantity = _positive(level[0]), _positive(level[1])
        if price > 0 and quantity > 0:
            result.append((price, quantity))
    return result


def _vwap_for_quantity(levels: list[tuple[float, float]], quantity: float) -> float | None:
    remaining = quantity
    notional = 0.0
    filled = 0.0
    for price, available in levels:
        take = min(remaining, available)
        if take <= 0:
            continue
        notional += price * take
        filled += take
        remaining -= take
        if remaining <= max(1e-12, quantity * 1e-12):
            break
    if remaining > max(1e-12, quantity * 1e-12) or filled <= 0:
        return None
    return notional / filled


def assess_orderbook_capacity(
    *,
    side: str,
    bids: Iterable[Any],
    asks: Iterable[Any],
    requested_quantity: float,
    reference_price: float,
    contract_size: float,
    spread_limit_pct: float,
    minimum_quantity: float = 0.0,
    depth_reserve_multiplier: float = 1.25,
    slippage_limit_multiplier: float = 1.5,
) -> LiquidityCapacity:
    """Return a safe quantity or a hard rejection reason.

    A 1.25x reserve means at most 80% of displayed executable quantity is
    consumed. If the full request exceeds that capacity or the slippage bound,
    binary search finds the largest quantity satisfying both constraints.
    """
    direction = str(side or "").strip().upper()
    requested = _positive(requested_quantity)
    reference = _positive(reference_price)
    contract = _positive(contract_size)
    minimum = max(0.0, _positive(minimum_quantity))
    reserve = _positive(depth_reserve_multiplier)
    slip_mult = _positive(slippage_limit_multiplier)
    spread_limit = _positive(spread_limit_pct)
    bid_levels, ask_levels = _levels(bids), _levels(asks)

    def rejected(reason: str, spread: float = 0.0, depth: float = 0.0,
                 slip: float = 0.0) -> LiquidityCapacity:
        return LiquidityCapacity(False, reason, 0.0, requested, minimum,
                                 depth, spread, slip, reserve)

    if direction not in {"BUY", "SELL"}:
        return rejected("INVALID_SIDE")
    if min(requested, reference, contract, reserve, slip_mult, spread_limit) <= 0:
        return rejected("INVALID_LIQUIDITY_INPUT")
    if not bid_levels or not ask_levels:
        return rejected("ORDER_BOOK_MISSING")
    best_bid, best_ask = bid_levels[0][0], ask_levels[0][0]
    if best_bid <= 0 or best_ask <= best_bid:
        return rejected("ORDER_BOOK_INVALID")
    mid = (best_bid + best_ask) / 2.0
    spread_pct = (best_ask - best_bid) / mid * 100.0
    if not math.isfinite(spread_pct) or spread_pct > spread_limit:
        return rejected("SPREAD_ABOVE_LIMIT", spread_pct)
    levels = ask_levels if direction == "BUY" else bid_levels
    displayed_quantity = sum(qty for _, qty in levels)
    depth_capacity = displayed_quantity / reserve
    upper = min(requested, depth_capacity)
    if upper <= 0:
        return rejected("NO_EXECUTABLE_DEPTH", spread_pct, depth_capacity)
    max_slippage = spread_limit * slip_mult

    def slippage(qty: float) -> float:
        vwap = _vwap_for_quantity(levels, qty)
        if vwap is None:
            return float("inf")
        return abs(vwap - mid) / mid * 100.0

    upper_slippage = slippage(upper)
    if upper_slippage <= max_slippage:
        approved = upper
        approved_slippage = upper_slippage
    else:
        low, high = 0.0, upper
        for _ in range(48):
            middle = (low + high) / 2.0
            if middle <= 0 or slippage(middle) <= max_slippage:
                low = middle
            else:
                high = middle
        approved = low
        approved_slippage = slippage(approved) if approved > 0 else float("inf")

    if approved <= 0 or not math.isfinite(approved):
        return rejected("SLIPPAGE_LIMIT_EXCEEDED", spread_pct, depth_capacity)
    if minimum > 0 and approved + max(1e-12, minimum * 1e-9) < minimum:
        return rejected("BELOW_EXCHANGE_MINIMUM", spread_pct, depth_capacity,
                        approved_slippage)
    return LiquidityCapacity(
        True,
        "FULL_SIZE_SUPPORTED" if approved >= requested * (1.0 - 1e-9)
        else "RESIZED_TO_LIQUIDITY",
        approved,
        requested,
        minimum,
        depth_capacity,
        spread_pct,
        approved_slippage,
        reserve,
    )
