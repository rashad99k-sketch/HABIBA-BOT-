"""Mandatory institutional-zone retest authorization for every entry path."""
from __future__ import annotations

import math
from typing import Any, Dict, Mapping


def evaluate_institutional_zone_retest(
    side: str,
    frame: Any,
    price: Any,
    atr: Any,
    *,
    order_block: Any = None,
    fvg: Any = None,
    support_resistance: Any = None,
    max_entry_distance_atr: float = 0.12,
) -> Dict[str, Any]:
    """Require the latest closed candle to retest and reject a fresh aligned zone.

    The decision price must still be inside a tight ATR tolerance of that same
    zone. Missing timestamps, invalid zones, or ambiguous candle evidence fail
    closed. No strategy label bypasses this gate.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_SIDE"}
    try:
        current, volatility = float(price), float(atr)
    except (TypeError, ValueError, OverflowError):
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_PRICE_OR_ATR"}
    if not (math.isfinite(current) and math.isfinite(volatility) and current > 0 and volatility > 0):
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_PRICE_OR_ATR"}

    try:
        rows = frame.to_dict("records")
    except Exception:
        rows = frame if isinstance(frame, (list, tuple)) else None
    if not isinstance(rows, (list, tuple)) or not rows:
        return {"allowed": False, "status": "WAIT", "reason": "CLOSED_CANDLES_UNAVAILABLE"}

    candidates = []
    expected = "BULLISH" if direction == "BUY" else "BEARISH"

    def add_zone(kind, raw, low_key="low", high_key="high",
                 timestamp_keys=("available_timestamp", "impulse_timestamp", "timestamp")):
        if not isinstance(raw, Mapping):
            return
        try:
            low, high = float(raw.get(low_key)), float(raw.get(high_key))
            strength = float(raw.get("strength", 100.0))
            ts = next(int(raw[k]) for k in timestamp_keys if raw.get(k) is not None)
        except (TypeError, ValueError, StopIteration, OverflowError):
            return
        if not all(math.isfinite(v) for v in (low, high, strength)) or low <= 0 or high <= low:
            return
        if strength < (5.0 if kind == "ORDER_BLOCK" else 45.0):
            return
        if kind == "ORDER_BLOCK":
            validation = raw.get("validation")
            if raw.get("valid") is False or (isinstance(validation, Mapping) and validation.get("valid") is not True):
                return
            if str(raw.get("status") or "").upper() in {"MITIGATED", "INVALIDATED", "CONSUMED", "BROKEN"}:
                return
            if str(raw.get("direction") or expected).upper() != expected:
                return
        elif kind == "FVG":
            if str(raw.get("direction") or "").upper() != expected:
                return
            if str(raw.get("status") or "").upper() not in {"UNFILLED", "PARTIALLY_FILLED"}:
                return
        else:
            if str(raw.get("status") or "").upper() not in {"CONFIRMED", "FLIPPED_CONFIRMED", "FAILED_BREAKOUT_CONFIRMED"}:
                return
            tradeability = str(raw.get("tradeability") or "").upper()
            if tradeability in {"CONSUMED_OR_DAMAGED", "LOW_QUALITY", "OBSERVE_ONLY", "WAIT_BREAKOUT_OR_RETEST"}:
                return
        candidates.append({"kind": kind, "low": low, "high": high, "timestamp": ts, "strength": strength})

    add_zone("ORDER_BLOCK", order_block)
    if isinstance(fvg, Mapping):
        add_zone("FVG", fvg, "lower", "upper", ("available_timestamp", "timestamp"))
    if isinstance(support_resistance, Mapping) and support_resistance.get("status") == "VALID":
        key = "supports" if direction == "BUY" else "resistances"
        for zone in support_resistance.get(key, []) or []:
            add_zone("SUPPORT_RESISTANCE", zone, "low", "high",
                     ("confirmed_at_timestamp", "available_timestamp", "timestamp"))

    if not candidates:
        return {"allowed": False, "status": "WAIT", "reason": "NO_QUALIFIED_ALIGNED_ZONE"}

    candidates.sort(key=lambda z: (max(z["low"] - current, 0.0, current - z["high"]) / volatility,
                                   -z["strength"]))
    candle = rows[-1]
    try:
        o, h, l, c = (float(candle[k]) for k in ("open", "high", "low", "close"))
        candle_ts = int(candle["timestamp"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_LAST_CLOSED_CANDLE"}
    if not all(math.isfinite(v) for v in (o, h, l, c)) or h < max(o, c, l) or l > min(o, c, h):
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_LAST_CLOSED_CANDLE"}

    for zone in candidates:
        low, high = zone["low"], zone["high"]
        if zone["timestamp"] <= 0 or candle_ts <= zone["timestamp"]:
            continue
        overlap = l <= high and h >= low
        midpoint = (low + high) / 2.0
        rejection = (c > o and c >= midpoint and c > low) if direction == "BUY" else (c < o and c <= midpoint and c < high)
        distance_atr = max(low - current, 0.0, current - high) / volatility
        if overlap and rejection and distance_atr <= float(max_entry_distance_atr):
            return {
                "allowed": True, "status": "ACCEPT", "reason": "QUALIFIED_ZONE_RETEST_CONFIRMED",
                "zone_kind": zone["kind"], "zone_low": low, "zone_high": high,
                "zone_timestamp": zone["timestamp"], "retest_timestamp": candle_ts,
                "distance_atr": round(distance_atr, 5), "strength": zone["strength"],
            }
    return {
        "allowed": False, "status": "WAIT", "reason": "WAITING_FOR_ZONE_RETEST_AND_REJECTION",
        "candidate_zones": len(candidates),
    }
