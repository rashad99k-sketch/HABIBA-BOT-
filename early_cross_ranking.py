from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Optional
import math


def rank_early_cross_candidate(candidate: Mapping[str, Any]) -> tuple:
    """Deterministic ranking key: location fit, zone quality, evidence, then score.

    This is prioritization only. It never authorizes or submits an order.
    Invalid/non-finite values fail low and cannot improve a candidate's rank.
    """
    def number(value: Any, default: float = 0.0) -> float:
        try:
            result = float(value)
            return result if math.isfinite(result) else default
        except (TypeError, ValueError, OverflowError):
            return default

    side = str(candidate.get("side") or "").upper()
    price = number(candidate.get("price"))
    market_intel = candidate.get("market_intelligence") if isinstance(candidate.get("market_intelligence"), Mapping) else {}
    atr = number(candidate.get("atr"))
    if atr <= 0 and price > 0:
        atr_pct = number(market_intel.get("volatility_atr"))
        atr = price * atr_pct / 100.0 if atr_pct > 0 else 0.0

    distances = []
    ob = candidate.get("order_block")
    if isinstance(ob, Mapping) and ob.get("valid", True):
        distance = number(ob.get("distance_atr"), math.inf)
        if distance >= 0 and number(ob.get("strength")) >= 5.0:
            distances.append(distance)

    fvg = candidate.get("fvg")
    if isinstance(fvg, Mapping):
        expected = "BULLISH" if side == "BUY" else "BEARISH" if side == "SELL" else ""
        low, high = number(fvg.get("lower")), number(fvg.get("upper"))
        distance = max(low - price, 0.0, price - high) / atr if atr > 0 and price > 0 and 0 < low < high else math.inf
        if (expected and str(fvg.get("direction") or "").upper() == expected
                and str(fvg.get("status") or "").upper() in {"UNFILLED", "PARTIALLY_FILLED"}
                and number(fvg.get("size_atr")) >= 0.08):
            distances.append(distance)

    sr = candidate.get("support_resistance")
    if isinstance(sr, Mapping):
        key = "supports" if side == "BUY" else "resistances" if side == "SELL" else ""
        for zone in sr.get(key, []) if key else []:
            if not isinstance(zone, Mapping) or str(zone.get("status") or "").upper() != "CONFIRMED":
                continue
            distance = number(zone.get("distance_atr"), math.inf)
            if distance >= 0 and number(zone.get("strength")) >= 5.0:
                distances.append(distance)

    raw_distance = min(distances) if distances else math.inf
    location_distance = raw_distance if math.isfinite(raw_distance) else 999.0
    cross = candidate.get("early_cross") if isinstance(candidate.get("early_cross"), Mapping) else {}
    zone = cross.get("zone") if isinstance(cross.get("zone"), Mapping) else {}
    golden = candidate.get("golden_zone") if isinstance(candidate.get("golden_zone"), Mapping) else {}
    zone_quality = number(zone.get("quality_score"), number(golden.get("score")))
    adx = number(cross.get("adx"), number(candidate.get("adx")))
    di_spread = number(cross.get("di_spread"))
    discovery_score = number(candidate.get("score"), number(candidate.get("discovery_score")))
    accepted_cross = (
        cross.get("status") == "ACCEPT"
        and cross.get("reason") == "EARLY_INSTITUTIONAL_CROSS_CONFIRMED"
        and adx >= 18.0 and zone_quality >= 45.0
    )
    # Nearby eligible location wins first. Within the same location class,
    # prefer better zone quality before cross evidence/momentum and discovery score.
    return (
        location_distance <= 1.5,
        -location_distance if location_distance < 999.0 else -999.0,
        zone_quality,
        accepted_cross,
        adx,
        di_spread,
        discovery_score,
    )
