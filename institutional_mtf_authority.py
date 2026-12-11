"""Multi-timeframe institutional entry authority.

The module is pure: it consumes already-fetched CLOSED OHLCV frames and never
calls an exchange or submits/manages orders. M15 sets the regime, M5 confirms
structure, M3 validates a zone retest/rejection, and M1 confirms execution.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Mapping

import pandas as pd

from trend_momentum_authority import evaluate_trend_momentum_gate


_REQUIRED = {"timestamp", "open", "high", "low", "close", "volume"}
_MIN_BARS = {"M15": 110, "M5": 60, "M3": 60, "M1": 60}


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _clean(frame: Any, label: str):
    if not isinstance(frame, pd.DataFrame) or not _REQUIRED.issubset(frame.columns):
        return None, f"{label}_OHLCV_UNAVAILABLE"
    x = frame.loc[:, sorted(_REQUIRED)].copy()
    for col in _REQUIRED:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    x = x.dropna().sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    if len(x) < _MIN_BARS[label]:
        return None, f"{label}_INSUFFICIENT_CLOSED_BARS"
    if (x[["open", "high", "low", "close"]] <= 0).any().any() or (x.volume < 0).any():
        return None, f"{label}_INVALID_OHLCV"
    if (x.high < x[["open", "close", "low"]].max(axis=1)).any():
        return None, f"{label}_INVALID_HIGH"
    if (x.low > x[["open", "close", "high"]].min(axis=1)).any():
        return None, f"{label}_INVALID_LOW"
    return x, None


def _atr(frame: pd.DataFrame, period: int = 14) -> float:
    previous = frame.close.shift(1)
    tr = pd.concat([
        frame.high - frame.low,
        (frame.high - previous).abs(),
        (frame.low - previous).abs(),
    ], axis=1).max(axis=1)
    value = tr.rolling(period, min_periods=period).mean().iloc[-1]
    return float(value) if _finite(value) and float(value) > 0 else float("nan")


def _m5_structure(frame: pd.DataFrame, side: str) -> Dict[str, Any]:
    atr = _atr(frame)
    if not _finite(atr):
        return {"status": "WAIT", "reason": "M5_ATR_UNAVAILABLE"}
    start = max(20, len(frame) - 12)
    found = None
    for i in range(start, len(frame)):
        prior = frame.iloc[max(0, i - 20):i]
        candle = frame.iloc[i]
        base_volume = float(prior.volume.mean()) if len(prior) else 0.0
        volume_ratio = float(candle.volume) / base_volume if base_volume > 0 else 0.0
        body = abs(float(candle.close) - float(candle.open))
        if side == "BUY":
            level = float(prior.high.max()) if len(prior) else float("inf")
            valid = float(candle.close) > level and float(candle.close) > float(candle.open)
        else:
            level = float(prior.low.min()) if len(prior) else 0.0
            valid = float(candle.close) < level and float(candle.close) < float(candle.open)
        if valid and body >= 0.45 * atr and volume_ratio >= 0.75:
            found = {
                "timestamp": int(candle.timestamp), "level": level,
                "body_atr": round(body / atr, 3),
                "volume_ratio": round(volume_ratio, 3),
            }
    if found is None:
        return {"status": "WAIT", "reason": "M5_DIRECTIONAL_BOS_DISPLACEMENT_NOT_CONFIRMED"}
    return {"status": "ACCEPT", "reason": "M5_CLOSED_BOS_WITH_DISPLACEMENT", **found}


def _m3_retest(frame: pd.DataFrame, side: str, zone_low: float,
               zone_high: float) -> Dict[str, Any]:
    atr = _atr(frame)
    if not _finite(atr):
        return {"status": "WAIT", "reason": "M3_ATR_UNAVAILABLE"}
    midpoint = (zone_low + zone_high) / 2.0
    start = max(0, len(frame) - 6)
    for i in range(len(frame) - 1, start - 1, -1):
        candle = frame.iloc[i]
        touched = float(candle.low) <= zone_high and float(candle.high) >= zone_low
        body = abs(float(candle.close) - float(candle.open))
        if side == "BUY":
            wick = min(float(candle.open), float(candle.close)) - float(candle.low)
            rejected = (float(candle.close) > float(candle.open)
                        and float(candle.close) >= midpoint
                        and wick >= max(body * 0.35, atr * 0.08))
        else:
            wick = float(candle.high) - max(float(candle.open), float(candle.close))
            rejected = (float(candle.close) < float(candle.open)
                        and float(candle.close) <= midpoint
                        and wick >= max(body * 0.35, atr * 0.08))
        if touched and rejected:
            return {
                "status": "ACCEPT", "reason": "M3_ZONE_RETEST_AND_REJECTION_CONFIRMED",
                "timestamp": int(candle.timestamp), "retest_high": float(candle.high),
                "retest_low": float(candle.low), "zone_low": zone_low,
                "zone_high": zone_high, "wick_atr": round(wick / atr, 3),
            }
    return {"status": "WAIT", "reason": "M3_CONFIRMED_ZONE_RETEST_REJECTION_MISSING"}


def _m1_trigger(frame: pd.DataFrame, side: str, retest: Mapping[str, Any],
                reference_price: float | None) -> Dict[str, Any]:
    atr = _atr(frame)
    if not _finite(atr):
        return {"status": "WAIT", "reason": "M1_ATR_UNAVAILABLE"}
    candle = frame.iloc[-1]
    previous = frame.iloc[-2]
    base_volume = float(frame.volume.iloc[-21:-1].mean())
    volume_ratio = float(candle.volume) / base_volume if base_volume > 0 else 0.0
    body = abs(float(candle.close) - float(candle.open))
    if side == "BUY":
        triggered = (
            float(candle.close) > float(retest["retest_high"])
            and float(candle.close) > float(previous.high)
            and float(candle.close) > float(candle.open)
        )
        chase_distance = max(0.0, float(reference_price) - float(candle.close)) if _finite(reference_price) else 0.0
    else:
        triggered = (
            float(candle.close) < float(retest["retest_low"])
            and float(candle.close) < float(previous.low)
            and float(candle.close) < float(candle.open)
        )
        chase_distance = max(0.0, float(candle.close) - float(reference_price)) if _finite(reference_price) else 0.0
    if not triggered or body < 0.20 * atr or volume_ratio < 0.70:
        return {"status": "WAIT", "reason": "M1_CLOSED_DIRECTIONAL_TRIGGER_NOT_CONFIRMED",
                "body_atr": round(body / atr, 3), "volume_ratio": round(volume_ratio, 3)}
    if chase_distance > 0.35 * atr:
        return {"status": "REJECT", "reason": "M1_EXECUTION_CHASE_LIMIT_EXCEEDED",
                "chase_distance_atr": round(chase_distance / atr, 3)}
    return {
        "status": "ACCEPT", "reason": "M1_CLOSED_TRIGGER_CONFIRMED",
        "timestamp": int(candle.timestamp), "trigger_close": float(candle.close),
        "body_atr": round(body / atr, 3), "volume_ratio": round(volume_ratio, 3),
        "chase_distance_atr": round(chase_distance / atr, 3),
    }


def evaluate_institutional_mtf_entry(
    frames: Mapping[str, Any],
    side: str,
    zone: Mapping[str, Any],
    reference_price: float | None = None,
) -> Dict[str, Any]:
    """Fail closed unless all four timeframes agree on one institutional setup."""
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return {"status": "REJECT", "reason": "INVALID_ENTRY_SIDE"}
    if not isinstance(frames, Mapping):
        return {"status": "WAIT", "reason": "MTF_FRAMES_UNAVAILABLE"}
    cleaned = {}
    for label in ("M15", "M5", "M3", "M1"):
        cleaned[label], error = _clean(frames.get(label), label)
        if error:
            return {"status": "WAIT", "reason": error, "failed_timeframe": label}
    try:
        zone_low, zone_high = float(zone.get("low")), float(zone.get("high"))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return {"status": "WAIT", "reason": "INSTITUTIONAL_ZONE_UNAVAILABLE"}
    if not (_finite(zone_low) and _finite(zone_high) and 0 < zone_low < zone_high):
        return {"status": "WAIT", "reason": "INSTITUTIONAL_ZONE_INVALID"}

    m15 = evaluate_trend_momentum_gate(cleaned["M15"], direction)
    if m15.get("status") != "ACCEPT":
        return {"status": m15.get("status", "WAIT"),
                "reason": f"M15_{m15.get('reason', 'AUTHORITY_NOT_ACCEPTED')}",
                "m15": m15}
    m5 = _m5_structure(cleaned["M5"], direction)
    if m5.get("status") != "ACCEPT":
        return {"status": m5["status"], "reason": m5["reason"],
                "m15": m15, "m5": m5}
    m3 = _m3_retest(cleaned["M3"], direction, zone_low, zone_high)
    if m3.get("status") != "ACCEPT":
        return {"status": m3["status"], "reason": m3["reason"],
                "m15": m15, "m5": m5, "m3": m3}
    m1 = _m1_trigger(cleaned["M1"], direction, m3, reference_price)
    if m1.get("status") != "ACCEPT":
        return {"status": m1["status"], "reason": m1["reason"],
                "m15": m15, "m5": m5, "m3": m3, "m1": m1}
    return {
        "status": "ACCEPT", "reason": "INSTITUTIONAL_M15_M5_M3_M1_CONFIRMED",
        "side": direction, "m15": m15, "m5": m5, "m3": m3, "m1": m1,
        "closed_timestamps": {
            label: int(cleaned[label].timestamp.iloc[-1])
            for label in ("M15", "M5", "M3", "M1")
        },
    }
