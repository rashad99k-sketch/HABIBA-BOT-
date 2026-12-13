"""Explainable, execution-free crossover-zone quality evaluator.

The evaluator is observational metadata. It never authorizes an entry, changes a
stop/target, or mutates strategy state. All candle evidence is restricted to
closed candles at the supplied as-of timestamp.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence

WEIGHTS = {
    "directional_displacement": 15,
    "bos_choch": 15,
    "liquidity_sweep": 10,
    "fvg_imbalance": 10,
    "zone_freshness": 15,
    "retest_rejection": 15,
    "volume_confirmation": 10,
    "higher_timeframe_alignment": 5,
    "opposing_structure_room": 5,
}


def _num(value: Any) -> Optional[float]:
    try:
        result = float(value)
        return result if isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _bool(value: Any) -> bool:
    return value is True or (isinstance(value, (int, float)) and value == 1)


def _closed_rows(candles: Any, cutoff: Optional[float]) -> list[Dict[str, float]]:
    """Normalize closed OHLC rows and discard future/unusable observations."""
    if hasattr(candles, "to_dict"):
        try:
            candles = candles.to_dict("records")
        except Exception:
            return []
    if not isinstance(candles, (list, tuple)):
        return []
    rows = []
    for raw in candles:
        if not isinstance(raw, Mapping):
            continue
        # An explicit unfinished marker is never evidence. Missing marker means
        # the caller's frame is already the closed-candle frame.
        if raw.get("closed") is False or raw.get("is_closed") is False:
            continue
        values = {key: _num(raw.get(key)) for key in ("timestamp", "open", "high", "low", "close")}
        if any(value is None for value in values.values()):
            continue
        if cutoff is not None and values["timestamp"] > cutoff:
            continue
        if values["low"] <= 0 or values["high"] < max(values["open"], values["close"], values["low"]):
            continue
        if values["low"] > min(values["open"], values["close"], values["high"]):
            continue
        rows.append(values)
    rows.sort(key=lambda row: row["timestamp"])
    return rows


def _evidence(value: Any, yes: str, no: str = "not confirmed") -> Dict[str, Any]:
    confirmed = _bool(value)
    return {"confirmed": confirmed, "points": yes if confirmed else no}


def _zone_invalidated(
    side: str, low: float, high: float, rows: Sequence[Mapping[str, float]],
    formation_timestamp: Optional[float],
) -> bool:
    # Without a known formation time, historical candles cannot safely invalidate
    # a zone whose lifecycle start is unknown.
    if formation_timestamp is None:
        return False
    for row in rows:
        if row["timestamp"] <= formation_timestamp:
            continue
        close = row["close"]
        if side == "BUY" and close < low:
            return True
        if side == "SELL" and close > high:
            return True
    return False


def _infer_retest(
    side: str, low: float, high: float, rows: Sequence[Mapping[str, float]],
    retest: Mapping[str, Any], crossover: Mapping[str, Any],
) -> tuple[bool, bool, str]:
    """Use only the exact closed candle identified by retest timestamp and cross identity."""
    retest_ts = _num(retest.get("timestamp"))
    if retest_ts is None:
        return False, False, "retest timestamp missing"
    cross_id = str(crossover.get("cross_event_id") or crossover.get("event_id") or "")
    retest_id = str(retest.get("cross_event_id") or retest.get("event_id") or "")
    if cross_id and retest_id != cross_id:
        return False, False, "retest crossover identity mismatch"
    candle = next((row for row in rows if row["timestamp"] == retest_ts), None)
    if candle is None:
        return False, False, "identified retest candle is not a closed candle"
    touched = candle["low"] <= high and candle["high"] >= low
    if not touched:
        return False, False, "identified retest candle did not touch the zone"
    if side == "BUY":
        rejected = candle["close"] > candle["open"] and candle["close"] > high
    else:
        rejected = candle["close"] < candle["open"] and candle["close"] < low
    if not rejected:
        return True, False, "retest candle touched/wicked but did not close directionally"
    return True, True, "identified closed retest candle rejected the zone"


def evaluate_zone_quality(
    side: str,
    zone: Any,
    candles: Any,
    *,
    crossover: Any = None,
    retest: Any = None,
    higher_timeframe: Any = None,
    opposing_structure: Any = None,
    crossover_history: Any = None,
    trade_history: Any = None,
    as_of_timestamp: Any = None,
) -> Dict[str, Any]:
    """Evaluate a supply/demand zone at crossover and again at retest.

    Evidence may be supplied as explicit booleans on ``zone``/``crossover`` or
    inferred conservatively from closed candles. Missing evidence earns zero.
    ``trade_history`` only counts outcomes explicitly marked failed/lost/stop.
    """
    direction = str(side or "").upper()
    raw_zone = zone if isinstance(zone, Mapping) else {}
    low, high = _num(raw_zone.get("low")), _num(raw_zone.get("high"))
    if direction not in {"BUY", "SELL"} or low is None or high is None or not 0 < low < high:
        return {"status": "INSUFFICIENT_DATA", "classification": "UNKNOWN", "score": 0,
                "trade_quality": "LOW_QUALITY", "warnings": ["invalid zone or side"],
                "evidence": {}, "zone_id": None}
    cross = crossover if isinstance(crossover, Mapping) else {}
    retest_data = retest if isinstance(retest, Mapping) else {}
    cutoff = _num(as_of_timestamp)
    if cutoff is None:
        cutoff = _num(retest_data.get("timestamp")) or _num(cross.get("timestamp"))
    rows = _closed_rows(candles, cutoff)
    formation_ts = next((_num(raw_zone.get(key)) for key in (
        "formation_timestamp", "zone_created_timestamp", "created_timestamp",
        "origin_timestamp", "created_at_timestamp", "available_timestamp"
    ) if _num(raw_zone.get(key)) is not None), None)
    invalidated = _bool(raw_zone.get("invalidated")) or _zone_invalidated(
        direction, low, high, rows, formation_ts
    )

    # Reject BOS/CHOCH evidence that explicitly conflicts with the trade direction.
    expected_structure = "BULLISH" if direction == "BUY" else "BEARISH"
    structure_direction = str(
        raw_zone.get("structure_direction") or cross.get("structure_direction")
        or raw_zone.get("bos_direction") or raw_zone.get("choch_direction")
        or cross.get("bos_direction") or cross.get("choch_direction") or ""
    ).upper()
    opposite_structure = (
        _bool(raw_zone.get("bos_bearish" if direction == "BUY" else "bos_bullish"))
        or _bool(raw_zone.get("choch_bearish" if direction == "BUY" else "choch_bullish"))
        or _bool(cross.get("bos_bearish" if direction == "BUY" else "bos_bullish"))
        or _bool(cross.get("choch_bearish" if direction == "BUY" else "choch_bullish"))
        or ("BEARISH" if direction == "BUY" else "BULLISH") in structure_direction
    )
    bos_flag = (
        _bool(raw_zone.get("bos_confirmed")) or _bool(raw_zone.get("choch_confirmed"))
        or _bool(cross.get("bos_confirmed")) or _bool(cross.get("choch_confirmed"))
        or _bool(raw_zone.get("bos_bullish" if direction == "BUY" else "bos_bearish"))
        or _bool(raw_zone.get("choch_bullish" if direction == "BUY" else "choch_bearish"))
        or _bool(cross.get("bos_bullish" if direction == "BUY" else "bos_bearish"))
        or _bool(cross.get("choch_bullish" if direction == "BUY" else "choch_bearish"))
    )
    bos = bool(bos_flag and not opposite_structure and (
        not structure_direction or expected_structure in structure_direction
    ))

    # Do not infer positive institutional evidence from a moving average shape.
    displacement = _bool(raw_zone.get("displacement_confirmed")) or _bool(cross.get("displacement_confirmed"))
    sweep = _bool(raw_zone.get("liquidity_sweep_confirmed")) or _bool(cross.get("liquidity_sweep_confirmed"))
    fvg = _bool(raw_zone.get("fvg_confirmed")) or _bool(raw_zone.get("imbalance_confirmed")) or _bool(cross.get("fvg_confirmed"))
    volume_direction = str(raw_zone.get("volume_direction") or cross.get("volume_direction") or "").upper()
    volume = (
        (_bool(raw_zone.get("volume_confirmed")) or _bool(cross.get("volume_confirmed")))
        and volume_direction in {expected_structure, direction}
    )
    htf_direction = str(
        (higher_timeframe or {}).get("direction", "") if isinstance(higher_timeframe, Mapping) else ""
    ).upper()
    htf_aligned_flag = _bool((higher_timeframe or {}).get("aligned")) if isinstance(higher_timeframe, Mapping) else _bool(raw_zone.get("higher_timeframe_aligned"))
    htf = (
        (_bool(raw_zone.get("higher_timeframe_aligned")) or htf_aligned_flag)
        and (not htf_direction or htf_direction == expected_structure or htf_direction == direction)
    )
    room = _bool(raw_zone.get("opposing_room_confirmed")) or _bool((opposing_structure or {}).get("sufficient_room")) if isinstance(opposing_structure, Mapping) else _bool(raw_zone.get("opposing_room_confirmed"))

    tests_value = _num(raw_zone.get("test_count"))
    if tests_value is None:
        tests_value = _num(raw_zone.get("interaction_tests"))
    tests = int(tests_value) if tests_value is not None and tests_value >= 0 else None
    fresh = raw_zone.get("fresh")
    freshness = (
        tests is not None and _bool(fresh) and tests <= 1
        and not _bool(raw_zone.get("exhausted"))
    )
    retested, rejected, retest_reason = _infer_retest(
        direction, low, high, rows, retest_data, cross
    )
    failed_attempts = 0
    if isinstance(trade_history, (list, tuple)):
        for item in trade_history:
            if isinstance(item, Mapping) and str(item.get("zone_id") or "") == str(raw_zone.get("zone_id") or "") and str(item.get("side") or "").upper() == direction:
                outcome = str(item.get("outcome") or item.get("status") or "").upper()
                if outcome in {"LOSS", "LOST", "STOP", "STOPPED_OUT", "FAILED"} or item.get("failed") is True:
                    failed_attempts += 1
    history_items = [item for item in crossover_history or () if isinstance(item, Mapping)] if isinstance(crossover_history, (list, tuple)) else []
    same_attempts = [item for item in history_items if str(item.get("zone_id") or "") == str(raw_zone.get("zone_id") or "") and str(item.get("side") or "").upper() == direction]
    latest_id = str(cross.get("event_id") or cross.get("cross_event_id") or "")
    is_new = bool(latest_id) and not any(str(item.get("event_id") or item.get("cross_event_id") or "") == latest_id for item in same_attempts)

    evidence = {
        "directional_displacement": {"confirmed": displacement, "points": 15 if displacement else 0, "explanation": "confirmed directional displacement" if displacement else "no confirmed displacement"},
        "bos_choch": {"confirmed": bos, "points": 15 if bos else 0, "explanation": "BOS/CHOCH confirmed" if bos else "BOS/CHOCH not confirmed"},
        "liquidity_sweep": {"confirmed": sweep, "points": 10 if sweep else 0, "explanation": "liquidity sweep confirmed" if sweep else "liquidity sweep not confirmed"},
        "fvg_imbalance": {"confirmed": fvg, "points": 10 if fvg else 0, "explanation": "valid FVG/imbalance" if fvg else "valid FVG/imbalance not confirmed"},
        "zone_freshness": {"confirmed": freshness, "points": 15 if freshness else 0, "explanation": f"{tests} prior zone tests" if tests is not None else "zone test count unknown"},
        "retest_rejection": {"confirmed": rejected, "points": 15 if rejected else 0, "explanation": retest_reason},
        "volume_confirmation": {"confirmed": volume, "points": 10 if volume else 0, "explanation": "directional volume supports move" if volume else "supportive volume not confirmed"},
        "higher_timeframe_alignment": {"confirmed": htf, "points": 5 if htf else 0, "explanation": "higher timeframe agrees" if htf else "higher timeframe alignment missing"},
        "opposing_structure_room": {"confirmed": room, "points": 5 if room else 0, "explanation": "sufficient room before opposing structure/liquidity" if room else "opposing structure/liquidity room not confirmed"},
    }
    score = int(sum(item["points"] for item in evidence.values()))
    warnings = []
    if tests is None: warnings.append("zone test count unknown; freshness not credited")
    if tests is not None and tests >= 2: warnings.append("repeated zone tests")
    if (tests is not None and tests >= 3) or _bool(raw_zone.get("exhausted")): warnings.append("zone may be exhausted")
    if not rejected and retested: warnings.append("simple touch or wick is not confirmation")
    if _bool(raw_zone.get("opposing_momentum")): warnings.append("opposing momentum developing")
    if _bool(raw_zone.get("consolidating")): warnings.append("price consolidating inside/near zone")
    if failed_attempts: warnings.append(f"{failed_attempts} verified failed attempt(s) around this zone")
    if invalidated:
        classification, trade_quality, status = "INVALIDATED", "LOW_QUALITY", "INVALIDATED"
    elif score >= 70:
        classification, trade_quality, status = ("STRONG BULLISH" if direction == "BUY" else "STRONG BEARISH"), "NORMAL_TRADE_QUALITY", "VALID"
    elif score >= 50:
        classification, trade_quality, status = ("MODERATE BULLISH" if direction == "BUY" else "MODERATE BEARISH"), "SCALP_QUALITY", "VALID"
    else:
        classification, trade_quality, status = "WEAK / EXHAUSTED", "LOW_QUALITY", "VALID"
    return {
        "status": status, "zone_id": str(raw_zone.get("zone_id") or ""), "side": direction,
        "zone_type": "DEMAND" if direction == "BUY" else "SUPPLY", "score": score,
        "crossover": "CONFIRMED" if cross.get("status") == "ACCEPT" else "NOT_CONFIRMED",
        "crossover_event_id": str(cross.get("event_id") or cross.get("cross_event_id") or ""),
        "crossover_timestamp": _num(cross.get("timestamp") or cross.get("cross_timestamp")),
        "classification": classification, "trade_quality": trade_quality,
        "retest_quality": "STRONG" if rejected else "MODERATE" if retested else "NOT_CONFIRMED",
        "invalidated": invalidated, "evidence": evidence, "warnings": warnings,
        "zone_tests": tests, "zone_formation_timestamp": formation_ts,
        "verified_failed_attempts": failed_attempts,
        "previous_crossover_attempts": len(same_attempts), "latest_crossover_is_new": is_new,
        "retest_evaluated_on_closed_candles": bool(rows),
    }


def apply_crossover_quality_gate(existing_gate: Any, quality: Any) -> Dict[str, Any]:
    """Apply quality policy to the existing EMA/VWAP gate only.

    This helper never changes independent setup gates. A strong zone with a
    confirmed retest preserves the existing gate decision; weaker or invalid
    quality can only downgrade it to WAIT or REJECT.
    """
    result = dict(existing_gate) if isinstance(existing_gate, Mapping) else {
        "allowed": False, "status": "WAIT", "reason": "CROSS_GATE_MISSING"
    }
    result["zone_quality"] = quality
    if not isinstance(quality, Mapping):
        result.update({"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_QUALITY_MISSING"})
        return result
    if quality.get("status") == "INVALIDATED" or quality.get("invalidated") is True:
        result.update({"allowed": False, "status": "REJECT", "reason": "CROSS_ZONE_QUALITY_INVALIDATED"})
    elif _num(quality.get("score")) is None or float(quality.get("score", 0)) < 50:
        result.update({"allowed": False, "status": "REJECT", "reason": "CROSS_ZONE_QUALITY_WEAK_OR_EXHAUSTED"})
    elif quality.get("status") != "VALID" or quality.get("classification") not in {"STRONG BULLISH", "STRONG BEARISH"}:
        result.update({"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_NOT_VALID_STRONG"})
    elif float(quality.get("score", 0)) < 70:
        result.update({"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_QUALITY_MODERATE_WAIT"})
    elif quality.get("retest_quality") != "STRONG":
        result.update({"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_RETEST_QUALITY_NOT_CONFIRMED"})
    return result