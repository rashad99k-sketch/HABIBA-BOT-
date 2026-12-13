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
    timeframe_ms: int = 900_000,
    max_entry_distance_atr: float = DEFAULT_MAX_ZONE_DISTANCE_ATR,
    max_cross_distance_atr: float = DEFAULT_MAX_CROSS_DISTANCE_ATR,
) -> Dict[str, Any]:
    """Fail closed unless a fresh cross, related-zone retest, and trigger align.

    The retest candle and trigger candle may be the same candle. If separate,
    the trigger must occur within one timeframe and close beyond the retest
    candle's extreme. Price must still be close to the exact cross anchor OR
    the exact zone bound to the same cross_event_id.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_SIDE"}
    try:
        current, volatility = float(price), float(atr)
        zone_limit, cross_limit = float(max_entry_distance_atr), float(max_cross_distance_atr)
        tf_ms = int(timeframe_ms)
    except (TypeError, ValueError, OverflowError):
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_PRICE_ATR_OR_LIMIT"}
    if not all(math.isfinite(v) for v in (current, volatility, zone_limit, cross_limit)):
        return {"allowed": False, "status": "WAIT", "reason": "NONFINITE_PRICE_ATR_OR_LIMIT"}
    if current <= 0 or volatility <= 0 or zone_limit < 0 or cross_limit < 0 or tf_ms <= 0:
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_PRICE_ATR_OR_LIMIT"}

    if not isinstance(cross_proof, Mapping):
        return {"allowed": False, "status": "WAIT", "reason": "FRESH_CROSS_PROOF_MISSING"}
    early = cross_proof
    zone = early.get("zone")
    try:
        cross_ts = int(early.get("cross_timestamp"))
        retest_ts = int(early.get("retest_timestamp"))
        trigger_ts = int(early.get("trigger_timestamp"))
        cross_age = int(early.get("cross_age_bars"))
        zone_ts = int(zone.get("available_timestamp", zone.get("created_timestamp")))
        ema9, vwap = float(early.get("ema9")), float(early.get("session_vwap"))
        low, high = float(zone.get("low")), float(zone.get("high"))
        quality = float(zone.get("quality_score"))
        zone_id = str(zone.get("zone_id") or "").strip()
        retest_anchor = str(early.get("retest_anchor") or "INSTITUTIONAL_ZONE").upper()
        retest_anchor_low = float(early.get("retest_anchor_low", low))
        retest_anchor_high = float(early.get("retest_anchor_high", high))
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
        or retest_anchor not in {"INSTITUTIONAL_ZONE", "CROSS_RETEST"}
        or (
            f":RETEST:{retest_ts}:TRIGGER:{trigger_ts}:ANCHOR:{retest_anchor}:ZONE:" not in cross_id
            if early.get("retest_anchor") else
            f":RETEST:{retest_ts}:TRIGGER:{trigger_ts}:ZONE:" not in cross_id
        )
        or str(zone.get("direction") or "").upper() != expected_zone_direction
        or zone.get("approval") != "APPROVED"
        or not all(math.isfinite(v) for v in (ema9, vwap, low, high, quality, retest_anchor_low, retest_anchor_high))
        or low <= 0 or high <= low or quality < 60.0
        or retest_anchor_low <= 0 or retest_anchor_high <= retest_anchor_low
        or cross_ts <= 0 or not (cross_ts < retest_ts <= trigger_ts)
        or zone_ts <= 0 or zone_ts >= retest_ts
        or cross_age < 0 or cross_age > 2
        or trigger_ts - retest_ts > tf_ms
    ):
        return {"allowed": False, "status": "WAIT", "reason": "CROSS_OR_RELATED_ZONE_NOT_AUTHORIZED"}

    try:
        rows = frame.to_dict("records")
    except Exception:
        rows = frame if isinstance(frame, (list, tuple)) else None
    if not isinstance(rows, (list, tuple)) or not rows:
        return {"allowed": False, "status": "WAIT", "reason": "CLOSED_CANDLES_UNAVAILABLE"}
    try:
        closed_timestamps = {int(row["timestamp"]) for row in rows}
        retest_candle = next(row for row in rows if int(row["timestamp"]) == retest_ts)
        trigger_candle = rows[-1]
        trigger_row_ts = int(trigger_candle["timestamp"])
        ro, rh, rl, rc = (float(retest_candle[k]) for k in ("open", "high", "low", "close"))
        to, th, tl, tc = (float(trigger_candle[k]) for k in ("open", "high", "low", "close"))
    except (StopIteration, KeyError, TypeError, ValueError, OverflowError):
        return {"allowed": False, "status": "WAIT", "reason": "CLOSED_CANDLE_TIMESTAMP_INVALID"}
    if (
        cross_ts not in closed_timestamps or zone_ts not in closed_timestamps
        or retest_ts not in closed_timestamps or trigger_ts not in closed_timestamps
        or trigger_row_ts != trigger_ts
        or not all(math.isfinite(v) for v in (ro, rh, rl, rc, to, th, tl, tc))
    ):
        return {"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_RETEST_OR_TRIGGER_NOT_CLOSED"}
    if rh < max(ro, rc, rl) or rl > min(ro, rc, rh) or th < max(to, tc, tl) or tl > min(to, tc, th):
        return {"allowed": False, "status": "WAIT", "reason": "INVALID_CLOSED_CANDLE"}

    retest_body = abs(rc - ro)
    retest_range = max(rh - rl, 1e-12)
    retest_tolerance = 0.15 * volatility
    retest_low, retest_high = (
        (low, high) if retest_anchor == "INSTITUTIONAL_ZONE"
        else (retest_anchor_low, retest_anchor_high)
    )
    # Match the analyzer's ATR-scaled touch tolerance at the final boundary.
    overlap = (
        rl <= retest_high + retest_tolerance
        and rh >= retest_low - retest_tolerance
    )
    zone_intersects = (
        rl <= high + retest_tolerance
        and rh >= low - retest_tolerance
    )
    deep_zone_break = (
        zone_intersects and rl < low - retest_tolerance
        if direction == "BUY"
        else zone_intersects and rh > high + retest_tolerance
    )
    if direction == "BUY":
        rejection = (
            rc > ro and rc > retest_high
            and (min(ro, rc) - rl) >= max(retest_body * 0.5, retest_range * 0.12)
        )
        trigger_confirmed = trigger_ts == retest_ts or (tc > to and tc > rh)
    else:
        rejection = (
            rc < ro and rc < retest_low
            and (rh - max(ro, rc)) >= max(retest_body * 0.5, retest_range * 0.12)
        )
        trigger_confirmed = trigger_ts == retest_ts or (tc < to and tc < rl)
    if not overlap or not rejection or (retest_anchor == "CROSS_RETEST" and deep_zone_break):
        reason = (
            "RELATED_ZONE_RETEST_REJECTION_NOT_CONFIRMED"
            if retest_anchor == "INSTITUTIONAL_ZONE"
            else "CROSS_BAND_RETEST_REJECTION_NOT_CONFIRMED"
        )
        return {"allowed": False, "status": "WAIT", "reason": reason}
    if not trigger_confirmed:
        return {"allowed": False, "status": "WAIT", "reason": "POST_RETEST_TRIGGER_PENDING"}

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
        "retest_timestamp": retest_ts, "trigger_timestamp": trigger_ts,
        "zone_id": zone_id, "zone_kind": str(zone.get("kind") or "INSTITUTIONAL_ZONE"),
        "zone_low": low, "zone_high": high, "zone_timestamp": zone_ts,
        "retest_anchor": retest_anchor,
        "retest_anchor_low": retest_anchor_low, "retest_anchor_high": retest_anchor_high,
        "distance_to_cross_atr": round(distance_cross, 5),
        "distance_to_zone_atr": round(distance_zone, 5),
        "max_cross_distance_atr": cross_limit, "max_zone_distance_atr": zone_limit,
        "selected_anchor": selected_anchor, "quality_score": quality,
    }
