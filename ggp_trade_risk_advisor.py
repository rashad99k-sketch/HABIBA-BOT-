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
    risk = "LOW" if score >= 2 else "HIGH" if score <= -2 else "MEDIUM"
    return {"status": "ASSESSED", "risk": risk, "score": score,
            "entry_zone_strength": entry_strength, "opposing_zone_strength": opposing_strength,
            "entry_order_block_strength": entry_ob_strength,
            "reasons": reasons or ["mixed_or_neutral_evidence"]}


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
        self._trades[key] = {"snapshot": fixed, "assessment": assessment,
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
        momentum_weak = (any(v is not None and v < 0 for k, v in vals.items() if k.endswith("_directional_score"))
                         or bool(mom.get("macd_opposed")) or bool(mom.get("tsi_opposed")))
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
        if breakout_accepted:
            level = max(0, previous_level - 1)
            reasons = ["accepted_breakout_deescalates_one_warning_level",
                       "closed_candle_breakout_acceptance_momentum_continuation"]
        else:
            level = 0
            reasons = []
            if zone_strength == "STRONG" and zone_nearby:
                level = 1; reasons.append("opposing_zone_strong")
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
            if momentum_weak:
                reasons.append("momentum_weak")
            if mom.get("macd_opposed"):
                reasons.append("macd_opposes_trade")
            if mom.get("tsi_opposed"):
                reasons.append("tsi_opposes_trade")
            if vol_weak:
                reasons.append("volume_weak")
            if mom.get("counter_liquidity_sweep"):
                reasons.append("counter_liquidity_sweep")
        state["warning_level"] = level
        pnl = _num(roe_pct)
        recommend = "PROTECT_PROFIT_OR_EARLY_HARVEST" if level >= 2 and pnl is not None and pnl > 0 else "NONE"
        advice = {"status": "ASSESSED", "trade_id": key, "candle_ts": ts,
                  "warning_level": level, "risk": "HIGH" if level >= 2 else "MEDIUM" if level == 1 else "LOW",
                  "recommendation": recommend, "breakout_accepted": breakout_accepted,
                  "opposing_zone_strength": zone_strength, "opposing_zone_nearby": zone_nearby,
                  "rejection_count": consecutive_rejections,
                  "reasons": reasons or (["no_confirmed_reversal_evidence"] if not breakout_accepted else reasons)}
        state["last_advice"] = advice
        advice["warning_transition"] = "RAISED" if level > previous_level else "CLEARED" if level < previous_level else "UNCHANGED"
        return advice

    @staticmethod
    def _unknown(key: str, reason: str, state: Dict[str, Any]) -> Dict[str, Any]:
        return {"status": "UNKNOWN", "trade_id": key, "warning_level": state["warning_level"],
                "recommendation": "NONE", "reasons": [reason]}

    def close_trade(self, trade_id: str) -> None:
        self._trades.pop(str(trade_id or ""), None)
