"""Entry-location wait guard for nearby opposing support/resistance."""
from __future__ import annotations

import math
from typing import Any, Dict, Mapping


def evaluate_opposing_zone_guard(
    side: str,
    price: Any,
    atr: Any,
    support_resistance: Any,
    *,
    max_distance_atr: float = 0.75,
    min_strength: float = 5.0,
    min_reaction_atr: float = 0.35,
    max_age_bars: int = 48,
) -> Dict[str, Any]:
    """Hold a direction when price is too close to a confirmed opposing S/R zone.

    SELL is held above/inside confirmed support; BUY is held below/inside
    confirmed resistance. This is a WAIT state, not a forced opposite trade.
    Only closed-candle, confirmed, repeated and reacted zones can block.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return {"blocked": False, "status": "NOT_APPLICABLE", "reason": "INVALID_SIDE"}
    try:
        current, volatility = float(price), float(atr)
    except (TypeError, ValueError, OverflowError):
        return {"blocked": False, "status": "DATA_UNAVAILABLE", "reason": "INVALID_PRICE_OR_ATR"}
    if not (math.isfinite(current) and math.isfinite(volatility) and current > 0 and volatility > 0):
        return {"blocked": False, "status": "DATA_UNAVAILABLE", "reason": "INVALID_PRICE_OR_ATR"}
    if not isinstance(support_resistance, Mapping) or support_resistance.get("status") != "VALID":
        return {"blocked": False, "status": "DATA_UNAVAILABLE", "reason": "SUPPORT_RESISTANCE_UNAVAILABLE"}

    zone_key = "resistances" if direction == "BUY" else "supports"
    zone_kind = "RESISTANCE" if direction == "BUY" else "SUPPORT"
    zones = support_resistance.get(zone_key)
    if not isinstance(zones, (list, tuple)):
        return {"blocked": False, "status": "DATA_UNAVAILABLE", "reason": "ZONE_LIST_UNAVAILABLE"}

    candidates = []
    for zone in zones:
        if not isinstance(zone, Mapping) or str(zone.get("status") or "").upper() not in {"CONFIRMED", "FLIPPED_CONFIRMED", "FAILED_BREAKOUT_CONFIRMED"}:
            continue
        tradeability = str(zone.get("tradeability") or "").upper()
        if tradeability in {"CONSUMED_OR_DAMAGED", "LOW_QUALITY", "OBSERVE_ONLY", "WAIT_BREAKOUT_OR_RETEST"}:
            continue
        try:
            low, high = float(zone.get("low")), float(zone.get("high"))
            strength = float(zone.get("strength"))
            reaction = float(zone.get("reaction_atr"))
            touches = int(zone.get("touches"))
            age = int(zone.get("age_bars"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(v) for v in (low, high, strength, reaction)):
            continue
        if low <= 0 or high <= low or strength < float(min_strength):
            continue
        if touches < 2 or reaction < float(min_reaction_atr) or age < 0 or age > int(max_age_bars):
            continue

        # Only a zone still ahead of the proposed trade can block it.
        if direction == "SELL" and current < low:
            continue
        if direction == "BUY" and current > high:
            continue
        distance = max(low - current, 0.0, current - high) / volatility
        if distance > float(max_distance_atr):
            continue
        candidates.append((distance, -strength, age, zone, low, high, strength, reaction, touches))

    if not candidates:
        return {
            "blocked": False, "status": "CLEAR",
            "reason": "NO_NEARBY_CONFIRMED_OPPOSING_ZONE",
            "checked_zone_type": zone_kind,
        }
    candidates.sort(key=lambda row: (row[0], row[1], row[2]))
    best = candidates[0]
    return {
        "blocked": True,
        "status": "WAIT",
        "reason": "SELL_TOO_CLOSE_TO_CONFIRMED_SUPPORT" if direction == "SELL"
                  else "BUY_TOO_CLOSE_TO_CONFIRMED_RESISTANCE",
        "side": direction,
        "zone_type": zone_kind,
        "zone_low": best[4],
        "zone_high": best[5],
        "distance_atr": round(best[0], 4),
        "strength": best[6],
        "reaction_atr": best[7],
        "touches": best[8],
        "age_bars": best[2],
        "tradeability": str(best[3].get("tradeability") or "UNRATED").upper(),
        "quality": str(best[3].get("quality") or "UNRATED").upper(),
        "defense_ratio": best[3].get("defense_ratio"),
        "deepest_penetration_atr": best[3].get("deepest_penetration_atr"),
        "max_distance_atr": float(max_distance_atr),
    }


def apply_opposing_zone_wait(decision_state: Any, decision_reason: Any, guard: Any):
    """Downgrade ENTRY_READY to a retained WAIT state when location conflicts."""
    state = str(decision_state or "")
    reason = str(decision_reason or "")
    if state == "ENTRY_READY" and isinstance(guard, Mapping) and guard.get("blocked") is True:
        return "WAITING_FOR_CONFIRMATION", str(guard.get("reason") or "WAIT_NEAR_OPPOSING_SUPPORT_RESISTANCE")
    return state, reason


def build_location_context(price: Any, atr: Any, support_resistance: Any, side: Any = None) -> Dict[str, Any]:
    """Build compact, display-only support/resistance context for both hypotheses."""
    try:
        current, volatility = float(price), float(atr)
    except (TypeError, ValueError, OverflowError):
        return {"status": "DATA_UNAVAILABLE", "support": None, "resistance": None}
    if not (math.isfinite(current) and math.isfinite(volatility) and current > 0 and volatility > 0):
        return {"status": "DATA_UNAVAILABLE", "support": None, "resistance": None}
    if not isinstance(support_resistance, Mapping) or support_resistance.get("status") != "VALID":
        return {"status": "DATA_UNAVAILABLE", "support": None, "resistance": None}
    direction = str(side or "").upper()
    if direction not in {"BUY", "SELL"}:
        return {"status": "NOT_LATE_ENTRY", "support": None, "resistance": None}
    if not is_late_entry_location_candidate(direction, current, volatility, support_resistance):
        return {"status": "NOT_LATE_ENTRY", "support": None, "resistance": None}

    def nearest(key: str, kind: str):
        zones = support_resistance.get(key)
        if not isinstance(zones, (list, tuple)):
            return None
        found = []
        for zone in zones:
            if not isinstance(zone, Mapping) or str(zone.get("status") or "").upper() not in {"CONFIRMED", "FLIPPED_CONFIRMED", "FAILED_BREAKOUT_CONFIRMED"}:
                continue
            try:
                low, high = float(zone.get("low")), float(zone.get("high"))
                strength = float(zone.get("strength"))
                touches = int(zone.get("touches"))
                reaction = float(zone.get("reaction_atr"))
                age = int(zone.get("age_bars"))
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(math.isfinite(v) for v in (low, high, strength, reaction)):
                continue
            if (low <= 0 or high <= low or strength < 5.0 or touches < 2
                    or reaction < 0.35 or age < 0 or age > 48):
                continue
            if kind == "SUPPORT" and current < low:
                continue
            if kind == "RESISTANCE" and current > high:
                continue
            distance = max(low - current, 0.0, current - high) / volatility
            if distance <= 1.5:
                found.append((distance, -strength, zone, low, high, strength, touches, reaction))
        if not found:
            return None
        found.sort(key=lambda row: (row[0], row[1]))
        best = found[0]
        return {
            "type": kind, "low": best[3], "high": best[4],
            "distance_atr": round(best[0], 3), "strength": best[5],
            "touches": best[6], "reaction_atr": best[7],
            "status": "NEARBY" if best[0] > 0.75 else "IMMEDIATE",
        }

    support = nearest("supports", "SUPPORT") if direction == "SELL" else None
    resistance = nearest("resistances", "RESISTANCE") if direction == "BUY" else None
    selected_zone = support if direction == "SELL" else resistance
    if selected_zone is None:
        return {"status": "NOT_LATE_ENTRY", "support": None, "resistance": None}
    guard = evaluate_opposing_zone_guard(direction, current, volatility, support_resistance)
    action = "WAIT" if guard.get("blocked") else "CAUTION"
    return {
        "status": "VALID", "candidate_side": direction,
        "support": support, "resistance": resistance,
        "sell_action": action if direction == "SELL" else "NOT_APPLICABLE",
        "buy_action": action if direction == "BUY" else "NOT_APPLICABLE",
        "sell_reason": guard.get("reason") if direction == "SELL" else None,
        "buy_reason": guard.get("reason") if direction == "BUY" else None,
    }


def is_late_entry_location_candidate(side: Any, price: Any, atr: Any, support_resistance: Any,
                                    *, max_distance_atr: float = 1.5) -> bool:
    """Return true only when this side faces a nearby confirmed opposing S/R zone.

    This is a narrow presentation scope for late/poor-location candidates; it does
    not change trade authorization or create an opposite-side signal.
    """
    try:
        direction, current, volatility = str(side or "").upper(), float(price), float(atr)
    except (TypeError, ValueError, OverflowError):
        return False
    if direction not in {"BUY", "SELL"} or not math.isfinite(current) or not math.isfinite(volatility) or current <= 0 or volatility <= 0:
        return False
    if not isinstance(support_resistance, Mapping) or support_resistance.get("status") != "VALID":
        return False
    key = "supports" if direction == "SELL" else "resistances"
    zones = support_resistance.get(key)
    if not isinstance(zones, (list, tuple)):
        return False
    for zone in zones:
        if not isinstance(zone, Mapping) or str(zone.get("status") or "").upper() not in {"CONFIRMED", "FLIPPED_CONFIRMED", "FAILED_BREAKOUT_CONFIRMED"}:
            continue
        try:
            low, high = float(zone.get("low")), float(zone.get("high"))
            strength, reaction = float(zone.get("strength")), float(zone.get("reaction_atr"))
            touches, age = int(zone.get("touches")), int(zone.get("age_bars"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(v) for v in (low, high, strength, reaction)):
            continue
        if low <= 0 or high <= low or strength < 5.0 or reaction < 0.35 or touches < 2 or age < 0 or age > 48:
            continue
        if direction == "SELL" and current < low:
            continue
        if direction == "BUY" and current > high:
            continue
        distance = max(low - current, 0.0, current - high) / volatility
        if distance <= float(max_distance_atr):
            return True
    return False
