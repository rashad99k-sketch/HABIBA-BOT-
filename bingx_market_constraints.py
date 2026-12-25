"""Fail-closed BingX contract amount constraints.

All quantities are expressed in CCXT market amount units (contracts for
contract markets). Never increase an order quantity to satisfy an exchange
minimum; callers must reject rather than mutate the structural stop or risk.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_DOWN
from math import isfinite
from typing import Any


def _positive_decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() and result > 0 else None


def _walk_dicts(value: Any):
    pending = [value]
    seen = set()
    while pending:
        item = pending.pop()
        if not isinstance(item, dict) or id(item) in seen:
            continue
        seen.add(id(item))
        yield item
        for key in ("info", "data", "result", "contract", "trade"):
            child = item.get(key)
            if isinstance(child, dict):
                pending.append(child)
            elif isinstance(child, list):
                pending.extend(x for x in child if isinstance(x, dict))


def _first_raw_number(market: dict, keys: tuple[str, ...]) -> Decimal | None:
    for key in keys:
        for item in _walk_dicts(market.get("info") or {}):
            value = _positive_decimal(item.get(key))
            if value is not None:
                return value
    return None


def _amount_step(exchange: Any, market: dict) -> Decimal:
    raw_precision = (market.get("precision") or {}).get("amount")
    try:
        precision = Decimal(str(raw_precision))
    except (InvalidOperation, TypeError, ValueError):
        precision = Decimal("-1")
    if not precision.is_finite() or precision < 0:
        raise ValueError("BINGX_AMOUNT_PRECISION_UNAVAILABLE")
    mode = getattr(exchange, "precisionMode", None)
    # CCXT constants: DECIMAL_PLACES=2, TICK_SIZE=4.
    if mode == 2 and precision == precision.to_integral_value():
        step = Decimal(1).scaleb(-int(precision))
    elif mode == 4:
        step = precision
    else:
        raise ValueError(f"BINGX_AMOUNT_PRECISION_MODE_UNSUPPORTED:{mode!r}")
    if not step.is_finite() or step <= 0:
        raise ValueError("BINGX_AMOUNT_STEP_INVALID")
    return step


def floor_and_validate_market_amount(
    exchange: Any, symbol: str, market: dict, requested_quantity: Any,
    *, price: Any = None,
) -> dict:
    """Floor quantity to the market step and validate raw/CCXT minima.

    This function never rounds up. Missing minimum metadata is a hard reject
    for LIVE execution because a successful preflight cannot otherwise be
    demonstrated.
    """
    requested = _positive_decimal(requested_quantity)
    if requested is None:
        raise ValueError("BINGX_REQUESTED_AMOUNT_INVALID")
    if not isinstance(market, dict) or not market:
        raise ValueError("BINGX_MARKET_METADATA_UNAVAILABLE")

    step = _amount_step(exchange, market)
    floored = (requested / step).to_integral_value(rounding=ROUND_DOWN) * step
    if floored <= 0:
        raise ValueError(
            f"BELOW_MINIMUM_AFTER_RISK_SIZING:requested={requested} step={step} floored=0"
        )

    limits = market.get("limits") or {}
    amount_limits = limits.get("amount") or {}
    cost_limits = limits.get("cost") or {}
    ccxt_min = _positive_decimal(amount_limits.get("min"))
    raw_min = _first_raw_number(
        market, ("tradeMinQuantity", "minQty", "minTradeQty", "minOrderQty")
    )
    minimum = max((x for x in (ccxt_min, raw_min) if x is not None), default=None)
    if minimum is None:
        raise ValueError("BINGX_MINIMUM_AMOUNT_METADATA_UNAVAILABLE")

    ccxt_cost = _positive_decimal(cost_limits.get("min"))
    raw_cost = _first_raw_number(market, ("tradeMinUSDT", "minNotional", "minOrderValue"))
    min_cost = max((x for x in (ccxt_cost, raw_cost) if x is not None), default=None)

    if floored < minimum:
        raise ValueError(
            "BELOW_MINIMUM_AFTER_RISK_SIZING:"
            f"symbol={symbol} requested={requested} floored={floored} "
            f"minimum={minimum} step={step}; order_not_submitted"
        )

    live_price = _positive_decimal(price) if price is not None else None
    notional = None
    if live_price is not None:
        contract_size = _positive_decimal(market.get("contractSize"))
        if contract_size is None:
            raise ValueError("BINGX_CONTRACT_SIZE_UNAVAILABLE")
        notional = floored * contract_size * live_price
        if min_cost is not None and notional < min_cost:
            raise ValueError(
                "BELOW_MINIMUM_NOTIONAL_AFTER_RISK_SIZING:"
                f"symbol={symbol} notional={notional} minimum={min_cost}; order_not_submitted"
            )

    return {
        "quantity": float(floored),
        "requested_quantity": float(requested),
        "step": float(step),
        "minimum_quantity": float(minimum),
        "minimum_notional": float(min_cost) if min_cost is not None else None,
        "notional": float(notional) if notional is not None else None,
        "rounded_down": floored < requested,
    }
