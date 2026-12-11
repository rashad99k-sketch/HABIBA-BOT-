"""Small, exchange-agnostic guard for liquidation/stop ordering.

BingX's reported liquidation price is authoritative for the live position.
This helper deliberately does not estimate liquidation price from leverage.
"""
from __future__ import annotations

import math
from typing import Tuple


def liquidation_stop_is_safe(*, side: str, liquidation_price: float,
                             stop_price: float) -> Tuple[bool, str]:
    """Return whether the structural/native stop is strictly before liquidation.

    LONG/BUY: stop must be above liquidation price.
    SHORT/SELL: stop must be below liquidation price.
    Equality is unsafe. Missing/invalid values fail closed.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return False, "INVALID_SIDE"
    try:
        liquidation = float(liquidation_price)
        stop = float(stop_price)
    except (TypeError, ValueError, OverflowError):
        return False, "INVALID_PRICE"
    if not (math.isfinite(liquidation) and liquidation > 0 and
            math.isfinite(stop) and stop > 0):
        return False, "INVALID_PRICE"
    if direction == "BUY":
        if liquidation < stop:
            return True, "LONG_STOP_ABOVE_LIQUIDATION"
        return False, "LONG_LIQUIDATION_AT_OR_ABOVE_STOP"
    if liquidation > stop:
        return True, "SHORT_STOP_BELOW_LIQUIDATION"
    return False, "SHORT_LIQUIDATION_AT_OR_BELOW_STOP"
