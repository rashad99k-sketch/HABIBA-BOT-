"""Execution-free trade risk advisor; produces evidence for TradeManagementBoard only."""
from __future__ import annotations

from copy import deepcopy
from math import isfinite
from typing import Any, Dict, Iterable, Optional


def _num(value: Any) -> Optional[float]:
    try:
        number = float(value)
        return number if isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _zone_strength(zone: Any) -> str:
    if not isinstance(zone, dict):
        return "UNKNOWN"
    status = str(zone.get("status") or "UNKNOWN").upper()
    strength, touches = _num(zone.get("strength")), _num(zone.get("touches"))
    validation = zone.get("validation") if isinstance(zone.get("validation"), dict) else {}
    if str(zone.get("type") or "").upper() == "ORDER_BLOCK" or validation:
        valid = bool(zone.get("valid", validation.get("valid", False)))
        if not valid:
            return "WEAK" if status not in {"UNKNOWN", "INSUFFICIENT_DATA"} else "UNKNOWN"
        if strength is None:
            strength = _num(validation.get("strength"))
        if strength is None:
            strength = _num(zone.get("strength"))
        return "STRONG" if strength is not None and strength >= 5 else "WEAK" if strength is not None else "UNKNOWN"
    if status in {"BROKEN", "INVALID", "UNKNOWN"}:
        return "WEAK" if status == "BROKEN" else "UNKNOWN"
    if strength is None or touches is None:
        return "UNKNOWN"
    return "STRONG" if status == "CONFIRMED" and strength >= 6 and touches >= 2 else "WEAK"


def assess_entry(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Rate the entry snapshot without inventing unavailable evidence."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    reasons = []
    known = 0
    score = 0
    entry_zone = snap.get("entry_zone")
    opposing_zone = snap.get("opposing_zone")
    entry_strength = _zone_strength(entry_zone)
    opposing_strength = _zone_strength(opposing_zone)
    entry_ob_strength = _zone_strength(snap.get("entry_order_block"))
    for label, strength in (("entry_zone", entry_strength), ("opposing_zone", opposing_strength),
                            ("entry_order_block", entry_ob_strength)):
        if strength != "UNKNOWN":
            known += 1
            if strength == "STRONG":
                score += 1 if label == "entry_zone" else -1
                reasons.append(f"{label}_strong")
            else:
                reasons.append(f"{label}_weak")
    quality = _num(snap.get("entry_quality"))
    if quality is not None:
        known += 1
        score += 1 if quality >= 0.7 else -1 if quality < 0.4 else 0
        reasons.append("entry_quality_available")
    mom = snap.get("momentum") if isinstance(snap.get("momentum"), dict) else {}
    for name in ("macd_aligned", "tsi_aligned", "volume_confirmed", "rejection_confirmed", "liquidity_supportive"):
        val = mom.get(name)
        if isinstance(val, bool):
            known += 1
            score += 1 if val else -1
            if not val:
                reasons.append(f"{name}_adverse")
    if known == 0:
        return {"status": "UNKNOWN", "risk": "UNKNOWN", "reasons": ["insufficient_entry_evidence"],
                "entry_zone_strength": entry_strength, "opposing_zone_strength": opposing_strength,
                "entry_order_block_strength": entry_ob_strength}
    early_warning = bool(mom.get("macd_converging") or mom.get("tsi_converging"))
    if early_warning:
        reasons.append("entry_momentum_lines_converging_watch_next_closed_candle")
    if mom.get("macd_opposed") is True:
        reasons.append("macd_already_opposes_entry")
    if mom.get("tsi_opposed") is True:
        reasons.append("tsi_already_opposes_entry")
    risk = "LOW" if score >= 2 and not early_warning else "HIGH" if score <= -2 else "MEDIUM"
    return {"status": "ASSESSED", "risk": risk, "score": score,
            "entry_warning_level": 1 if early_warning else 0,
            "recommendation": "CAUTION" if early_warning else "NONE",
            "entry_zone_strength": entry_strength, "opposing_zone_strength": opposing_strength,
            "entry_order_block_strength": entry_ob_strength,
            "reasons": reasons or ["mixed_or_neutral_evidence"]}


def assess_stop_risk(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Assess the geometry of the already-approved stop; never changes the stop."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    side = str(snap.get("side") or "").upper()
    entry = _num(snap.get("entry_price"))
    stop = None
    for key in ("native_sl_original_price", "stop_loss_price", "sl_price", "synthetic_sl"):
        candidate = _num(snap.get(key))
        if candidate is not None and candidate > 0:
            stop = candidate
            break
    atr = _num(snap.get("atr_at_entry"))
    if side not in {"BUY", "SELL"} or entry is None or entry <= 0 or stop is None or atr is None or atr <= 0:
        return {"status": "UNKNOWN", "stop_risk": "UNKNOWN",
                "distance_price": None, "distance_pct": None, "distance_atr": None,
                "reasons": ["stop_or_entry_atr_evidence_missing"]}
    correctly_placed = stop < entry if side == "BUY" else stop > entry
    distance = abs(entry - stop)
    distance_pct = distance / entry * 100.0
    distance_atr = distance / atr
    reasons = []
    if not correctly_placed or distance <= 0:
        level = "HIGH"
        reasons.append("stop_not_on_protective_side_of_entry")
    elif distance_atr < 0.5:
        level = "HIGH"
        reasons.append("stop_inside_half_atr_noise_buffer")
    elif distance_atr < 1.0:
        level = "MEDIUM"
        reasons.append("stop_within_one_atr")
    else:
        level = "LOW"
        reasons.append("stop_distance_at_least_one_atr")
    exposure = "HIGH" if distance_atr >= 2.5 or distance_pct >= 2.5 else "MEDIUM" if distance_atr >= 1.5 or distance_pct >= 1.5 else "LOW"
    return {"status": "ASSESSED", "stop_risk": level,
            "distance_price": round(distance, 12), "distance_pct": round(distance_pct, 8),
            "distance_atr": round(distance_atr, 8), "stop_price": stop,
            "entry_price": entry, "atr_at_entry": atr,
            "stop_noise_risk": level, "stop_exposure_risk": exposure,
            "reasons": reasons + ["stop_exposure_" + exposure.lower()]}


def _ema(values, period):
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for value in values[1:]:
        out.append(alpha * float(value) + (1.0 - alpha) * out[-1])
    return out


def _indicator_evidence(rows, side, atr_value):
    """Derive closed-candle EMA9, MACD(12,26,9), and TSI(25,13,13)."""
    closes = [_num(row.get("close")) for row in rows if isinstance(row, dict)]
    closes = [v for v in closes if v is not None and v > 0]
    if len(closes) < 35:
        return {"status": "UNKNOWN", "reasons": ["indicator_history_insufficient"]}
    e9 = _ema(closes, 9)
    fast, slow = _ema(closes, 12), _ema(closes, 26)
    macd = [a - b for a, b in zip(fast, slow)]
    signal = _ema(macd, 9)
    hist = [a - b for a, b in zip(macd, signal)]
    delta = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    sm1, sm2 = _ema(delta, 25), _ema(_ema(delta, 25), 13)
    ab1, ab2 = _ema([abs(v) for v in delta], 25), _ema(_ema([abs(v) for v in delta], 25), 13)
    tsi = [100.0 * a / b if b else 0.0 for a, b in zip(sm2, ab2)]
    tsi_sig = _ema(tsi, 13)
    buy = str(side).upper() == "BUY"
    ema_bad = [(closes[i] < e9[i]) if buy else (closes[i] > e9[i]) for i in range(len(closes))]
    ema_streak = 0
    for flag in reversed(ema_bad):
        if not flag:
            break
        ema_streak += 1
    # A single closed candle beyond EMA9 is a test/breach warning, not a
    # confirmed breakdown. Two consecutive closed candles are required.
    ema9_single_close_adverse = ema_streak == 1
    macd_gap = macd[-1] - signal[-1]
    prior_macd_gap = macd[-2] - signal[-2]
    macd_opp = macd_gap < 0 if buy else macd_gap > 0
    macd_cross = (macd_gap < 0 <= prior_macd_gap if buy else macd_gap > 0 >= prior_macd_gap)
    hist_fading = abs(hist[-1]) < abs(hist[-2]) < abs(hist[-3])
    # Early warning: histogram contracts toward zero or MACD/Signal nearly touch.
    # ATR normalization makes the threshold portable across symbols and prices.
    macd_gap_atr = abs(macd_gap) / atr_value if atr_value and atr_value > 0 else None
    hist_atr = abs(hist[-1]) / atr_value if atr_value and atr_value > 0 else None
    hist_contracting = abs(hist[-1]) < abs(hist[-2]) < abs(hist[-3])
    prior_hist_atr = abs(hist[-2]) / atr_value if atr_value and atr_value > 0 else None
    # Require either an actually narrow line gap, a small histogram, or
    # sustained contraction from an already small prior histogram. A single
    # fading candle is not enough to call convergence.
    macd_converging = bool(
        (macd_gap_atr is not None and macd_gap_atr <= 0.08)
        or (hist_atr is not None and hist_atr <= 0.10)
        or (hist_contracting and prior_hist_atr is not None and prior_hist_atr <= 0.20)
    )
    macd_decelerating = False
    if hist_contracting and len(hist) >= 4:
        # Three successive histogram contractions are an early momentum
        # deceleration watch even before the MACD/Signal lines cross.
        macd_decelerating = (
            abs(hist[-1]) < abs(hist[-2]) < abs(hist[-3]) < abs(hist[-4])
        )
    tsi_gap = tsi[-1] - tsi_sig[-1]
    tsi_opp = tsi_gap < 0 if buy else tsi_gap > 0
    tsi_cross = (tsi_gap < 0 <= (tsi[-2] - tsi_sig[-2]) if buy else tsi_gap > 0 >= (tsi[-2] - tsi_sig[-2]))
    tsi_fading = abs(tsi_gap) < abs(tsi[-2] - tsi_sig[-2]) < abs(tsi[-3] - tsi_sig[-3])
    tsi_converging = tsi_fading or abs(tsi_gap) <= 2.0
    prior = rows[-4:-1]
    lows = [_num(x.get("low")) for x in prior if isinstance(x, dict)]
    highs = [_num(x.get("high")) for x in prior if isinstance(x, dict)]
    last_close = _num(rows[-1].get("close")) if rows else None
    boundary = (min(v for v in lows if v is not None) if buy else max(v for v in highs if v is not None)) if (any(v is not None for v in (lows if buy else highs))) else None
    structure_break = last_close is not None and boundary is not None and (last_close < boundary if buy else last_close > boundary)
    distance = abs(closes[-1] - e9[-1]) / atr_value if atr_value and atr_value > 0 else None
    last_row = rows[-1]
    last_low, last_high = _num(last_row.get("low")), _num(last_row.get("high"))
    ema_touch = last_low is not None and last_high is not None and last_low <= e9[-1] <= last_high
    ema_retest_reclaimed = bool(
        ema_touch and (closes[-1] >= e9[-1] if buy else closes[-1] <= e9[-1])
    )
    ema_state = ("EMA9_BREAKDOWN" if ema_streak >= 2 else
                 "EMA9_RETEST_RECLAIMED" if ema_retest_reclaimed else
                 "EMA9_TEST_PENDING" if ema_touch or ema9_single_close_adverse else "EMA9_HOLD")
    flags = {
        "ema9_two_close_break": ema_streak >= 2, "ema9_retest_reclaimed": ema_retest_reclaimed,
        "ema9_single_close_adverse": ema9_single_close_adverse,
        "macd_opposed": macd_opp, "macd_cross_opposed": macd_cross,
        "macd_histogram_fading": hist_fading, "macd_converging_early_warning": macd_converging,
        "macd_sustained_deceleration": macd_decelerating,
        "tsi_opposed": tsi_opp, "tsi_cross_opposed": tsi_cross,
        "tsi_slope_adverse": tsi_fading, "tsi_converging": tsi_converging,
        "closed_structure_break": structure_break,
    }
    return {"status":"ASSESSED","ema9":e9[-1],"ema9_distance_atr":distance,
            "ema9_state":ema_state,"ema9_adverse_closes":ema_streak,
            "ema9_touch":ema_touch,"ema9_retest_reclaimed":ema_retest_reclaimed,
            "ema9_single_close_adverse":ema9_single_close_adverse,
            "macd_line":macd[-1],"macd_signal":signal[-1],"macd_histogram":hist[-1],
            "macd_gap_atr":macd_gap_atr,"macd_histogram_atr":hist_atr,
            "macd_opposed":macd_opp,"macd_cross_opposed":macd_cross,
            "macd_converging":macd_converging,"macd_decelerating":macd_decelerating,
            "macd_histogram_fading":hist_fading,
            "tsi":tsi[-1],"tsi_signal":tsi_sig[-1],"tsi_gap":tsi_gap,
            "tsi_opposed":tsi_opp,"tsi_cross_opposed":tsi_cross,
            "tsi_converging":tsi_converging,"tsi_slope_adverse":tsi_fading,
            "structure_break":structure_break,"reasons":[k for k,v in flags.items() if v]}


class TradeRiskAdvisor:
    """Keep isolated, deduplicated advisory state by trade ID; never issues orders."""
    def __init__(self):
        self._trades: Dict[str, Dict[str, Any]] = {}

    def start_trade(self, trade_id: str, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        key = str(trade_id or "")
        if not key:
            return {"status": "UNKNOWN", "risk": "UNKNOWN", "reasons": ["missing_trade_id"]}
        fixed = deepcopy(snapshot) if isinstance(snapshot, dict) else {}
        assessment = assess_entry(fixed)
        stop_assessment = assess_stop_risk(fixed)
        assessment["stop_risk"] = stop_assessment["stop_risk"]
        assessment["stop_risk_details"] = deepcopy(stop_assessment)
        self._trades[key] = {"snapshot": fixed, "assessment": assessment,
                             "stop_assessment": stop_assessment,
                             "last_candle_ts": None, "warning_level": 0, "last_advice": None}
        return deepcopy(assessment)

    def monitor(self, trade_id: str, candles: Iterable[Dict[str, Any]], *, now: Optional[float] = None,
                timeframe_seconds: Optional[float] = None, roe_pct: Any = None,
                momentum: Optional[Dict[str, Any]] = None,
                opposing_zone: Optional[Dict[str, Any]] = None,
                atr: Any = None) -> Dict[str, Any]:
        key = str(trade_id or "")
        state = self._trades.get(key)
        if state is None:
            return {"status": "UNKNOWN", "warning_level": 0, "recommendation": "NONE",
                    "reasons": ["entry_snapshot_missing"], "trade_id": key or None}
        rows = list(candles or [])
        if not rows or not isinstance(rows[-1], dict):
            return self._unknown(key, "closed_candle_missing", state)
        row = rows[-1]
        ts = _num(row.get("timestamp"))
        o, h, l, c = (_num(row.get(k)) for k in ("open", "high", "low", "close"))
        if None in (ts, o, h, l, c) or min(o, h, l, c) <= 0 or h < max(o, c, l) or l > min(o, c, h):
            return self._unknown(key, "invalid_or_incomplete_closed_candle", state)
        if ts > 1e12:
            ts /= 1000.0
        current_time, tf = _num(now), _num(timeframe_seconds)
        if current_time is not None and tf and current_time - ts > max(2.0 * tf, 300.0):
            return self._unknown(key, "stale_closed_candle", state)
        if state["last_candle_ts"] is not None and ts <= state["last_candle_ts"]:
            return {"status": "DUPLICATE", "trade_id": key, "candle_ts": ts,
                    "warning_level": state["warning_level"], "recommendation": "NONE", "reasons": ["candle_already_processed"]}
        if state["last_candle_ts"] is not None and tf and ts - state["last_candle_ts"] > tf * 1.5:
            return self._unknown(key, "stale_or_gapped_candles", state)
        state["last_candle_ts"] = ts
        side = str(state["snapshot"].get("side") or "").upper()
        if side not in {"BUY", "SELL"}:
            return self._unknown(key, "invalid_trade_side", state)
        zone = opposing_zone if isinstance(opposing_zone, dict) else state["snapshot"].get("opposing_zone")
        zone_strength = _zone_strength(zone)
        atr_v = _num(atr)
        zone_low, zone_high, zone_level = (_num(zone.get(k)) for k in ("low", "high", "level")) if isinstance(zone, dict) else (None, None, None)
        if zone_low is not None and zone_high is not None:
            zone_nearby = zone_low - max(0.25 * atr_v, c * 0.001) <= c <= zone_high + max(0.25 * atr_v, c * 0.001) if atr_v and atr_v > 0 else zone_low <= c <= zone_high
        elif zone_level is not None and atr_v and atr_v > 0:
            zone_nearby = abs(c - zone_level) <= 0.25 * atr_v
        else:
            zone_nearby = False
        previous_level = state["warning_level"]
        mom = momentum if isinstance(momentum, dict) else {}
        vals = {k: _num(v) for k, v in mom.items()}
        indicator = _indicator_evidence(rows, side, atr_v)
        momentum_weak = (any(v is not None and v < 0 for k, v in vals.items() if k.endswith("_directional_score"))
                         or bool(mom.get("macd_opposed")) or bool(mom.get("tsi_opposed"))
                         or bool(indicator.get("macd_opposed")) or bool(indicator.get("tsi_opposed"))
                         or bool(indicator.get("macd_histogram_fading")) or bool(indicator.get("tsi_slope_adverse")))
        vol_weak = vals.get("volume_ratio") is not None and vals["volume_ratio"] < 0.8
        adverse_body = c < o if side == "BUY" else c > o
        upper, lower = h - max(o, c), min(o, c) - l
        span = max(h - l, 1e-12)
        rejection = adverse_body and ((upper / span >= 0.35) if side == "BUY" else (lower / span >= 0.35))
        hist = [x for x in rows[-3:] if isinstance(x, dict)]
        consecutive_rejections = 0
        for candle in reversed(hist):
            co, ch, cl, cc = (_num(candle.get(k)) for k in ("open", "high", "low", "close"))
            if None in (co, ch, cl, cc) or ch <= cl:
                break
            adverse = cc < co if side == "BUY" else cc > co
            wick = (ch - max(co, cc)) / (ch - cl) if side == "BUY" else (min(co, cc) - cl) / (ch - cl)
            if adverse and wick >= 0.25:
                consecutive_rejections += 1
            else:
                break
        breakout_accepted = bool(mom.get("breakout_accepted"))
        strong_reversal_evidence = (
            indicator.get("ema9_adverse_closes", 0) >= 2
            and bool(indicator.get("macd_opposed"))
            and bool(indicator.get("tsi_opposed"))
            and bool(indicator.get("structure_break"))
        )
        if breakout_accepted and not strong_reversal_evidence:
            level = max(0, previous_level - 1)
            reasons = ["accepted_breakout_deescalates_one_warning_level",
                       "closed_candle_breakout_acceptance_momentum_continuation"]
        else:
            level = 0
            reasons = []
            # Early momentum convergence is a caution, not an exit signal.
            # It asks the board to watch the next closed candle for recovery or cross.
            if indicator.get("macd_converging") or indicator.get("macd_decelerating"):
                level = 1
                reasons.append("macd_signal_convergence_early_warning")
            if indicator.get("tsi_converging") and indicator.get("macd_converging"):
                level = max(level, 1)
                reasons.append("macd_tsi_both_converging_watch_next_close")
            if indicator.get("ema9_state") == "EMA9_TEST_PENDING":
                level = max(level, 1)
                reasons.append("ema9_retest_in_progress_wait_for_reclaim_or_break")
            if indicator.get("ema9_state") == "EMA9_RETEST_RECLAIMED":
                reasons.append("ema9_retest_reclaimed_trade_thesis_preserved")
            if zone_strength == "STRONG" and zone_nearby:
                level = max(level, 1); reasons.append("opposing_zone_strong")
            # A rejection candle is a meaningful warning only when it forms
            # at/inside the opposing zone. A red candle elsewhere is not evidence
            # that the identified resistance/support rejected price.
            if rejection and zone_nearby:
                level = max(level, 1)
                reasons.append("closed_candle_rejection_at_opposing_zone")
            if consecutive_rejections >= 2 and zone_nearby and (
                momentum_weak or vol_weak or bool(mom.get("counter_liquidity_sweep"))
            ):
                level = 2
                reasons.append("repeated_rejections_at_opposing_zone_with_confirmed_weakness")
            # Escalate from watch to protect/reassess when convergence becomes
            # an actual opposing cross and TSI confirms weakening, or EMA9 breaks.
            if (indicator.get("macd_cross_opposed") and indicator.get("tsi_opposed")
                    and (indicator.get("ema9_adverse_closes", 0) >= 1 or indicator.get("structure_break"))):
                level = max(level, 2)
                reasons.append("macd_cross_and_tsi_confirm_early_thesis_weakening")
            if momentum_weak:
                reasons.append("momentum_weak")
            if mom.get("macd_opposed"):
                reasons.append("macd_opposes_trade")
            if mom.get("tsi_opposed"):
                reasons.append("tsi_opposes_trade")
            exposure = state["stop_assessment"].get("stop_exposure_risk", "UNKNOWN")
            votes = sum((indicator.get("ema9_adverse_closes", 0) >= 2, bool(indicator.get("macd_opposed")), bool(indicator.get("tsi_opposed")), bool(indicator.get("structure_break"))))
            if exposure == "HIGH" and votes >= 2:
                level = max(level, 2); reasons.append("wide_stop_plus_multiple_independent_reversal_signals")
            if votes >= 4 and (zone_nearby or indicator.get("structure_break")):
                level = 3; reasons.append("confirmed_thesis_failure_multi_factor")
            if vol_weak:
                reasons.append("volume_weak")
            if mom.get("counter_liquidity_sweep"):
                reasons.append("counter_liquidity_sweep")
        state["warning_level"] = level
        recommend = "THESIS_FAILURE_EXIT" if level >= 3 else "PROTECT_OR_REASSESS" if level >= 2 else "CAUTION" if level == 1 else "NONE"
        advice = {"status": "ASSESSED", "trade_id": key, "candle_ts": ts,
                  "warning_level": level, "risk": "HIGH" if level >= 2 else "MEDIUM" if level == 1 else "LOW",
                  "recommendation": recommend, "breakout_accepted": breakout_accepted,
                  "opposing_zone_strength": zone_strength, "opposing_zone_nearby": zone_nearby,
                  "stop_risk": state["stop_assessment"].get("stop_risk", "UNKNOWN"),
                  "stop_risk_details": deepcopy(state["stop_assessment"]),
                  "rejection_count": consecutive_rejections, "indicator_evidence": indicator,
                  "dominance": "OPPOSING_DOMINANT" if indicator.get("macd_opposed") and indicator.get("tsi_opposed") else "TRADE_SIDE_WEAKENING" if momentum_weak else "TRADE_SIDE_DOMINANT",
                  "reasons": reasons or (["no_confirmed_reversal_evidence"] if not breakout_accepted else reasons)}
        state["last_advice"] = advice
        advice["warning_transition"] = "RAISED" if level > previous_level else "CLEARED" if level < previous_level else "UNCHANGED"
        return advice

    @staticmethod
    def _unknown(key: str, reason: str, state: Dict[str, Any]) -> Dict[str, Any]:
        return {"status": "UNKNOWN", "trade_id": key, "warning_level": state["warning_level"],
                "stop_risk": state.get("stop_assessment", {}).get("stop_risk", "UNKNOWN"),
                "stop_risk_details": deepcopy(state.get("stop_assessment", {})),
                "recommendation": "NONE", "reasons": [reason]}

    def close_trade(self, trade_id: str) -> None:
        self._trades.pop(str(trade_id or ""), None)
