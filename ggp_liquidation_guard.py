"""Pure price-geometry checks for the liquidation-priority safety guard."""
from __future__ import annotations

import math


def liquidation_precedes_stop(side: str, entry_price: float,
                              liquidation_price: float, stop_price: float) -> bool:
    """Return True only when liquidation is on the adverse path before the SL.

    BUY positions lose value as price falls; SELL positions lose value as price
    rises. Missing, non-finite, or geometrically invalid prices fail closed
    (False): callers must not infer a liquidation event from incomplete data.
    """
    try:
        entry = float(entry_price)
        liquidation = float(liquidation_price)
        stop = float(stop_price)
    except (TypeError, ValueError, OverflowError):
        return False
    if not all(math.isfinite(value) and value > 0
               for value in (entry, liquidation, stop)):
        return False

    direction = str(side or "").strip().upper()
    if direction == "BUY":
        # Both levels must be below entry. A higher liquidation level is hit
        # first on the downward path from entry.
        return liquidation < entry and stop < entry and liquidation > stop
    if direction == "SELL":
        # Both levels must be above entry. A lower liquidation level is hit
        # first on the upward path from entry.
        return liquidation > entry and stop > entry and liquidation < stop
    return False
