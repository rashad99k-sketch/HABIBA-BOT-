"""Closed-candle EMA9 / UTC-session VWAP prerequisite for the unified M15 entry path.

This module computes entry evidence only. It does not discover setups, authorize
orders, manage open positions, or submit exchange requests.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from roro_confluence import closed_candles, compute_session_vwap, timeframe_seconds


def confirmed_m15_cross(frame: Any, *, now_ms: Optional[int] = None,
                        max_age_bars: int = 16) -> Dict[str, Any]:
    """Return the newest directional EMA9/session VWAP cross in completed M15 bars."""
    out: Dict[str, Any] = {
        "valid": False, "direction": None, "cross_timestamp": None,
        "last_closed_timestamp": None, "bars_since_cross": None,
        "ema9": None, "session_vwap": None, "reason": "invalid_or_insufficient_m15_data",
    }
    try:
        if not isinstance(frame, pd.DataFrame):
            return out
        if now_ms is None:
            import time
            now_ms = int(time.time() * 1000)
        x = closed_candles(frame, timeframe_seconds("15m"), now_ms=int(now_ms))
        if len(x) < 55:
            return out
        ts = pd.to_numeric(x["timestamp"], errors="coerce")
        if ts.isna().any() or (ts < 10**12).any():
            out["reason"] = "timestamps_must_be_unix_milliseconds"
            return out
        spacing = ts.diff().dropna()
        positive = spacing[spacing > 0]
        if len(positive) >= 5 and not 0.80 <= float(positive.median()) / 900_000 <= 1.20:
            out["reason"] = "timeframe_is_not_m15"
            return out
        vwap = compute_session_vwap(x, timeframe_seconds("15m"), now_ms=int(now_ms))
        if vwap is None:
            out["reason"] = "complete_utc_session_vwap_unavailable"
            return out
        ema9 = x["close"].astype(float).ewm(span=9, adjust=False, min_periods=9).mean()
        gap = ema9 - vwap
        if not np.isfinite(gap.iloc[-1]) or not np.isfinite(gap.iloc[-2]):
            out["reason"] = "nonfinite_ema_vwap_values"
            return out
        max_age = max(1, int(max_age_bars))
        first = max(1, len(x) - max_age - 1)
        event = None
        for i in range(len(x) - 1, first - 1, -1):
            previous, current = float(gap.iloc[i - 1]), float(gap.iloc[i])
            if previous <= 0 < current:
                event = ("BULLISH", i)
                break
            if previous >= 0 > current:
                event = ("BEARISH", i)
                break
        out.update({
            "last_closed_timestamp": int(x.timestamp.iloc[-1]),
            "ema9": float(ema9.iloc[-1]),
            "session_vwap": float(vwap.iloc[-1]),
        })
        if event is None:
            out["reason"] = "no_fresh_closed_m15_ema9_vwap_cross"
            return out
        direction, cross_idx = event
        age = len(x) - 1 - cross_idx
        if age > max_age:
            out["reason"] = "ema9_vwap_cross_expired"
            return out
        out.update({
            "valid": True, "direction": direction,
            "cross_timestamp": int(x.timestamp.iloc[cross_idx]),
            "bars_since_cross": int(age), "reason": "confirmed_closed_m15_cross",
            "ema9_at_cross": float(ema9.iloc[cross_idx]),
            "session_vwap_at_cross": float(vwap.iloc[cross_idx]),
        })
        return out
    except Exception as exc:
        out["reason"] = f"cross_calculation_error:{type(exc).__name__}"
        return out


def gate_institutional_decision(decision: Any, cross: Dict[str, Any],
                                side: str) -> Any:
    """Require a matched fresh cross that predates the structural setup event."""
    from roro_institutional import DecisionState, InstitutionalDecision

    if not isinstance(decision, InstitutionalDecision):
        return decision
    if decision.state != DecisionState.ENTRY_READY.value:
        return decision
    direction = str(side or "").upper()
    expected_cross = "BULLISH" if direction == "BUY" else "BEARISH"
    if not isinstance(cross, dict) or not cross.get("valid") or cross.get("direction") != expected_cross:
        return replace(
            decision, state=DecisionState.WAITING_FOR_CONFIRMATION.value,
            reason="waiting_for_matching_confirmed_m15_ema9_vwap_cross",
            rejection_reasons=tuple(decision.rejection_reasons) + ("ema9_vwap_cross_required",),
        )
    cross_ts = int(cross.get("cross_timestamp") or 0)
    origin_ts = int(decision.origin_timestamp or 0)
    if cross_ts <= 0 or origin_ts <= 0:
        return replace(
            decision, state=DecisionState.REJECTED.value,
            reason="cross_or_structural_event_timestamp_missing",
            rejection_reasons=tuple(decision.rejection_reasons) + ("cross_event_timestamp_unavailable",),
        )
    if origin_ts < cross_ts:
        return replace(
            decision, state=DecisionState.REJECTED.value,
            reason="institutional_setup_predates_ema9_vwap_opportunity",
            rejection_reasons=tuple(decision.rejection_reasons) + ("structural_event_predates_cross",),
        )
    evidence = tuple(decision.evidence) + (
        f"EMA9_VWAP_M15_{expected_cross}_CROSS:{cross_ts}",
        "PATTERN_A_INSTITUTIONAL_LIQUIDITY_REVERSAL" if "REVERSAL" in decision.setup_type.upper()
        else "PATTERN_B_INSTITUTIONAL_TREND_CONTINUATION",
    )
    return replace(decision, evidence=evidence)
