"""Pure geometry checks for exchange liquidation protection."""


def liquidation_precedes_structural_stop(snapshot, structural_stop):
    """Return True only when exchange liquidation is reached before structural SL.

    Return None when the exchange snapshot or price geometry is incomplete.
    """
    if snapshot is None:
        return None
    try:
        side = str(getattr(snapshot, "side", "") or "").upper()
        mark = float(getattr(snapshot, "mark_price", 0.0) or 0.0)
        liquidation = float(getattr(snapshot, "liquidation_price", 0.0) or 0.0)
        stop = float(structural_stop or 0.0)
    except (TypeError, ValueError):
        return None
    if side not in {"BUY", "SELL"} or min(mark, liquidation, stop) <= 0:
        return None
    if side == "BUY":
        if not (liquidation < mark and stop < mark):
            return None
        return liquidation >= stop
    if not (liquidation > mark and stop > mark):
        return None
    return liquidation <= stop
