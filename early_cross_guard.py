from __future__ import annotations

from typing import Any, Mapping
import math


def is_authorized_early_cross(setup: str, early_cross: Any) -> bool:
    """Fail-closed proof check for EARLY_CROSS_CONTINUATION only."""
    if str(setup or "").strip().upper() != "EARLY_CROSS_CONTINUATION":
        return False
    if not isinstance(early_cross, Mapping):
        return False
    zone = early_cross.get("zone")
    if not isinstance(zone, Mapping):
        return False
    try:
        adx = float(early_cross.get("adx"))
        quality = float(zone.get("quality_score"))
        cross_ts = int(early_cross.get("cross_timestamp"))
        retest_ts = int(early_cross.get("retest_timestamp"))
        trigger_ts = int(early_cross.get("trigger_timestamp"))
        zone_ts = int(zone.get("available_timestamp"))
    except (TypeError, ValueError, OverflowError):
        return False
    if not (math.isfinite(adx) and math.isfinite(quality)):
        return False
    return bool(
        early_cross.get("status") == "ACCEPT"
        and early_cross.get("reason") == "EARLY_INSTITUTIONAL_CROSS_CONFIRMED"
        and early_cross.get("side") in {"BUY", "SELL"}
        and adx >= 18.0
        and early_cross.get("adx_rising") is True
        and early_cross.get("retest_confirmed") is True
        and early_cross.get("momentum_path_confirmed") is True
        and retest_ts >= cross_ts
        and zone.get("approval") == "APPROVED"
        and early_cross.get("zone_quality_approval") is True
        and bool(str(zone.get("zone_id") or "").strip())
        and quality >= 60.0
        and cross_ts > 0 and zone_ts > 0 and zone_ts < retest_ts
        and retest_ts <= trigger_ts <= retest_ts + 900_000
        and str(early_cross.get("cross_event_id") or "").endswith(
            (
                f":RETEST:{retest_ts}:TRIGGER:{trigger_ts}:ANCHOR:"
                f"{str(early_cross.get('retest_anchor') or 'INSTITUTIONAL_ZONE')}:ZONE:{str(zone.get('zone_id') or '')}"
            ) if early_cross.get("retest_anchor") else
            f":RETEST:{retest_ts}:TRIGGER:{trigger_ts}:ZONE:{str(zone.get('zone_id') or '')}"
        )
        and int(early_cross.get("cross_age_bars", 999)) <= 2
    )
