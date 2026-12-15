"""Market structure lifecycle intelligence for GGP.

Pure, deterministic, execution-free classifiers.  This module describes the
state of a reference price zone; it never places, modifies, or cancels orders.
Only completed OHLCV candles can confirm a structural event.  Missing or stale
inputs fail closed to UNKNOWN/INSUFFICIENT_DATA.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from enum import Enum
from math import isfinite
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple


class TradingMode(str, Enum):
    SCALP = "SCALP"
    TREND = "TREND"
    SNIPER = "SNIPER"
    UNCLASSIFIED = "UNCLASSIFIED"


class EntryBehavior(str, Enum):
    PULLBACK = "PULLBACK"
    MICRO_PULLBACK = "MICRO_PULLBACK"
    RETEST = "RETEST"
    WAIT_FOR_STRUCTURE = "WAIT_FOR_STRUCTURE"


class ZoneEvent(str, Enum):
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    INSIDE_ZONE = "INSIDE_ZONE"
    APPROACHING = "APPROACHING"
    WICK_SWEEP = "WICK_SWEEP"
    BREAKOUT_PENDING = "BREAKOUT_PENDING"
    BREAKOUT_CONFIRMED = "BREAKOUT_CONFIRMED"
    BREAKOUT_RETEST = "BREAKOUT_RETEST"
    FAILED_BREAKOUT = "FAILED_BREAKOUT"
    ACCEPTED_ABOVE = "ACCEPTED_ABOVE"
    ACCEPTED_BELOW = "ACCEPTED_BELOW"
    STRUCTURE_WEAKENING = "STRUCTURE_WEAKENING"
    THESIS_INVALIDATED = "THESIS_INVALIDATED"


@dataclass(frozen=True)
class IntelligenceDecision:
    mode: str
    entry_behavior: str
    zone_event: str
    confidence: float
    reference_level: Optional[float]
    reference_low: Optional[float]
    reference_high: Optional[float]
    reason_codes: Tuple[str, ...]
    confirmed: bool
    source_timestamp: Optional[int]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _num(value: Any) -> Optional[float]:
    try:
        result = float(value)
        return result if isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _normalize_reason_codes(value: Any, *, source: str) -> Tuple[str, ...]:
    """Normalize classifier reason output at the intelligence boundary.

    Classifiers are expected to return tuples of strings. Accept a legacy
    single string as one reason so a contract drift cannot crash watchlist
    analysis; reject all other malformed shapes rather than hiding them.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,) if value else ()
    if isinstance(value, (tuple, list)):
        if any(not isinstance(item, str) for item in value):
            raise TypeError(f"{source} must contain only strings")
        return tuple(item for item in value if item)
    if isinstance(value, set):
        if any(not isinstance(item, str) for item in value):
            raise TypeError(f"{source} must contain only strings")
        return tuple(sorted(item for item in value if item))
    raise TypeError(
        f"{source} must be str, tuple, list, set, or None; "
        f"got {type(value).__name__}"
    )


def classify_trading_mode(*, regime: str = "UNKNOWN", adx: Any = None,
                          continuation_probability: Any = None,
                          liquidity_quality: str = "UNKNOWN",
                          displacement_atr: Any = None,
                          sweep_confirmed: bool = False,
                          mss_confirmed: bool = False,
                          causal_zone_valid: bool = False,
                          data_quality: str = "UNKNOWN") -> Tuple[str, float, Tuple[str, ...]]:
    """Conservative mode label; no mode grants entry permission by itself."""
    reasons = []
    if str(data_quality).upper() not in {"VALID", "VALID_CLOSED_CANDLES", "FRESH"}:
        return TradingMode.UNCLASSIFIED.value, 0.0, ("data_quality_not_confirmed",)
    regime = str(regime or "UNKNOWN").upper()
    adx_v, cont, disp = _num(adx), _num(continuation_probability), _num(displacement_atr)

    # Sniper is a structural setup class, not a high score shortcut.
    if sweep_confirmed and mss_confirmed and causal_zone_valid:
        return TradingMode.SNIPER.value, 0.90, ("liquidity_sweep", "mss_confirmed", "causal_zone_valid")

    if regime in {"STRONG_TREND", "VERY_STRONG", "STRONG_TRENDING", "EXPANSION", "TREND",
                  "TREND_CONTINUATION", "EMA20_PULLBACK", "EMA50_DEEP_PULLBACK"} and (
        adx_v is not None and adx_v >= 22 and cont is not None and cont >= 0.60
    ):
        return TradingMode.TREND.value, 0.82, ("directional_regime", "adx_confirmed", "continuation_confirmed")

    if regime in {"RANGE", "CHOPPY", "COMPRESSION", "RANGE_CHOP", "RANGE_OR_UNCLEAR"} and (
        adx_v is not None and adx_v < 22 and cont is not None and cont < 0.60
        and str(liquidity_quality).upper() in {"GOOD", "ADEQUATE", "HIGH"}
    ):
        return TradingMode.SCALP.value, 0.72, ("range_regime", "weak_trend_strength", "liquidity_adequate")

    if disp is not None and disp >= 1.2 and cont is not None and cont >= 0.65:
        return TradingMode.TREND.value, 0.68, ("impulse_and_continuation")

    return TradingMode.UNCLASSIFIED.value, 0.0, ("mode_not_proven",)


def classify_entry_behavior(*, setup_type: str = "", regime: str = "UNKNOWN",
                            sweep_confirmed: bool = False, mss_confirmed: bool = False,
                            bos_level: Any = None, causal_zone_valid: bool = False,
                            displacement_atr: Any = None, continuation_probability: Any = None,
                            volatility_atr: Any = None) -> Tuple[str, float, Tuple[str, ...]]:
    """Choose one immutable primary wait behavior for a setup event."""
    setup = str(setup_type or "").upper()
    bos = _num(bos_level)
    disp, cont, vol = _num(displacement_atr), _num(continuation_probability), _num(volatility_atr)

    # A BOS price alone is not proof that this setup requires a retest.
    # Require an explicit setup label, or a confirmed sweep -> MSS sequence.
    if "RETEST" in setup and (mss_confirmed or bos is not None):
        return EntryBehavior.RETEST.value, 0.82, ("break_structure_reference", "retest_required")

    if sweep_confirmed and mss_confirmed and causal_zone_valid:
        return EntryBehavior.RETEST.value, 0.88, ("sweep_then_mss", "causal_zone_retest_required")

    if causal_zone_valid and ("REVERSAL" in setup or "PULLBACK" in setup):
        return EntryBehavior.PULLBACK.value, 0.78, ("causal_ob_or_fvg", "deeper_retracement_preferred")

    if disp is not None and disp >= 1.2 and cont is not None and cont >= 0.68 and vol is not None and vol >= 0.8:
        return EntryBehavior.MICRO_PULLBACK.value, 0.74, ("strong_displacement", "continuation_pressure", "shallow_retrace_only")

    return EntryBehavior.WAIT_FOR_STRUCTURE.value, 0.0, ("entry_behavior_not_proven",)


def classify_zone_event(candles: Sequence[Dict[str, Any]], *, side: str,
                        zone_low: Any, zone_high: Any, atr: Any,
                        min_acceptance_closes: int = 2,
                        max_candles: int = 120) -> Dict[str, Any]:
    """Classify price interaction with a structural zone using closed candles only.

    candles are chronological mappings with open/high/low/close/timestamp.
    The latest candle is assumed closed by the caller; unfinished data must not
    be passed here. A wick through a boundary alone is WICK_SWEEP, not breakout.
    """
    side = str(side or "").upper()
    lo, hi, atr_v = _num(zone_low), _num(zone_high), _num(atr)
    if side not in {"BUY", "SELL"} or lo is None or hi is None or lo >= hi or atr_v is None or atr_v <= 0:
        return {"event": ZoneEvent.INSUFFICIENT_DATA.value, "confirmed": False, "reason_codes": ["invalid_inputs"]}
    rows = list(candles or [])[-max(3, int(max_candles)):]
    if len(rows) < max(3, min_acceptance_closes + 1):
        return {"event": ZoneEvent.INSUFFICIENT_DATA.value, "confirmed": False, "reason_codes": ["insufficient_closed_candles"]}
    normalized = []
    for row in rows:
        if not isinstance(row, dict):
            return {"event": ZoneEvent.INSUFFICIENT_DATA.value, "confirmed": False, "reason_codes": ["invalid_candle"]}
        vals = {k: _num(row.get(k)) for k in ("open", "high", "low", "close", "timestamp")}
        if any(v is None for v in vals.values()) or vals["high"] < max(vals["open"], vals["close"], vals["low"]) or vals["low"] > min(vals["open"], vals["close"], vals["high"]):
            return {"event": ZoneEvent.INSUFFICIENT_DATA.value, "confirmed": False, "reason_codes": ["invalid_ohlc"]}
        normalized.append(vals)
    if any(normalized[i]["timestamp"] >= normalized[i+1]["timestamp"] for i in range(len(normalized)-1)):
        return {"event": ZoneEvent.INSUFFICIENT_DATA.value, "confirmed": False, "reason_codes": ["timestamps_not_monotonic"]}

    last = normalized[-1]
    prev = normalized[-2]
    ts = int(last["timestamp"])
    width = hi - lo

    # Define the breakout boundary in the direction of the trade.
    boundary = hi if side == "BUY" else lo
    opposite = lo if side == "BUY" else hi
    close_out = last["close"] > boundary if side == "BUY" else last["close"] < boundary
    wick_out = last["high"] > boundary if side == "BUY" else last["low"] < boundary
    back_inside = last["close"] <= boundary and last["close"] >= lo if side == "BUY" else last["close"] >= boundary and last["close"] <= hi
    # A prior confirmed close outside, followed by close back inside = failed breakout.
    prior_out = prev["close"] > boundary if side == "BUY" else prev["close"] < boundary
    prior_was_reentry = (
        prev["close"] <= boundary and prev["close"] >= lo
        if side == "BUY" else prev["close"] >= boundary and prev["close"] <= hi
    )
    if prior_out and back_inside:
        return {"event": ZoneEvent.FAILED_BREAKOUT.value, "confirmed": True, "level": boundary,
                "confidence": 0.78, "reason_codes": ["prior_close_outside", "subsequent_close_reentered_zone"], "timestamp": ts}
    if wick_out and not close_out:
        return {"event": ZoneEvent.WICK_SWEEP.value, "confirmed": True, "level": boundary,
                "confidence": 0.62, "reason_codes": ["wick_cross_without_close_acceptance"], "timestamp": ts}

    # Acceptance requires multiple completed candle closes beyond boundary.
    closes_out = 0
    for row in reversed(normalized):
        beyond = row["close"] > boundary if side == "BUY" else row["close"] < boundary
        if beyond:
            closes_out += 1
        else:
            break
    required = max(2, min(5, int(min_acceptance_closes)))
    if closes_out >= required:
        # A retest must happen AFTER the first accepted close. Pre-breakout
        # candles may already trade through the level and are not retests.
        acceptance_start = len(normalized) - closes_out
        post_acceptance = normalized[acceptance_start + 1:]
        pullback_touch = any(
            (r["low"] <= boundary + 0.15 * atr_v if side == "BUY" else r["high"] >= boundary - 0.15 * atr_v)
            for r in post_acceptance
        )
        retest_holds = last["close"] > boundary if side == "BUY" else last["close"] < boundary
        if pullback_touch and retest_holds:
            return {"event": ZoneEvent.BREAKOUT_RETEST.value, "confirmed": True, "level": boundary,
                    "confidence": 0.88, "reason_codes": ["acceptance_then_retest_hold"], "timestamp": ts}
        return {"event": ZoneEvent.BREAKOUT_CONFIRMED.value, "confirmed": True, "level": boundary,
                "confidence": 0.84, "reason_codes": ["multiple_closed_closes_beyond_zone"], "timestamp": ts}
    if close_out:
        return {"event": ZoneEvent.BREAKOUT_PENDING.value, "confirmed": False, "level": boundary,
                "confidence": 0.45, "reason_codes": ["single_close_requires_acceptance"], "timestamp": ts}
    in_zone = lo <= last["close"] <= hi
    if in_zone:
        return {"event": ZoneEvent.INSIDE_ZONE.value, "confirmed": False, "level": boundary,
                "confidence": 0.35, "reason_codes": ["close_inside_reference_zone"], "timestamp": ts}
    return {"event": ZoneEvent.APPROACHING.value, "confirmed": False, "level": boundary,
            "confidence": 0.25, "reason_codes": ["no_breakout_or_retest_confirmation"], "timestamp": ts}


def build_intelligence_decision(*, regime: str = "UNKNOWN", adx: Any = None,
                                continuation_probability: Any = None,
                                liquidity_quality: str = "UNKNOWN",
                                displacement_atr: Any = None,
                                setup_type: str = "", sweep_confirmed: bool = False,
                                mss_confirmed: bool = False, causal_zone_valid: bool = False,
                                bos_level: Any = None, volatility_atr: Any = None,
                                reference_low: Any = None, reference_high: Any = None,
                                data_quality: str = "UNKNOWN") -> IntelligenceDecision:
    mode, mode_conf, mode_reasons = classify_trading_mode(
        regime=regime, adx=adx, continuation_probability=continuation_probability,
        liquidity_quality=liquidity_quality, displacement_atr=displacement_atr,
        sweep_confirmed=sweep_confirmed, mss_confirmed=mss_confirmed,
        causal_zone_valid=causal_zone_valid, data_quality=data_quality)
    behavior, behavior_conf, behavior_reasons = classify_entry_behavior(
        setup_type=setup_type, regime=regime, sweep_confirmed=sweep_confirmed,
        mss_confirmed=mss_confirmed, bos_level=bos_level,
        causal_zone_valid=causal_zone_valid, displacement_atr=displacement_atr,
        continuation_probability=continuation_probability, volatility_atr=volatility_atr)
    confidence = min(mode_conf, behavior_conf) if behavior != EntryBehavior.WAIT_FOR_STRUCTURE.value else 0.0
    normalized_mode_reasons = _normalize_reason_codes(mode_reasons, source="mode_reasons")
    normalized_behavior_reasons = _normalize_reason_codes(behavior_reasons, source="behavior_reasons")
    return IntelligenceDecision(
        mode=mode, entry_behavior=behavior, zone_event=ZoneEvent.INSUFFICIENT_DATA.value,
        confidence=round(confidence, 3), reference_level=_num(bos_level),
        reference_low=_num(reference_low), reference_high=_num(reference_high),
        reason_codes=normalized_mode_reasons + normalized_behavior_reasons, confirmed=False,
        source_timestamp=None)



def select_opposing_liquidity_pool(levels, side, current_price):
    """Return nearest confirmed opposing swing pool beyond current price."""
    direction = str(side or "").strip().upper()
    current = _num(current_price)
    if direction not in {"BUY", "SELL"} or current is None or current <= 0:
        return {"status": "UNKNOWN", "level": None, "distance_pct": None}
    candidates = []
    for raw in levels or ():
        value = _num(raw)
        if value is None or value <= 0:
            continue
        distance = value - current if direction == "BUY" else current - value
        if distance > 0:
            candidates.append((distance, value))
    if not candidates:
        return {"status": "NO_OPPOSING_POOL", "level": None, "distance_pct": None}
    distance, level = min(candidates, key=lambda item: item[0])
    return {"status": "VALID", "level": float(level),
            "distance_pct": round(float(distance / current * 100.0), 6)}


def select_scalp_target_pct(opposing_distance_pct, candidates=(0.25, 0.5, 1.0, 2.0),
                            pool_buffer_pct=0.05):
    """Choose the largest configured target that remains before opposing liquidity."""
    distance = _num(opposing_distance_pct)
    buffer = _num(pool_buffer_pct)
    if distance is None or distance <= 0 or buffer is None or buffer < 0:
        return 0.0, "opposing_liquidity_unavailable"
    eligible = []
    for raw in candidates or ():
        value = _num(raw)
        if value is not None and value > 0 and value + buffer <= distance:
            eligible.append(value)
    if not eligible:
        return 0.0, "opposing_pool_too_close_for_minimum_target"
    selected = max(eligible)
    return float(selected), f"largest_target_before_opposing_pool_{selected:g}pct"


def build_scalp_target(side, entry_price, opposing_pool_level,
                          candidates=(0.25, 0.5, 1.0, 2.0), pool_buffer_pct=0.05,
                          single_exit=False, estimated_round_trip_cost_pct=None,
                          minimum_net_profit_pct=0.05, require_cost_model=False):
    """Build a fixed entry-anchored target strictly before opposing liquidity.

    The pool is selected beyond the live mark price; target distance is then
    measured from immutable entry, so a moving mark cannot move the target away.
    """
    direction = str(side or "").strip().upper()
    entry = _num(entry_price)
    pool = _num(opposing_pool_level)
    if direction not in {"BUY", "SELL"} or entry is None or entry <= 0 or pool is None or pool <= 0:
        return {"status": "UNKNOWN", "target_price": 0.0, "target_pct": 0.0,
                "entry_distance_pct": None, "reason": "invalid_side_entry_or_pool"}
    distance = (pool - entry) if direction == "BUY" else (entry - pool)
    if distance <= 0:
        return {"status": "NO_TARGET", "target_price": 0.0, "target_pct": 0.0,
                "entry_distance_pct": round(distance / entry * 100.0, 6),
                "reason": "opposing_pool_not_beyond_entry"}
    distance_pct = distance / entry * 100.0
    selected, reason = select_scalp_target_pct(
        distance_pct, candidates=candidates, pool_buffer_pct=pool_buffer_pct
    )
    if selected <= 0 or (selected < 0.5 and not single_exit):
        return {"status": "NO_TARGET", "target_price": 0.0, "tp1_target_price": 0.0,
                "target_pct": 0.0, "tp1_target_pct": 0.0,
                "entry_distance_pct": round(distance_pct, 6),
                "reason": ("opposing_pool_too_close_for_single_exit_target"
                           if single_exit else "insufficient_room_for_two_stage_50_50_scalp_target")}

    estimated_cost = _num(estimated_round_trip_cost_pct)
    minimum_net = _num(minimum_net_profit_pct)
    expected_net = selected - estimated_cost if estimated_cost is not None else None
    if require_cost_model and (
        estimated_cost is None or estimated_cost < 0
        or minimum_net is None or minimum_net < 0
    ):
        return {"status": "NO_TARGET", "target_price": 0.0, "tp1_target_price": 0.0,
                "target_pct": 0.0, "tp1_target_pct": 0.0,
                "entry_distance_pct": round(distance_pct, 6),
                "estimated_round_trip_cost_pct": estimated_cost,
                "expected_net_profit_pct": None,
                "reason": "range_target_cost_model_incomplete"}
    if require_cost_model and expected_net < minimum_net:
        return {"status": "NO_TARGET", "target_price": 0.0, "tp1_target_price": 0.0,
                "target_pct": 0.0, "tp1_target_pct": 0.0,
                "entry_distance_pct": round(distance_pct, 6),
                "estimated_round_trip_cost_pct": estimated_cost,
                "expected_net_profit_pct": round(expected_net, 6),
                "reason": "range_target_net_profit_below_minimum_after_costs"}

    target = entry * (1.0 + selected / 100.0) if direction == "BUY" else entry * (1.0 - selected / 100.0)
    before_pool = target < pool if direction == "BUY" else target > pool
    if not before_pool:
        return {"status": "NO_TARGET", "target_price": 0.0, "tp1_target_price": 0.0,
                "target_pct": 0.0, "tp1_target_pct": 0.0,
                "entry_distance_pct": round(distance_pct, 6),
                "reason": "target_geometry_crosses_opposing_pool"}
    if single_exit:
        return {"status": "VALID", "target_price": round(float(target), 12),
                "tp1_target_price": 0.0, "target_pct": float(selected),
                "tp1_target_pct": 0.0, "entry_distance_pct": round(distance_pct, 6),
                "estimated_round_trip_cost_pct": estimated_cost,
                "expected_net_profit_pct": round(expected_net, 6) if expected_net is not None else None,
                "reason": reason + "_entry_anchored_single_exit_before_opposing_pool"}
    tp1_pct = selected / 2.0
    tp1_target = entry * (1.0 + tp1_pct / 100.0) if direction == "BUY" else entry * (1.0 - tp1_pct / 100.0)
    return {"status": "VALID", "target_price": round(float(target), 12),
            "tp1_target_price": round(float(tp1_target), 12),
            "target_pct": float(selected), "tp1_target_pct": float(tp1_pct),
            "entry_distance_pct": round(distance_pct, 6),
            "reason": reason + "_entry_anchored_two_stage_50_50_before_opposing_pool"}



def _classify_zone_lifecycle(rows: Sequence[Dict[str, Any]], *, low: float, high: float,
                               original_kind: str, confirmed_at_timestamp: int,
                               atr: float) -> Dict[str, Any]:
    """Classify a confirmed S/R zone using closed candles only.

    The confirmation candle is included (it is the first candle on which the
    confirmed zone is knowable). A flip needs two consecutive closes beyond
    the far boundary followed by a later retest that closes on the new side.
    """
    kind = str(original_kind or "").upper()
    try:
        zone_low, zone_high = float(low), float(high)
        volatility = float(atr)
        confirmed_ts = int(confirmed_at_timestamp)
    except (TypeError, ValueError, OverflowError):
        zone_low = zone_high = volatility = 0.0
        confirmed_ts = 0
    if (kind not in {"SUPPORT", "RESISTANCE"} or not isfinite(volatility)
            or volatility <= 0 or not isfinite(zone_low) or not isfinite(zone_high)
            or zone_low <= 0 or zone_high <= zone_low):
        return {"role": kind, "status": "UNKNOWN", "event": "DATA_UNAVAILABLE",
                "event_confirmed": False, "reason_codes": ["invalid_zone_lifecycle_inputs"]}

    # Deduplicate and validate the timestamped, already-closed candle sequence.
    normalized = []
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        try:
            ts = int(row["timestamp"])
            o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if ts < confirmed_ts or not all(isfinite(v) for v in (o, h, l, c)):
            continue
        if l <= 0 or h < max(o, c, l) or l > min(o, c, h):
            continue
        normalized.append({"timestamp": ts, "open": o, "high": h, "low": l, "close": c})
    normalized.sort(key=lambda r: r["timestamp"])
    post = []
    for row in normalized:
        if post and row["timestamp"] == post[-1]["timestamp"]:
            post[-1] = row
        else:
            post.append(row)

    tolerance = max(0.08 * volatility, (zone_high - zone_low) * 0.20)
    outside = (lambda r: r["close"] > zone_high) if kind == "RESISTANCE" else (lambda r: r["close"] < zone_low)
    new_role = "SUPPORT" if kind == "RESISTANCE" else "RESISTANCE"

    # Find the latest accepted breakout. The retest must occur strictly after
    # the second acceptance close; merely touching the boundary is insufficient.
    accepted_pairs = [
        i for i in range(len(post) - 1)
        if outside(post[i]) and outside(post[i + 1])
        and (i == 0 or not outside(post[i - 1]))
    ]
    if accepted_pairs:
        start = accepted_pairs[-1]
        accepted_at = int(post[start + 1]["timestamp"])
        after_acceptance = post[start + 2:]

        # Retest can confirm a role flip only when its close holds on the new side.
        if kind == "RESISTANCE":
            held_retest = next((r for r in after_acceptance
                                if r["low"] <= zone_high + tolerance and r["close"] >= zone_high), None)
            failed_retests = [r for r in after_acceptance
                              if r["low"] <= zone_high + tolerance and r["close"] < zone_high]
        else:
            held_retest = next((r for r in after_acceptance
                                if r["high"] >= zone_low - tolerance and r["close"] <= zone_low), None)
            failed_retests = [r for r in after_acceptance
                              if r["high"] >= zone_low - tolerance and r["close"] > zone_low]

        if held_retest is not None:
            return {
                "role": new_role, "status": "FLIPPED_CONFIRMED",
                "event": "RESISTANCE_TURNED_SUPPORT" if kind == "RESISTANCE" else "SUPPORT_TURNED_RESISTANCE",
                "event_confirmed": True, "event_timestamp": int(held_retest["timestamp"]),
                "breakout_timestamp": accepted_at, "flip_from": kind, "flip_to": new_role,
                "reason_codes": ["two_closed_candle_acceptance", "post_acceptance_retest_held"],
            }

        if failed_retests:
            failed_at = failed_retests[0]
            later = [r for r in after_acceptance if int(r["timestamp"]) > int(failed_at["timestamp"])]
            held_inside = None
            if kind == "RESISTANCE":
                held_inside = next((r for r in later if r["close"] <= zone_high), None)
            else:
                held_inside = next((r for r in later if r["close"] >= zone_low), None)
            if held_inside is not None:
                return {
                    "role": kind, "status": "FAILED_BREAKOUT_CONFIRMED",
                    "event": "RESISTANCE_REJECTION" if kind == "RESISTANCE" else "SUPPORT_DEFENSE",
                    "event_confirmed": True, "event_timestamp": int(held_inside["timestamp"]),
                    "breakout_timestamp": accepted_at,
                    "reason_codes": ["two_close_breakout_acceptance", "failed_retest_back_inside",
                                     "next_closed_candle_held_inside"],
                }

            # A retest candle that closes back through the boundary is the
            # first failure signal. The next *closed* candle confirms failure
            # by remaining on the original side; it need not touch the zone
            # again. Keep the original role because the accepted breakout did
            # not survive its first retest.
            if later:
                latest = later[-1]
                remains_inside = (
                    latest["close"] <= zone_high if kind == "RESISTANCE"
                    else latest["close"] >= zone_low
                )
                retest_failure_ts = int(failed_at["timestamp"])
                later_confirmation = next(
                    (r for r in later
                     if int(r["timestamp"]) > retest_failure_ts
                     and (r["close"] <= zone_high if kind == "RESISTANCE"
                          else r["close"] >= zone_low)),
                    None,
                )
                if later_confirmation is not None:
                    return {
                        "role": kind, "status": "FAILED_BREAKOUT_CONFIRMED",
                        "event": "RESISTANCE_REJECTION" if kind == "RESISTANCE" else "SUPPORT_DEFENSE",
                        "event_confirmed": True,
                        "event_timestamp": int(later_confirmation["timestamp"]),
                        "breakout_timestamp": accepted_at,
                        "reason_codes": ["two_close_breakout_acceptance", "retest_closed_back_inside",
                                         "subsequent_closed_candle_held_original_side"],
                    }

            return {
                "role": kind, "status": "FAILED_BREAKOUT_PENDING_CONFIRMATION",
                "event": "BREAKOUT_RETEST_FAILED_CONFIRMATION_PENDING",
                "event_confirmed": False, "event_timestamp": int(failed_at["timestamp"]),
                "breakout_timestamp": accepted_at,
                "reason_codes": ["two_close_breakout_acceptance", "retest_closed_back_inside",
                                 "awaiting_next_close_to_confirm_failure"],
            }

        return {
            "role": kind, "status": "BREAKOUT_ACCEPTED",
            "event": "BREAKOUT_ACCEPTED_RETEST_PENDING",
            "event_confirmed": False, "event_timestamp": accepted_at,
            "breakout_timestamp": accepted_at,
            "reason_codes": ["two_closed_candle_acceptance", "awaiting_retest_before_role_flip"],
        }

    # Failed breakout: one close outside, then a later close back inside, then
    # another closed candle that remains inside. This does not change zone role.
    for i in range(max(0, len(post) - 5), len(post) - 2):
        if not outside(post[i]):
            continue
        if not outside(post[i + 1]) and not outside(post[i + 2]):
            return {
                "role": kind, "status": "FAILED_BREAKOUT_CONFIRMED",
                "event": "RESISTANCE_REJECTION" if kind == "RESISTANCE" else "SUPPORT_DEFENSE",
                "event_confirmed": True, "event_timestamp": int(post[i + 2]["timestamp"]),
                "reason_codes": ["close_outside_zone", "close_reentered_zone", "next_close_held_inside"],
            }

    outside_rows = [row for row in post if outside(row)]
    if outside_rows:
        last_outside = outside_rows[-1]
        if len(post) >= 2 and outside(post[-2]) and outside(post[-1]):
            return {
                "role": kind, "status": "BREAKOUT_ACCEPTED",
                "event": "BREAKOUT_ACCEPTED_RETEST_PENDING",
                "event_confirmed": False, "event_timestamp": int(last_outside["timestamp"]),
                "breakout_timestamp": int(last_outside["timestamp"]),
                "reason_codes": ["two_closed_candle_acceptance", "awaiting_retest_before_role_flip"],
            }
        return {
            "role": kind, "status": "BREAKOUT_PENDING_CONFIRMATION",
            "event": "SINGLE_CLOSE_OUTSIDE_ZONE",
            "event_confirmed": False, "event_timestamp": int(last_outside["timestamp"]),
            "reason_codes": ["one_close_outside_zone", "two_close_acceptance_not_confirmed"],
        }

    last = post[-1] if post else None
    if last is not None and (
        (kind == "RESISTANCE" and last["high"] > zone_high and last["close"] <= zone_high)
        or (kind == "SUPPORT" and last["low"] < zone_low and last["close"] >= zone_low)
    ):
        return {
            "role": kind, "status": "CONFIRMED",
            "event": "RESISTANCE_WICK_REJECTION" if kind == "RESISTANCE" else "SUPPORT_WICK_REJECTION",
            "event_confirmed": False, "event_timestamp": int(last["timestamp"]),
            "reason_codes": ["wick_through_without_close_acceptance"],
        }
    return {"role": kind, "status": "CONFIRMED", "event": "NO_RECENT_TEST",
            "event_confirmed": False, "reason_codes": ["no_recent_zone_interaction"]}


def build_support_resistance_zones(candles: Sequence[Dict[str, Any]], *,
                                   price: Any, atr: Any,
                                   lookback: int = 120, pivot_span: int = 2,
                                   cluster_atr: float = 0.22,
                                   min_touches: int = 2,
                                   max_zones: int = 6) -> Dict[str, Any]:
    """Build M15 support/resistance zones with separate quality and lifecycle.

    Zone strength measures historical evidence. Tradeability measures whether
    the zone is currently usable: a strong but repeatedly consumed or broken
    level is not automatically a good entry location.
    """
    current, atr_v = _num(price), _num(atr)
    if current is None or current <= 0 or atr_v is None or atr_v <= 0:
        return {"status": "UNKNOWN", "supports": [], "resistances": [],
                "reason": "invalid_price_or_atr"}
    span = max(1, min(5, int(pivot_span)))
    rows = list(candles or [])[-max(20, int(lookback)):]
    normalized = []
    for row in rows:
        if not isinstance(row, dict):
            return {"status": "UNKNOWN", "supports": [], "resistances": [],
                    "reason": "invalid_candle"}
        values = {key: _num(row.get(key)) for key in ("open", "high", "low", "close", "timestamp")}
        if any(value is None for value in values.values()):
            return {"status": "UNKNOWN", "supports": [], "resistances": [],
                    "reason": "incomplete_candle"}
        if (values["low"] <= 0 or values["high"] < max(values["open"], values["close"], values["low"])
                or values["low"] > min(values["open"], values["close"], values["high"])):
            return {"status": "UNKNOWN", "supports": [], "resistances": [],
                    "reason": "invalid_ohlc"}
        if normalized and values["timestamp"] <= normalized[-1]["timestamp"]:
            return {"status": "UNKNOWN", "supports": [], "resistances": [],
                    "reason": "non_monotonic_timestamps"}
        normalized.append(values)
    if len(normalized) < max(2 * span + 1, 20):
        return {"status": "INSUFFICIENT_DATA", "supports": [], "resistances": [],
                "reason": "insufficient_closed_candles"}

    highs, lows = [], []
    for idx in range(span, len(normalized) - span):
        row = normalized[idx]
        left = normalized[idx-span:idx]
        right = normalized[idx+1:idx+span+1]
        if row["high"] > max(x["high"] for x in left) and row["high"] >= max(x["high"] for x in right):
            highs.append((idx, row["high"], row["timestamp"]))
        if row["low"] < min(x["low"] for x in left) and row["low"] <= min(x["low"] for x in right):
            lows.append((idx, row["low"], row["timestamp"]))

    tolerance = max(atr_v * max(0.05, float(cluster_atr)), current * 0.0002)
    pad = max(atr_v * 0.06, current * 0.00005)
    recent_window = min(48, max(12, len(normalized) // 2))

    def make_zones(pivots, kind):
        groups = []
        for pivot in pivots:
            placed = None
            for group in groups:
                center = sum(item[1] for item in group) / len(group)
                if abs(pivot[1] - center) <= tolerance:
                    placed = group
                    break
            if placed is None:
                groups.append([pivot])
            else:
                placed.append(pivot)

        zones = []
        for group in groups:
            count = len(group)
            center = sum(item[1] for item in group) / count
            raw_low, raw_high = min(item[1] for item in group), max(item[1] for item in group)
            half_cap = 0.30 * atr_v
            low = max(1e-12, max(raw_low - pad, center - half_cap))
            high = min(raw_high + pad, center + half_cap)
            last_idx, _, last_ts = group[-1]
            confirmed_at_ts = normalized[last_idx + span]["timestamp"]
            after = normalized[last_idx + span + 1:]
            before_confirm = normalized[max(0, last_idx - recent_window):last_idx]

            # Measure reaction after each pivot with a bounded 6-bar response.
            reactions = []
            for idx, level, _ in group:
                future = normalized[idx + 1:min(idx + 7, len(normalized))]
                if future:
                    move = (max(x["high"] for x in future) - level) if kind == "SUPPORT" else (level - min(x["low"] for x in future))
                    reactions.append(max(0.0, move) / atr_v)
            reaction = sum(reactions) / len(reactions) if reactions else 0.0

            # Count distinct post-formation tests, their wick penetration, and
            # failed holds. Repeated taps consume resting liquidity and reduce
            # tradeability even when the level remains structurally relevant.
            tests = 0
            defended = 0
            failed_holds = 0
            deepest_penetration = 0.0
            last_interaction_ts = None
            for candle in after:
                intersects = candle["low"] <= high and candle["high"] >= low
                if not intersects:
                    if kind == "SUPPORT" and candle["close"] < low:
                        failed_holds += 1
                    elif kind == "RESISTANCE" and candle["close"] > high:
                        failed_holds += 1
                    continue
                tests += 1
                last_interaction_ts = int(candle["timestamp"])
                if kind == "SUPPORT":
                    penetration = max(0.0, low - candle["low"]) / atr_v
                    held = candle["close"] >= low
                else:
                    penetration = max(0.0, candle["high"] - high) / atr_v
                    held = candle["close"] <= high
                deepest_penetration = max(deepest_penetration, penetration)
                if held:
                    defended += 1
                else:
                    failed_holds += 1

            age = len(normalized) - 1 - last_idx
            age_decay = min(1.0, age / 120.0)
            touch_score = min(2.0, count) / 2.0 * 20.0
            reaction_score = min(2.0, reaction) / 2.0 * 25.0
            recency_score = max(0.0, 15.0 * (1.0 - age_decay))
            defense_ratio = defended / max(1, tests)
            defense_score = defense_ratio * 15.0
            penalties = min(25.0, max(0, tests - 2) * 4.0 + failed_holds * 6.0
                            + max(0.0, deepest_penetration - 0.12) * 20.0)
            strength_score = max(0.0, min(100.0,
                touch_score + reaction_score + recency_score + defense_score - penalties))

            # A zone needs repeat pivot evidence and a measurable move away.
            qualified = count >= max(2, int(min_touches)) and reaction >= 0.35
            lifecycle = _classify_zone_lifecycle(
                normalized, low=float(low), high=float(high), original_kind=kind,
                confirmed_at_timestamp=int(confirmed_at_ts), atr=float(atr_v),
            ) if qualified else {
                "role": kind,
                "status": "BROKEN_UNCONFIRMED" if failed_holds else "DEVELOPING",
                "event": "UNCONFIRMED_ZONE_BREACH" if failed_holds else "INSUFFICIENT_ZONE_EVIDENCE",
                "event_confirmed": False,
                "reason_codes": ["zone_touch_or_reaction_threshold_not_met"],
            }
            role = str(lifecycle.get("role") or kind).upper()
            status = str(lifecycle.get("status") or "UNKNOWN")

            # Strength and current eligibility are intentionally independent.
            if status in {"BROKEN_UNCONFIRMED", "BREAKOUT_PENDING_CONFIRMATION", "BREAKOUT_ACCEPTED"}:
                tradeability = "WAIT_BREAKOUT_OR_RETEST"
            elif status == "FLIPPED_CONFIRMED":
                tradeability = "RETEST_CONFIRMED"
            elif status == "FAILED_BREAKOUT_CONFIRMED":
                tradeability = "REVERSAL_CONFIRMED"
            elif not qualified:
                tradeability = "OBSERVE_ONLY"
            elif tests >= 5 or failed_holds >= 2 or deepest_penetration >= 0.50:
                tradeability = "CONSUMED_OR_DAMAGED"
            elif strength_score >= 75 and tests <= 2:
                tradeability = "HIGH_QUALITY"
            elif strength_score >= 55:
                tradeability = "USABLE"
            else:
                tradeability = "LOW_QUALITY"

            # Only same-side zones ahead of the current price are entry references.
            signed_distance = (current - center) / atr_v if role == "SUPPORT" else (center - current) / atr_v
            zone = {
                "type": role, "original_type": kind,
                "low": round(float(low), 12), "high": round(float(high), 12),
                "level": round(float(center), 12), "touches": count,
                "pivot_touches": count, "interaction_tests": tests,
                "defended_tests": defended, "failed_holds": failed_holds,
                "defense_ratio": round(float(defense_ratio), 3),
                "reaction_atr": round(float(reaction), 3),
                "deepest_penetration_atr": round(float(deepest_penetration), 3),
                "distance_atr": round(float(abs(signed_distance)), 3),
                "signed_distance_atr": round(float(signed_distance), 3),
                "age_bars": age, "strength": round(float(strength_score), 2),
                "quality": ("STRONG" if strength_score >= 75 else "MODERATE" if strength_score >= 55 else "WEAK"),
                "tradeability": tradeability,
                "status": status,
                "last_pivot_timestamp": int(last_ts),
                "confirmed_at_timestamp": int(confirmed_at_ts),
                "last_interaction_timestamp": last_interaction_ts,
                "event": lifecycle.get("event", "NO_RECENT_TEST"),
                "event_confirmed": bool(lifecycle.get("event_confirmed", False)),
                "event_timestamp": lifecycle.get("event_timestamp"),
                "breakout_timestamp": lifecycle.get("breakout_timestamp"),
                "flip_from": lifecycle.get("flip_from"),
                "flip_to": lifecycle.get("flip_to"),
                "reason_codes": list(lifecycle.get("reason_codes") or []),
            }
            zones.append(zone)

        priority = {
            "FLIPPED_CONFIRMED": 0, "FAILED_BREAKOUT_CONFIRMED": 1,
            "CONFIRMED": 2, "DEVELOPING": 3,
            "BREAKOUT_ACCEPTED": 4, "BREAKOUT_PENDING_CONFIRMATION": 5,
            "BROKEN_UNCONFIRMED": 6,
        }
        zones.sort(key=lambda z: (
            priority.get(z.get("status"), 9),
            -z.get("strength", 0.0),
            z.get("distance_atr", 999.0),
        ))
        return zones[:max(1, int(max_zones))]

    raw_supports = make_zones(lows, "SUPPORT")
    raw_resistances = make_zones(highs, "RESISTANCE")
    all_zones = raw_supports + raw_resistances
    supports = [z for z in all_zones if z.get("type") == "SUPPORT"]
    resistances = [z for z in all_zones if z.get("type") == "RESISTANCE"]
    supports.sort(key=lambda z: (
        z.get("distance_atr", 999.0), -z.get("strength", 0.0)
    ))
    resistances.sort(key=lambda z: (
        z.get("distance_atr", 999.0), -z.get("strength", 0.0)
    ))
    zone_events = [
        {"type": z.get("type"), "original_type": z.get("original_type"),
         "event": z.get("event"), "status": z.get("status"),
         "tradeability": z.get("tradeability"), "strength": z.get("strength"),
         "low": z.get("low"), "high": z.get("high"),
         "event_timestamp": z.get("event_timestamp"),
         "event_confirmed": z.get("event_confirmed")}
        for z in all_zones
        if z.get("event") not in {"NO_RECENT_TEST", "INSUFFICIENT_ZONE_EVIDENCE"}
    ]
    return {"status": "VALID", "supports": supports[:max(1, int(max_zones))],
            "resistances": resistances[:max(1, int(max_zones))],
            "events": zone_events, "timeframe": "M15",
            "tolerance": round(float(tolerance), 12), "atr": round(float(atr_v), 12),
            "source": "M15_INSTITUTIONAL_ZONE_QUALITY_AND_LIFECYCLE"}


def validate_order_block_zone(*, side: str, zone: Dict[str, Any],
                              candles: Sequence[Dict[str, Any]], atr: Any,
                              min_strength: float = 5.0,
                              max_distance_atr: float = 1.5) -> Dict[str, Any]:
    """Validate an OB's source candle, displacement, mitigation and invalidation.

    The source candle and displacement candle must both be present in the
    completed-candle input. Malformed or incomplete input fails closed.
    """
    direction = str(side or "").upper()
    a = _num(atr)
    if direction not in {"BUY", "SELL"} or not isinstance(zone, dict) or a is None or a <= 0:
        return {"valid": False, "status": "UNKNOWN", "reason": "invalid_side_zone_or_atr"}

    low, high = _num(zone.get("low")), _num(zone.get("high"))
    strength, distance = _num(zone.get("strength")), _num(zone.get("distance_atr"))
    origin = _num(zone.get("timestamp"))
    impulse_ts = _num(zone.get("impulse_timestamp"))
    if (low is None or high is None or low <= 0 or high <= low
            or strength is None or distance is None or origin is None
            or impulse_ts is None or impulse_ts <= origin):
        return {"valid": False, "status": "INVALID", "reason": "invalid_order_block_geometry_or_causality"}
    if strength < float(min_strength):
        return {"valid": False, "status": "WEAK", "reason": "order_block_strength_below_minimum"}
    if distance < 0 or distance > float(max_distance_atr):
        return {"valid": False, "status": "TOO_FAR", "reason": "order_block_outside_entry_window"}

    normalized = []
    for row in list(candles or []):
        if not isinstance(row, dict):
            return {"valid": False, "status": "DATA_UNAVAILABLE", "reason": "invalid_order_block_candle"}
        values = {key: _num(row.get(key)) for key in ("open", "high", "low", "close", "timestamp")}
        if any(value is None for value in values.values()):
            return {"valid": False, "status": "DATA_UNAVAILABLE", "reason": "incomplete_order_block_candle"}
        if (values["low"] <= 0
                or values["high"] < max(values["open"], values["close"], values["low"])
                or values["low"] > min(values["open"], values["close"], values["high"])):
            return {"valid": False, "status": "DATA_UNAVAILABLE", "reason": "invalid_order_block_ohlc"}
        if normalized and values["timestamp"] <= normalized[-1]["timestamp"]:
            return {"valid": False, "status": "DATA_UNAVAILABLE", "reason": "non_monotonic_order_block_timestamps"}
        normalized.append(values)

    source = next((row for row in normalized if row["timestamp"] == origin), None)
    impulse = next((row for row in normalized if row["timestamp"] == impulse_ts), None)
    if source is None or impulse is None:
        return {"valid": False, "status": "INVALID", "reason": "order_block_source_or_impulse_candle_missing"}

    if direction == "BUY":
        source_is_causal = source["close"] < source["open"]
        expected_low, expected_high = source["low"], source["open"]
        displacement_ok = (
            impulse["timestamp"] > origin
            and impulse["close"] > source["high"]
            and (impulse["close"] - impulse["open"]) >= 0.60 * a
        )
    else:
        source_is_causal = source["close"] > source["open"]
        expected_low, expected_high = source["open"], source["high"]
        displacement_ok = (
            impulse["timestamp"] > origin
            and impulse["close"] < source["low"]
            and (impulse["open"] - impulse["close"]) >= 0.60 * a
        )

    geometry_tolerance = max(1e-10, a * 1e-6, max(abs(expected_low), abs(expected_high)) * 1e-9)
    if (not source_is_causal
            or abs(low - expected_low) > geometry_tolerance
            or abs(high - expected_high) > geometry_tolerance):
        return {"valid": False, "status": "INVALID", "reason": "order_block_geometry_not_causal_to_source_candle"}
    if not displacement_ok:
        return {"valid": False, "status": "INVALID", "reason": "order_block_displacement_not_confirmed"}

    post = [row for row in normalized if row["timestamp"] > impulse_ts]
    if direction == "BUY":
        invalid = any(row["close"] < low for row in post)
        penetration = max(0.0, min(high - low, high - min((row["low"] for row in post), default=high)))
    else:
        invalid = any(row["close"] > high for row in post)
        penetration = max(0.0, min(high - low, max((row["high"] for row in post), default=low) - low))
    fill_pct = max(0.0, min(100.0, penetration / (high - low) * 100.0))

    if invalid:
        return {"valid": False, "status": "INVALIDATED",
                "reason": "close_through_order_block_invalidation_edge", "fill_pct": round(fill_pct, 1)}
    if fill_pct >= 99.9:
        return {"valid": False, "status": "FULLY_MITIGATED",
                "reason": "order_block_fully_mitigated", "fill_pct": round(fill_pct, 1)}
    return {"valid": True, "status": "FRESH" if fill_pct <= 0 else "PARTIALLY_MITIGATED",
            "reason": "causal_source_displacement_and_zone_integrity_confirmed",
            "fill_pct": round(fill_pct, 1), "low": low, "high": high,
            "strength": strength, "distance_atr": distance}



def is_confirmed_failed_breakout_evidence(market_intelligence: Any, side: str) -> bool:
    """Return whether a fresh, same-side, two-candle failed-breakout proof is usable.

    This is an evidence gate only. It never issues or authorizes an exchange order.
    """
    if not isinstance(market_intelligence, dict):
        return False
    expected_side = str(side or "").upper()
    confidence = _num(market_intelligence.get("zone_event_confidence"))
    streak = _num(market_intelligence.get("failed_breakout_streak"))
    return bool(
        expected_side in {"BUY", "SELL"}
        and str(market_intelligence.get("zone_event") or "").upper() == ZoneEvent.FAILED_BREAKOUT.value
        and market_intelligence.get("zone_event_confirmed") is True
        and market_intelligence.get("zone_event_fresh") is True
        and str(market_intelligence.get("zone_side") or "").upper() == expected_side
        and confidence is not None and confidence >= 0.75
        and streak is not None and int(streak) >= 2
        and not bool(market_intelligence.get("failed_breakout_thesis_credit_applied", False))
    )

def advance_failed_breakout_confirmation(*, previous_event: str,
                                          previous_timestamp: Any,
                                          previous_streak: Any,
                                          current_event: str,
                                          current_timestamp: Any,
                                          timeframe_seconds: Any) -> Tuple[str, int]:
    """Confirm a failed breakout over two adjacent closed candles.

    A re-entry after a close outside starts the state. The next distinct
    closed candle must remain inside the reference zone. Duplicate, stale,
    gapped, or unrelated events reset the consecutive count.
    """
    prev_event = str(previous_event or "").upper()
    event = str(current_event or "").upper()
    prev_ts, ts = _num(previous_timestamp), _num(current_timestamp)
    streak_n = max(0, int(_num(previous_streak) or 0))
    timeframe = _num(timeframe_seconds)
    if event == ZoneEvent.FAILED_BREAKOUT.value:
        if (
            prev_event == ZoneEvent.FAILED_BREAKOUT.value
            and prev_ts is not None and ts is not None
            and timeframe is not None and timeframe > 0
            and ts > prev_ts
            and (ts - prev_ts) <= timeframe * 1.5
            and streak_n >= 1
        ):
            return ZoneEvent.FAILED_BREAKOUT.value, streak_n + 1
        return ZoneEvent.FAILED_BREAKOUT.value, 1
    if (
        prev_event == ZoneEvent.FAILED_BREAKOUT.value
        and event == ZoneEvent.INSIDE_ZONE.value
        and prev_ts is not None and ts is not None
        and timeframe is not None and timeframe > 0
        and ts > prev_ts
        and (ts - prev_ts) <= timeframe * 1.5
        and streak_n >= 1
    ):
        return ZoneEvent.FAILED_BREAKOUT.value, streak_n + 1
    return event or ZoneEvent.INSUFFICIENT_DATA.value, 0


def classify_price_pattern(candles: Sequence[Dict[str, Any]], *, atr: Any,
                           impulse_bars: int = 8, flag_bars: int = 6,
                           range_bars: int = 10) -> Dict[str, Any]:
    """Detect conservative bull/bear flags and flat-top/bottom consolidations.

    Input must contain completed candles only. This is pattern recognition and
    telemetry, not an entry authorization or order-management signal.
    """
    atr_v = _num(atr)
    # Flat-level patterns need only their range window; flags additionally
    # require the longer impulse + consolidation sequence below.
    minimum = max(range_bars + 1, 6)
    if atr_v is None or atr_v <= 0 or len(candles or ()) < minimum:
        return {"pattern": "UNKNOWN", "stage": "INSUFFICIENT_DATA",
                "direction": "NEUTRAL", "confidence": 0.0,
                "reference_level": None, "reason_codes": ["insufficient_closed_candles_or_atr"]}

    rows = []
    for row in list(candles or ()):
        if not isinstance(row, dict):
            return {"pattern": "UNKNOWN", "stage": "INVALID_DATA",
                    "direction": "NEUTRAL", "confidence": 0.0,
                    "reference_level": None, "reason_codes": ["invalid_candle"]}
        values = {key: _num(row.get(key)) for key in ("open", "high", "low", "close", "volume")}
        if (
            any(value is None for value in values.values())
            or min(values["open"], values["high"], values["low"], values["close"]) <= 0
            or values["volume"] < 0
            or values["high"] < max(values["open"], values["close"], values["low"])
            or values["low"] > min(values["open"], values["close"], values["high"])
        ):
            return {"pattern": "UNKNOWN", "stage": "INVALID_DATA",
                    "direction": "NEUTRAL", "confidence": 0.0,
                    "reference_level": None, "reason_codes": ["invalid_ohlcv"]}
        rows.append(values)

    def _median(values):
        ordered = sorted(float(v) for v in values)
        n = len(ordered)
        return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2.0

    trigger = rows[-1]
    if len(rows) >= impulse_bars + flag_bars + 1:
        impulse = rows[-(flag_bars + impulse_bars + 1):-(flag_bars + 1)]
        flag = rows[-(flag_bars + 1):-1]
        if len(impulse) != impulse_bars or len(flag) != flag_bars:
            return {"pattern": "UNKNOWN", "stage": "INSUFFICIENT_DATA",
                    "direction": "NEUTRAL", "confidence": 0.0,
                    "reference_level": None, "reason_codes": ["window_not_available"]}
    
        impulse_volume = _median([row["volume"] for row in impulse])
        flag_volume = _median([row["volume"] for row in flag])
        volume_contracts = impulse_volume > 0 and flag_volume <= impulse_volume * 1.25
        impulse_high = max(row["high"] for row in impulse)
        impulse_low = min(row["low"] for row in impulse)
        flag_high = max(row["high"] for row in flag)
        flag_low = min(row["low"] for row in flag)
    
        # Bull flag: strong upward impulse, contained/shallower downward pause,
        # then optionally a close through the flag's own ceiling.
        bull_move = impulse[-1]["close"] - impulse[0]["open"]
        bull_retrace = (impulse_high - flag_low) / bull_move if bull_move > 0 else float("inf")
        bull_directional = sum(row["close"] > row["open"] for row in impulse) / impulse_bars
        bull_pause = flag[-1]["close"] - flag[0]["open"]
        bull_flag = (
            bull_move >= 1.8 * atr_v
            and bull_directional >= 0.625
            and 0.10 <= bull_retrace <= 0.65
            and bull_pause <= bull_move * 0.25
            and flag_low > impulse[0]["open"] - 0.15 * atr_v
            and flag_high <= impulse_high + 0.50 * atr_v
        )
        if bull_flag:
            breakout = trigger["close"] > flag_high + 0.05 * atr_v
            confidence = 0.72 + (0.08 if volume_contracts else 0.0) + (0.08 if breakout else 0.0)
            return {"pattern": "BULL_FLAG",
                    "stage": "BREAKOUT_CONFIRMED" if breakout else "FORMING",
                    "direction": "BULLISH", "confidence": round(min(0.90, confidence), 3),
                    "reference_level": round(float(flag_high), 12),
                    "reason_codes": ["upward_impulse_atr_confirmed", "contained_flag_retracement"]
                                    + (["flag_volume_contraction"] if volume_contracts else [])
                                    + (["closed_candle_flag_ceiling_break"] if breakout else ["waiting_for_flag_ceiling_break"])}
    
        # Bear flag is the exact directional mirror of the bull flag.
        bear_move = impulse[0]["open"] - impulse[-1]["close"]
        bear_retrace = (flag_high - impulse_low) / bear_move if bear_move > 0 else float("inf")
        bear_directional = sum(row["close"] < row["open"] for row in impulse) / impulse_bars
        bear_pause = flag[-1]["close"] - flag[0]["open"]
        bear_flag = (
            bear_move >= 1.8 * atr_v
            and bear_directional >= 0.625
            and 0.10 <= bear_retrace <= 0.65
            and bear_pause >= -bear_move * 0.25
            and flag_high < impulse[0]["open"] + 0.15 * atr_v
            and flag_low >= impulse_low - 0.50 * atr_v
        )
        if bear_flag:
            breakout = trigger["close"] < flag_low - 0.05 * atr_v
            confidence = 0.72 + (0.08 if volume_contracts else 0.0) + (0.08 if breakout else 0.0)
            return {"pattern": "BEAR_FLAG",
                    "stage": "BREAKOUT_CONFIRMED" if breakout else "FORMING",
                    "direction": "BEARISH", "confidence": round(min(0.90, confidence), 3),
                    "reference_level": round(float(flag_low), 12),
                    "reason_codes": ["downward_impulse_atr_confirmed", "contained_flag_retracement"]
                                    + (["flag_volume_contraction"] if volume_contracts else [])
                                    + (["closed_candle_flag_floor_break"] if breakout else ["waiting_for_flag_floor_break"])}
    
    # Flat top/bottom: repeated, independently observed boundary tests. The
    # breakout candle is evaluated separately from the consolidation window.
    base = rows[-(range_bars + 1):-1]
    tolerance = max(0.18 * atr_v, float(_median([r["close"] for r in base])) * 0.0005)
    highs = [r["high"] for r in base]
    lows = [r["low"] for r in base]
    ceiling = max(highs)
    floor = min(lows)
    top_touches = [value for value in highs if ceiling - value <= tolerance]
    bottom_touches = [value for value in lows if value - floor <= tolerance]
    split = max(1, len(base) // 2)
    older_lows = _median([r["low"] for r in base[:split]])
    newer_lows = _median([r["low"] for r in base[split:]])
    older_highs = _median([r["high"] for r in base[:split]])
    newer_highs = _median([r["high"] for r in base[split:]])
    base_range = ceiling - floor

    flat_top = (
        len(top_touches) >= 3 and base_range >= 0.8 * atr_v
        and base_range <= 5.0 * atr_v
        and newer_lows >= older_lows + 0.05 * atr_v
    )
    if flat_top:
        breakout = trigger["close"] > ceiling + 0.05 * atr_v
        return {"pattern": "FLAT_TOP",
                "stage": "BREAKOUT_CONFIRMED" if breakout else "FORMING",
                "direction": "BULLISH", "confidence": 0.82 if breakout else 0.68,
                "reference_level": round(float(ceiling), 12),
                "reason_codes": ["three_or_more_resistance_tests", "higher_lows_converging"]
                                + (["closed_candle_resistance_break"] if breakout else ["waiting_for_resistance_break"])}

    flat_bottom = (
        len(bottom_touches) >= 3 and base_range >= 0.8 * atr_v
        and base_range <= 5.0 * atr_v
        and newer_highs <= older_highs - 0.05 * atr_v
    )
    if flat_bottom:
        breakout = trigger["close"] < floor - 0.05 * atr_v
        return {"pattern": "FLAT_BOTTOM",
                "stage": "BREAKOUT_CONFIRMED" if breakout else "FORMING",
                "direction": "BEARISH", "confidence": 0.82 if breakout else 0.68,
                "reference_level": round(float(floor), 12),
                "reason_codes": ["three_or_more_support_tests", "lower_highs_converging"]
                                + (["closed_candle_support_break"] if breakout else ["waiting_for_support_break"])}

    return {"pattern": "NONE", "stage": "NO_PATTERN",
            "direction": "NEUTRAL", "confidence": 0.0,
            "reference_level": None, "reason_codes": ["no_qualified_flag_or_flat_level_pattern"]}
