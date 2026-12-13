"""Identity and evidence helpers for the causal institutional entry zone.

Pure policy helpers only: no exchange calls, state mutation, or order execution.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Dict, Mapping, Optional


def _number(value: Any) -> Optional[float]:
    try:
        result = float(value)
        return result if isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def build_entry_zone_identity(early_cross: Any, setup_type: str, event_id: str,
                              entry_timestamp: float = 0.0) -> Optional[Dict[str, Any]]:
    """Freeze the approved zone selected by the cross; never choose a later zone."""
    if not isinstance(early_cross, Mapping):
        return None
    zone = early_cross.get("zone")
    if not isinstance(zone, Mapping):
        return None
    side = str(early_cross.get("side") or "").upper()
    low, high = _number(zone.get("low")), _number(zone.get("high"))
    quality = _number(zone.get("quality_score"))
    zone_id = str(zone.get("zone_id") or "").strip()
    cross_ts = _number(early_cross.get("cross_timestamp"))
    if not (
        str(setup_type or "").upper() == "EARLY_CROSS_CONTINUATION"
        and early_cross.get("status") == "ACCEPT"
        and zone.get("approval") == "APPROVED"
        and side in {"BUY", "SELL"}
        and low is not None and high is not None and 0 < low < high
        and quality is not None and quality >= 60.0
        and zone_id and cross_ts is not None and cross_ts > 0
    ):
        return None
    return {
        "zone_id": zone_id,
        "kind": str(zone.get("kind") or "UNKNOWN").upper(),
        "direction": str(zone.get("direction") or "UNKNOWN").upper(),
        "side": side,
        "low": low,
        "high": high,
        "quality_score": quality,
        "approval": "APPROVED",
        "status_at_entry": str(zone.get("status") or "UNKNOWN").upper(),
        "created_timestamp": _number(zone.get("created_timestamp")),
        "available_timestamp": _number(zone.get("available_timestamp")),
        "cross_timestamp": cross_ts,
        "entry_timestamp": _number(entry_timestamp) or 0.0,
        "entry_event_id": str(event_id or ""),
        "confluence_count": int(_number(zone.get("confluence_count")) or 0),
        "touch_count": int(_number(zone.get("touch_count")) or 0),
        "mitigation_count": int(_number(zone.get("mitigation_count")) or 0),
        "liquidity_sweep_confirmed": zone.get("liquidity_sweep_confirmed") is True,
        "prior_rejection_confirmed": zone.get("prior_rejection_confirmed") is True,
    }


def same_zone_identity(entry_identity: Any, observed_zone_id: Any,
                       observed_low: Any = None, observed_high: Any = None) -> bool:
    """Prevent later market updates from silently swapping the monitored zone."""
    if not isinstance(entry_identity, Mapping):
        return False
    expected_id = str(entry_identity.get("zone_id") or "")
    if not expected_id or str(observed_zone_id or "") != expected_id:
        return False
    low, high = _number(entry_identity.get("low")), _number(entry_identity.get("high"))
    seen_low, seen_high = _number(observed_low), _number(observed_high)
    return bool(
        low is not None and high is not None and seen_low is not None and seen_high is not None
        and abs(low - seen_low) <= max(abs(low), 1.0) * 1e-10
        and abs(high - seen_high) <= max(abs(high), 1.0) * 1e-10
    )


def evaluate_zone_reversal_evidence(market_intelligence: Any, entry_identity: Any,
                                    side: str, structural_shift: Any,
                                    strategy_momentum: Any) -> Dict[str, Any]:
    """Require same-zone failed-breakout + opposing closed structure + confirmed momentum reversal."""
    mi = market_intelligence if isinstance(market_intelligence, Mapping) else {}
    momentum = strategy_momentum if isinstance(strategy_momentum, Mapping) else {}
    direction = str(side or "").upper()
    expected_opposite_shift = "BEARISH_SHIFT" if direction == "BUY" else "BULLISH_SHIFT"
    checks = {
        "identity_match": same_zone_identity(
            entry_identity, mi.get("entry_zone_id"),
            mi.get("entry_zone_low"), mi.get("entry_zone_high"),
        ),
        "fresh_confirmed_failed_breakout": (
            str(mi.get("zone_event") or "").upper() == "FAILED_BREAKOUT"
            and mi.get("zone_event_confirmed") is True
            and mi.get("zone_event_fresh") is True
            and str(mi.get("zone_side") or "").upper() == direction
            and (_number(mi.get("zone_event_confidence")) or 0.0) >= 0.75
            and (_number(mi.get("failed_breakout_streak")) or 0.0) >= 2
        ),
        "opposing_structure": str(structural_shift or "").upper() == expected_opposite_shift,
        "confirmed_momentum_reversal": (
            str(momentum.get("status") or "").upper() == "READY"
            and momentum.get("reversal_confirmed") is True
        ),
    }
    confirmed = direction in {"BUY", "SELL"} and all(checks.values())
    return {
        "confirmed": confirmed,
        "classification": "ZONE_REVERSAL_CONFIRMED" if confirmed else "UNCONFIRMED",
        "checks": checks,
        "reason_codes": tuple(key for key, passed in checks.items() if passed),
    }
