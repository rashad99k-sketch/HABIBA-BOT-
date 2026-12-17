"""Read-only, evidence-based Watchlist entry-readiness diagnostics."""
from __future__ import annotations
import math
from typing import Any, Mapping

def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False

def evaluate_entry_readiness(*, setup_type=None, event_id=None, cross=None,
    early_cross=None, zone=None, retest_confirmed=None, rejection_confirmed=None,
    confirmations=None, adx=None, volume_ratio=None, volume_confirmed=None,
    distance_atr=None, cross_age_bars=None, data_quality=None, decision_state=None,
    entry_authorized=False):
    """Score ten evidence groups; never use Zone Quality or grant authorization."""
    cross = cross if isinstance(cross, Mapping) else {}
    early_cross = early_cross if isinstance(early_cross, Mapping) else {}
    zone = zone if isinstance(zone, Mapping) else {}
    confirmations = confirmations if isinstance(confirmations, Mapping) else {}
    setup = str(setup_type or "").upper()
    event_key = event_id or cross.get("cross_event_id") or early_cross.get("cross_event_id")
    cross_status = str(cross.get("status") or early_cross.get("status") or "").upper()
    cross_ok = cross_status in {"CONFIRMED", "ACCEPT", "VALID"} and bool(event_key)
    price_action = setup in {"LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL",
        "EXHAUSTION_REVERSAL", "TREND_CONTINUATION_RETEST", "ACCEPTANCE_CONTINUATION"} and bool(event_key)
    has_setup_source = cross_ok or price_action or bool(event_key)
    points, evidence, blockers = {}, {}, []
    def add(name, ok, label, partial=0):
        if ok is True:
            points[name], evidence[name] = 10, "CONFIRMED"
        elif partial > 0:
            points[name], evidence[name] = min(10, int(partial)), "PARTIAL"
            blockers.append(label)
        else:
            points[name], evidence[name] = 0, "MISSING" if ok is None else "NOT_CONFIRMED"
            blockers.append(label)
    add("setup_event", has_setup_source, "No confirmed cross or identified setup event")
    zone_id = str(zone.get("zone_id") or zone.get("id") or "")
    zone_status = str(zone.get("status") or zone.get("invalidation_status") or "UNKNOWN").upper()
    add("valid_zone_identity", bool(zone_id) and zone_status in {"VALID","CONFIRMED","FRESH","ACTIVE"},
        "Valid directional zone identity is missing or invalid")
    add("retest", retest_confirmed if isinstance(retest_confirmed, bool) else None, "Retest is not confirmed")
    add("rejection_candle", rejection_confirmed if isinstance(rejection_confirmed, bool) else None,
        "Directional rejection candle is not confirmed")
    macd, tsi = confirmations.get("macd"), confirmations.get("tsi")
    reversal_setup = setup in {
        "LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL", "EXHAUSTION_REVERSAL"
    }
    trend_setup = setup == "TREND_CONTINUATION_RETEST"
    if reversal_setup or trend_setup:
        # These engines have their own closed-candle structural/trigger rules;
        # MACD/TSI is not a shared prerequisite and must not depress their readiness.
        points["momentum"], evidence["momentum"] = 10, "NOT_REQUIRED_FOR_SETUP"
    else:
        add("momentum", macd is True and tsi is True, "MACD and TSI confirmation incomplete",
            5 if macd is True or tsi is True else 0)
    adx_value = float(adx) if _finite(adx) else None
    add("adx", adx_value >= 18 if adx_value is not None else None, "ADX unavailable or below 18")
    vol = float(volume_ratio) if _finite(volume_ratio) else None
    if reversal_setup:
        points["volume"], evidence["volume"] = 10, "NOT_REQUIRED_FOR_SETUP"
    elif trend_setup:
        add(
            "volume",
            volume_confirmed if isinstance(volume_confirmed, bool) else None,
            "Continuation BOS volume has not been confirmed",
        )
    else:
        add("volume", vol >= 1.0 if vol is not None else None, "Volume unavailable or below baseline")
    dist = float(distance_atr) if _finite(distance_atr) else None
    add("entry_location", dist <= 1.5 if dist is not None else None,
        "Price-to-zone distance unavailable or exceeds 1.5 ATR")
    age = int(cross_age_bars) if _finite(cross_age_bars) else None
    add("event_freshness", age <= 48 if age is not None else bool(price_action and event_key),
        "Setup freshness unavailable or stale")
    add("closed_candle_data", str(data_quality or "").upper() == "VALID_CLOSED_CANDLES",
        "Validated closed-candle data unavailable")
    score = sum(points.values()) if has_setup_source or str(data_quality or "").upper() == "VALID_CLOSED_CANDLES" or zone_id else None
    if score is None:
        status = "INSUFFICIENT DATA"
        blockers.insert(0, "No usable setup, zone, or closed-candle evidence source")
    elif score >= 80:
        status = "HIGH PROGRESS · AUTHORITY REQUIRED"
    elif score >= 50:
        status = "SETUP DEVELOPING"
    elif score > 0:
        status = "EARLY MONITORING"
    else:
        status = "WAITING FOR EVIDENCE"
    authorized = bool(entry_authorized)
    return {"score": score, "status": status, "points": points, "evidence": evidence,
        "blockers": list(dict.fromkeys(blockers)), "entry_authorized": authorized,
        "authority_state": str(decision_state or "UNKNOWN"),
        "authority_note": "AUTHORIZED BY EXISTING ENTRY AUTHORITY" if authorized else
            "NOT AUTHORIZED · READINESS SCORE CANNOT AUTHORIZE AN ENTRY"}
