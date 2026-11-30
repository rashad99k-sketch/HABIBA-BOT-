"""Side-aware ADX/DI trade monitor.

Pure diagnostics only: it never authorizes entries, changes stops, or closes positions.
ADX measures trend strength; DI+ / DI- provide directional pressure.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Dict, Optional


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
        return number if isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None



def capture_adx_trade_baseline(
    trade_id: str,
    existing: Optional[Dict[str, Any]],
    adx: Any,
    di_plus: Any,
    di_minus: Any,
    *,
    captured_at: float,
    closed_candle_timestamp: float,
) -> Optional[Dict[str, Any]]:
    """Keep a valid baseline for this trade; never lock in missing/invalid data."""
    key = str(trade_id or "").strip()
    if not key:
        return None

    if isinstance(existing, dict) and str(existing.get("trade_id") or "") == key:
        prior = {
            "adx": _finite(existing.get("adx")),
            "di_plus": _finite(existing.get("di_plus")),
            "di_minus": _finite(existing.get("di_minus")),
        }
        if all(value is not None for value in prior.values()):
            return dict(existing)

    values = {
        "adx": _finite(adx),
        "di_plus": _finite(di_plus),
        "di_minus": _finite(di_minus),
    }
    if any(value is None for value in values.values()):
        return None

    return {
        "trade_id": key,
        **values,
        "captured_at": float(captured_at),
        "closed_candle_timestamp": float(closed_candle_timestamp or 0.0),
    }


def evaluate_adx_trade_monitor(
    side: str,
    adx: Any,
    adx_slope: Any,
    di_plus: Any,
    di_minus: Any,
    baseline: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Classify closed-candle ADX strength and DI pressure against trade side."""
    direction = str(side or "").upper()
    value, slope = _finite(adx), _finite(adx_slope)
    plus, minus = _finite(di_plus), _finite(di_minus)
    if direction not in {"BUY", "SELL"}:
        return {"status": "UNAVAILABLE", "reason": "invalid_trade_side", "directional_alignment": "UNKNOWN"}
    if None in (value, slope, plus, minus):
        return {"status": "UNAVAILABLE", "reason": "incomplete_adx_di_data", "directional_alignment": "UNKNOWN"}

    aligned = plus > minus if direction == "BUY" else minus > plus
    opposed = minus > plus if direction == "BUY" else plus > minus
    if abs(plus - minus) < 1e-9:
        alignment = "NEUTRAL"
    else:
        alignment = "WITH_TRADE" if aligned else "AGAINST_TRADE"

    if aligned and slope > 0:
        status = "ADX_STRENGTHENING_WITH_TRADE"
    elif aligned:
        status = "DI_ALIGNED_ADX_WEAKENING"
    elif opposed and slope > 0:
        status = "OPPOSING_DI_PRESSURE_STRENGTHENING"
    elif opposed:
        status = "OPPOSING_DI_PRESSURE_ADX_FADING"
    else:
        status = "DI_NEUTRAL"

    base = baseline if isinstance(baseline, dict) else {}
    base_adx = _finite(base.get("adx"))
    base_plus = _finite(base.get("di_plus"))
    base_minus = _finite(base.get("di_minus"))
    return {
        "status": status,
        "reason": "closed_candle_adx_slope_and_side_aware_di_pressure",
        "side": direction,
        "adx": value,
        "adx_slope": slope,
        "di_plus": plus,
        "di_minus": minus,
        "di_spread": abs(plus - minus),
        "directional_alignment": alignment,
        "adx_delta_from_baseline": value - base_adx if base_adx is not None else None,
        "di_plus_delta_from_baseline": plus - base_plus if base_plus is not None else None,
        "di_minus_delta_from_baseline": minus - base_minus if base_minus is not None else None,
        "baseline_available": base_adx is not None and base_plus is not None and base_minus is not None,
        "management_only": True,
        "exit_authority": False,
    }
