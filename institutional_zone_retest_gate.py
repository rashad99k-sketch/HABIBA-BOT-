"""Cross-anchored institutional retest gate shared by every entry setup."""
from __future__ import annotations

import math
from typing import Any, Dict, Mapping

DEFAULT_MAX_ZONE_DISTANCE_ATR = 0.12
DEFAULT_MAX_CROSS_DISTANCE_ATR = 0.20


def _distance_to_interval(value: float, low: float, high: float) -> float:
    return max(low - value, 0.0, value - high)


def evaluate_institutional_zone_retest(
    side: str,
    frame: Any,
    price: Any,
    atr: Any,
    *,
    cross_proof: Any = None,
    max_entry_distance_atr: float = DEFAULT_MAX_ZONE_DISTANCE_ATR,
    max_cross_distance_atr: float = DEFAULT_MAX_CROSS_DISTANCE_ATR,
) -> Dict[str, Any]:
    """Fail closed unless a fresh EMA9/Session-VWAP event owns the retest.

    Price may remain close to either the exact cross anchor or the exact
    institutional zone carried by that cross_event_id. Unrelated zones cannot
    authorize an entry. The latest closed candle must be the validated retest.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_SIDE"}
    try:
        current, volatility = float(price), float(atr)
        zone_limit, cross_limit = float(max_entry_distance_atr), float(max_cross_distance_atr)
    except (TypeError, ValueError, OverflowError):
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_PRICE_ATR_OR_LIMIT"}
    if not all(math.isfinite(v) for v in (current, volatility, zone_limit, cross_limit)):
        return {"allowed": False, "status": "WAIT", "reason": "NONFINITE_PRICE_ATR_OR_LIMIT"}
    if current <= 0 or volatility <= 0 or zone_limit < 0 or cross_limit < 0:
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_PRICE_ATR_OR_LIMIT"}

    if not isinstance(cross_proof, Mapping):
        return {"allowed": False, "status": "WAIT", "reason": "FRESH_CROSS_PROOF_MISSING"}
    early = cross_proof
    zone = early.get("zone")
    try:
        cross_ts = int(early.get("cross_timestamp"))
        retest_ts = int(early.get("retest_timestamp"))
        cross_age = int(early.get("cross_age_bars"))
        zone_ts = int(zone.get("available_timestamp", zone.get("created_timestamp")))
        ema9, vwap = float(early.get("ema9")), float(early.get("session_vwap"))
        low, high = float(zone.get("low")), float(zone.get("high"))
        quality = float(zone.get("quality_score"))
        zone_id = str(zone.get("zone_id") or "").strip()
    except (AttributeError, TypeError, ValueError, OverflowError):
        return {"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_IDENTITY_INCOMPLETE"}

    expected_zone_direction = "BULLISH" if direction == "BUY" else "BEARISH"
    cross_id = str(early.get("cross_event_id") or "")
    if (
        early.get("status") != "ACCEPT"
        or early.get("reason") != "EARLY_INSTITUTIONAL_CROSS_CONFIRMED"
        or str(early.get("side") or "").upper() != direction
        or early.get("retest_confirmed") is not True
        or early.get("momentum_path_confirmed") is not True
        or not cross_id or not zone_id or not cross_id.endswith(f":ZONE:{zone_id}")
        or str(zone.get("direction") or "").upper() != expected_zone_direction
        or zone.get("approval") != "APPROVED"
        or not all(math.isfinite(v) for v in (ema9, vwap, low, high, quality))
        or low <= 0 or high <= low or quality < 60.0
        or cross_ts <= 0 or retest_ts <= cross_ts or zone_ts <= 0
        or zone_ts >= retest_ts or cross_age < 0 or cross_age > 2
    ):
        return {"allowed": False, "status": "WAIT", "reason": "CROSS_OR_RELATED_ZONE_NOT_AUTHORIZED"}

    try:
        rows = frame.to_dict("records")
    except Exception:
        rows = frame if isinstance(frame, (list, tuple)) else None
    if not isinstance(rows, (list, tuple)) or not rows:
        return {"allowed": False, "status": "WAIT", "reason": "CLOSED_CANDLES_UNAVAILABLE"}
    candle = rows[-1]
    try:
        o, h, l, close = (float(candle[k]) for k in ("open", "high", "low", "close"))
        candle_ts = int(candle["timestamp"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_LAST_CLOSED_CANDLE"}
    if not all(math.isfinite(v) for v in (o, h, l, close)) or h < max(o, close, l) or l > min(o, close, h):
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_LAST_CLOSED_CANDLE"}
    try:
        closed_timestamps = {int(row["timestamp"]) for row in rows}
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"allowed": False, "status": "WAIT", "reason": "CLOSED_CANDLE_TIMESTAMP_INVALID"}
    if (candle_ts != retest_ts or cross_ts not in closed_timestamps
            or zone_ts not in closed_timestamps or zone_ts >= retest_ts):
        return {"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_OR_RETEST_NOT_IN_CLOSED_CANDLE_HISTORY"}

    overlap = l <= high and h >= low
    body = abs(close - o)
    candle_range = max(h - l, 1e-12)
    if direction == "BUY":
        rejection = close > o and close > high and (min(o, close) - l) >= max(body * 0.5, candle_range * 0.12)
    else:
        rejection = close < o and close < low and (h - max(o, close)) >= max(body * 0.5, candle_range * 0.12)
    if not overlap or not rejection:
        return {"allowed": False, "status": "WAIT", "reason": "RELATED_ZONE_RETEST_REJECTION_NOT_CONFIRMED"}

    distance_zone = _distance_to_interval(current, low, high) / volatility
    cross_low, cross_high = min(ema9, vwap), max(ema9, vwap)
    distance_cross = _distance_to_interval(current, cross_low, cross_high) / volatility
    selected_anchor = (
        "CROSS_ANCHOR" if distance_cross <= cross_limit
        else "INSTITUTIONAL_ZONE" if distance_zone <= zone_limit
        else None
    )
    if selected_anchor is None:
        return {
            "allowed": False, "status": "WAIT", "reason": "ENTRY_PRICE_TOO_FAR_FROM_CROSS_AND_RELATED_ZONE",
            "cross_event_id": cross_id, "zone_id": zone_id,
            "distance_to_cross_atr": round(distance_cross, 5),
            "distance_to_zone_atr": round(distance_zone, 5),
            "max_cross_distance_atr": cross_limit, "max_zone_distance_atr": zone_limit,
        }
    return {
        "allowed": True, "status": "ACCEPT", "reason": "CROSS_ANCHORED_ZONE_RETEST_CONFIRMED",
        "cross_event_id": cross_id, "cross_timestamp": cross_ts,
        "retest_timestamp": retest_ts, "zone_id": zone_id,
        "zone_kind": str(zone.get("kind") or "INSTITUTIONAL_ZONE"),
        "zone_low": low, "zone_high": high, "zone_timestamp": zone_ts,
        "distance_to_cross_atr": round(distance_cross, 5),
        "distance_to_zone_atr": round(distance_zone, 5),
        "max_cross_distance_atr": cross_limit, "max_zone_distance_atr": zone_limit,
        "selected_anchor": selected_anchor, "quality_score": quality,
    }
