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
    lifecycle_status = str(
        raw_zone.get("lifecycle_status") or raw_zone.get("status") or ""
    ).strip().upper()
    invalidated = (
        _bool(raw_zone.get("invalidated"))
        or lifecycle_status in {"INVALIDATED", "EXPIRED", "CONSUMED", "CONSUMED_OR_DAMAGED"}
        or _zone_invalidated(direction, low, high, rows, formation_ts)
    )
    # Explicit exhaustion/fully-filled lifecycle states are hard rejections,
    # even when other historical evidence would otherwise produce a high score.
    exhausted = (
        _bool(raw_zone.get("exhausted"))
        or lifecycle_status in {"EXHAUSTED", "FULLY_FILLED"}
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
    if (tests is not None and tests >= 3) or exhausted: warnings.append("zone may be exhausted")
    if not rejected and retested: warnings.append("simple touch or wick is not confirmation")
    if _bool(raw_zone.get("opposing_momentum")): warnings.append("opposing momentum developing")
    if _bool(raw_zone.get("consolidating")): warnings.append("price consolidating inside/near zone")
    if failed_attempts: warnings.append(f"{failed_attempts} verified failed attempt(s) around this zone")
    if invalidated:
        classification, trade_quality, status = "INVALIDATED", "LOW_QUALITY", "INVALIDATED"
    elif exhausted:
        classification, trade_quality, status = "EXHAUSTED", "LOW_QUALITY", "EXHAUSTED"
    elif score >= 70:
        classification, trade_quality, status = ("STRONG BULLISH" if direction == "BUY" else "STRONG BEARISH"), "NORMAL_TRADE_QUALITY", "VALID"
    elif score >= 50:
        classification, trade_quality, status = ("MODERATE BULLISH" if direction == "BUY" else "MODERATE BEARISH"), "SCALP_QUALITY", "VALID"
    else:
        classification, trade_quality, status = "WEAK / EXHAUSTED", "LOW_QUALITY", "VALID"
    return {
        "status": status, "zone_id": str(raw_zone.get("zone_id") or ""), "side": direction,
        "zone_source": str(raw_zone.get("source") or raw_zone.get("provider") or raw_zone.get("kind") or raw_zone.get("type") or "").strip().upper(),
        "zone_kind": str(raw_zone.get("kind") or raw_zone.get("type") or "").strip().upper(),
        "zone_low": low, "zone_high": high, "zone_exhausted": exhausted,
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
    elif quality.get("status") == "EXHAUSTED":
        result.update({"allowed": False, "status": "REJECT", "reason": "CROSS_ZONE_QUALITY_EXHAUSTED"})
    elif _num(quality.get("score")) is None or float(quality.get("score", 0)) < 50:
        result.update({"allowed": False, "status": "REJECT", "reason": "CROSS_ZONE_QUALITY_WEAK_OR_EXHAUSTED"})
    elif quality.get("status") != "VALID" or quality.get("classification") not in {"STRONG BULLISH", "STRONG BEARISH"}:
        result.update({"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_NOT_VALID_STRONG"})
    elif float(quality.get("score", 0)) < 70:
        result.update({"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_QUALITY_MODERATE_WAIT"})
    elif quality.get("retest_quality") != "STRONG":
        result.update({"allowed": False, "status": "WAIT", "reason": "CROSS_ZONE_RETEST_QUALITY_NOT_CONFIRMED"})
    return result


def evaluate_watchlist_zone_quality(
    side: str,
    zone: Any,
    candles: Any,
    *,
    strength_scale: float = 10.0,
    crossover: Any = None,
    retest: Any = None,
    as_of_timestamp: Any = None,
) -> Dict[str, Any]:
    """Score one visible market zone without changing any entry authorization.

    This is a presentation/diagnostic profile. The canonical crossover evaluator
    and its thresholds remain untouched. Unknown inputs earn zero and remain
    explicitly visible in the evidence map.
    """
    raw = dict(zone) if isinstance(zone, Mapping) else {}
    base = evaluate_zone_quality(
        side, raw, candles, crossover=crossover, retest=retest,
        as_of_timestamp=as_of_timestamp,
    )
    scale = _num(strength_scale)
    strength_raw = _num(raw.get("strength"))
    strength_100 = (
        max(0.0, min(100.0, strength_raw / scale * 100.0))
        if strength_raw is not None and scale is not None and scale > 0 else None
    )
    origin_points = int(round(15.0 * strength_100 / 100.0)) if strength_100 is not None else 0

    base_evidence = base.get("evidence") if isinstance(base.get("evidence"), Mapping) else {}
    def confirmed(key: str) -> bool:
        item = base_evidence.get(key)
        return bool(isinstance(item, Mapping) and item.get("confirmed") is True)

    displacement = 10 if confirmed("directional_displacement") else 0
    structure = 15 if confirmed("bos_choch") else 0
    liquidity = 10 if confirmed("liquidity_sweep") else 0
    imbalance = 10 if confirmed("fvg_imbalance") else 0
    freshness = 10 if confirmed("zone_freshness") else 0
    retest_points = 10 if confirmed("retest_rejection") else 0
    volume = 10 if confirmed("volume_confirmation") else 0

    penetration_raw = _num(raw.get("penetration_pct_raw"))
    fill_raw = _num(raw.get("fill_pct"))
    if fill_raw is None:
        fill_raw = _num(raw.get("mitigation_pct"))
    if fill_raw is None:
        fill_raw = penetration_raw
    fill = max(0.0, min(100.0, fill_raw)) if fill_raw is not None else None
    mitigation_overflow = bool(
        raw.get("mitigation_overflow") is True
        or (fill_raw is not None and fill_raw > 100.0)
        or (penetration_raw is not None and penetration_raw > 100.0)
    )
    mitigation = (5 if fill is not None and fill <= 15 else
                  4 if fill is not None and fill <= 35 else
                  2 if fill is not None and fill <= 60 else
                  1 if fill is not None and fill < 100 else 0)

    distance = _num(raw.get("distance_atr"))
    distance_points = (5 if distance is not None and distance <= 0.5 else
                       3 if distance is not None and distance <= 1.0 else
                       1 if distance is not None and distance <= 1.5 else 0)

    points = {
        "origin_strength": origin_points,
        "directional_displacement": displacement,
        "bos_choch": structure,
        "liquidity_sweep": liquidity,
        "fvg_imbalance": imbalance,
        "zone_freshness": freshness,
        "retest_rejection": retest_points,
        "volume_confirmation": volume,
        "mitigation_health": mitigation,
        "distance_atr": distance_points,
    }
    # A proximity-only number is not a quality assessment. Distinguish a
    # genuinely weak zone from one whose source/lifecycle evidence is absent.
    assessable_fields = (
        "strength", "formation_timestamp", "zone_created_timestamp",
        "created_timestamp", "origin_timestamp", "available_timestamp",
        "test_count", "interaction_tests", "fresh", "fill_pct",
        "mitigation_pct", "penetration_pct_raw", "displacement_confirmed", "bos_confirmed",
        "choch_confirmed", "liquidity_sweep_confirmed", "fvg_confirmed",
        "imbalance_confirmed", "volume_confirmed", "reaction_atr",
    )
    has_assessable_data = any(raw.get(key) is not None for key in assessable_fields)
    score = int(max(0, min(100, sum(points.values())))) if has_assessable_data else None
    lifecycle = str(raw.get("status") or "").upper()
    invalid_lifecycle = lifecycle in {
        "INVALIDATED", "EXPIRED", "CONSUMED", "CONSUMED_OR_DAMAGED",
    }
    invalidated = bool(base.get("invalidated") or invalid_lifecycle or raw.get("invalidated") is True)
    exhausted = bool(base.get("zone_exhausted") is True or raw.get("exhausted") is True
                     or lifecycle == "EXHAUSTED")
    if invalidated:
        classification, status = "INVALIDATED", "INVALIDATED"
    elif exhausted:
        classification, status = "EXHAUSTED", "EXHAUSTED"
    elif score is None:
        classification, status = "UNRATED", "INSUFFICIENT_DATA"
    elif score >= 85:
        classification, status = "VERY STRONG", "VALID"
    elif score >= 70:
        classification, status = "STRONG", "VALID"
    elif score >= 55:
        classification, status = "MODERATE", "VALID"
    else:
        classification, status = "WEAK", "VALID"

    explanations = {
        "origin_strength": (
            f"source strength {strength_100:.1f}/100"
            if strength_100 is not None else "source strength unavailable"
        ),
        "directional_displacement": "directional displacement confirmed" if displacement else "no verified directional displacement",
        "bos_choch": "directional BOS/CHOCH confirmed" if structure else "directional BOS/CHOCH not confirmed",
        "liquidity_sweep": "matching liquidity sweep confirmed" if liquidity else "matching liquidity sweep not confirmed",
        "fvg_imbalance": "matching unfilled imbalance confirmed" if imbalance else "matching FVG/imbalance not confirmed",
        "zone_freshness": "fresh zone with no more than one verified retest" if freshness else "freshness not proven",
        "retest_rejection": "closed-candle rejection confirmed" if retest_points else "closed-candle rejection not confirmed",
        "volume_confirmation": "directional volume confirmed" if volume else "directional volume not confirmed",
        "mitigation_health": (
            f"zone fill {fill:g}% (raw penetration {penetration_raw:g}%)"
            if fill is not None and penetration_raw is not None and mitigation_overflow else
            f"zone fill {fill:g}%" if fill is not None else "mitigation data unavailable"
        ),
        "distance_atr": f"distance {distance:g} ATR" if distance is not None else "distance unavailable",
    }
    evidence = {
        key: {"points": value, "max_points": maximum, "explanation": explanations[key]}
        for key, value, maximum in (
            ("origin_strength", origin_points, 15),
            ("directional_displacement", displacement, 10),
            ("bos_choch", structure, 15),
            ("liquidity_sweep", liquidity, 10),
            ("fvg_imbalance", imbalance, 10),
            ("zone_freshness", freshness, 10),
            ("retest_rejection", retest_points, 10),
            ("volume_confirmation", volume, 10),
            ("mitigation_health", mitigation, 5),
            ("distance_atr", distance_points, 5),
        )
    }
    warnings = list(base.get("warnings") or [])
    if raw.get("strength") is None:
        warnings.append("source strength unavailable; origin points not credited")
    if distance is None:
        warnings.append("distance unavailable; proximity points not credited")
    if fill is None:
        warnings.append("mitigation data unavailable; mitigation points not credited")
    if mitigation_overflow:
        warnings.append("raw penetration exceeded zone depth; displayed fill capped at 100%; not an invalidation by itself")
    if invalidated:
        warnings.append("zone lifecycle is invalidated/consumed")
    if exhausted:
        warnings.append("zone lifecycle is exhausted")

    base_retest = base.get("retest_quality", "NOT_CONFIRMED")
    historical_retest = bool((invalidated or exhausted) and base_retest in {"STRONG", "MODERATE"})
    displayed_retest = "HISTORICAL_RETEST" if historical_retest else base_retest
    return {
        "status": status, "score": score, "classification": classification,
        "side": str(side or "").upper(), "zone_id": str(raw.get("zone_id") or ""),
        "exhausted": exhausted,
        "trade_quality": "NORMAL_TRADE_QUALITY" if score is not None and score >= 70 and not invalidated and not exhausted else
                         "SCALP_QUALITY" if score is not None and score >= 55 and not invalidated and not exhausted else "LOW_QUALITY",
        "points": points, "evidence": evidence, "warnings": list(dict.fromkeys(warnings)),
        "retest_quality": displayed_retest, "retest_was_historical": historical_retest,
        "zone_tests": base.get("zone_tests"), "invalidated": invalidated,
        "source_strength_100": round(strength_100, 2) if strength_100 is not None else None,
        "source_strength_raw": strength_raw,
        "source_strength_raw_scale": scale,
        "fill_pct": round(fill, 2) if fill is not None else None,
        "penetration_pct_raw": round(penetration_raw, 2) if penetration_raw is not None else (
            round(fill_raw, 2) if fill_raw is not None else None
        ),
        "mitigation_overflow": mitigation_overflow,
        "entry_gate_score": base.get("score"),
    }
