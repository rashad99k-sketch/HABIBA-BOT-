"""Adaptive session-aware entry policy.

This module only classifies the market session and validates new off-session
entries. It never submits orders and never changes open-position management.
Session times use exchange-independent local market clocks with DST support.
"""
from __future__ import annotations

from datetime import datetime, time as wall_time, timedelta, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

SESSION_WINDOWS = (
    ("ASIA", "Asia/Tokyo", wall_time(9, 0), wall_time(15, 0)),
    ("LONDON", "Europe/London", wall_time(8, 0), wall_time(17, 0)),
    ("NEW_YORK", "America/New_York", wall_time(8, 0), wall_time(17, 0)),
)
PRE_SESSION_MINUTES = 30
OFF_SESSION_MIN_ADX = 22.0
OFF_SESSION_MIN_VOLUME_RATIO = 1.25
OFF_SESSION_MAX_SPREAD_PCT = 0.08
MIN_CLOSED_CANDLES = 60


def resolve_session_state(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Return ACTIVE, PRE_SESSION or OFF_SESSION using local session clocks.

    The 30-minute pre-open window intentionally uses the normal strategy mode.
    Weekend periods have no scheduled sessions and therefore use strict mode.
    """
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    active, preparing = [], []
    for name, zone_name, opens, closes in SESSION_WINDOWS:
        local = current.astimezone(ZoneInfo(zone_name))
        if local.weekday() >= 5:
            continue
        minute_now = local.hour * 60 + local.minute
        open_minute = opens.hour * 60 + opens.minute
        close_minute = closes.hour * 60 + closes.minute
        if open_minute <= minute_now < close_minute:
            active.append(name)
        elif open_minute - PRE_SESSION_MINUTES <= minute_now < open_minute:
            preparing.append(name)
    if active:
        phase, mode = "MAIN_SESSION", "NORMAL"
    elif preparing:
        phase, mode = "PRE_SESSION", "NORMAL"
    else:
        phase, mode = "OFF_SESSION", "OFF_SESSION_STRICT"
    return {
        "phase": phase,
        "mode": mode,
        "active_sessions": tuple(active),
        "preparing_sessions": tuple(preparing),
        "checked_at_utc": current.isoformat(),
        "pre_session_minutes": PRE_SESSION_MINUTES,
    }


def evaluate_off_session_entry(
    *,
    frame,
    side: str,
    adx_values,
    plus_di: Optional[float],
    minus_di: Optional[float],
    spread_pct: Optional[float],
) -> Dict[str, Any]:
    """Fail-closed directional/volume/spread gate for OFF_SESSION_STRICT."""
    failed = []
    result: Dict[str, Any] = {
        "allowed": False, "failed": failed, "adx": 0.0, "adx_rising": False,
        "volume_ratio": 0.0, "spread_pct": spread_pct, "trend": "UNKNOWN",
    }
    side = str(side or "").strip().upper()
    if side not in {"BUY", "SELL"}:
        failed.append("INVALID_SIDE")
        return result
    required = {"open", "high", "low", "close", "volume"}
    if frame is None or not required.issubset(set(getattr(frame, "columns", []))):
        failed.append("CLOSED_CANDLE_DATA_MISSING")
        return result
    x = frame.dropna(subset=list(required))
    if len(x) < MIN_CLOSED_CANDLES:
        failed.append("INSUFFICIENT_CLOSED_CANDLES")
        return result
    if adx_values is None or len(adx_values) < 3:
        failed.append("ADX_UNAVAILABLE")
        return result
    try:
        adx_now, adx_prev = float(adx_values.iloc[-1]), float(adx_values.iloc[-2])
        result["adx"] = adx_now
        result["adx_rising"] = adx_now > adx_prev
        if not (adx_now >= OFF_SESSION_MIN_ADX and adx_now > adx_prev):
            failed.append("ADX_NOT_STRONG_AND_RISING")
    except (TypeError, ValueError, AttributeError, IndexError):
        failed.append("ADX_UNAVAILABLE")
    try:
        pdi, mdi = float(plus_di), float(minus_di)
        di_aligned = pdi > mdi if side == "BUY" else mdi > pdi
        if not di_aligned:
            failed.append("DI_DIRECTION_MISMATCH")
    except (TypeError, ValueError):
        failed.append("DI_UNAVAILABLE")
    try:
        closes = x["close"].astype(float)
        ema20 = closes.ewm(span=20, adjust=False).mean()
        ema50 = closes.ewm(span=50, adjust=False).mean()
        if side == "BUY":
            trend_ok = ema20.iloc[-1] > ema50.iloc[-1] and ema20.iloc[-1] > ema20.iloc[-4] and closes.iloc[-1] >= ema20.iloc[-1]
            result["trend"] = "BULLISH"
        else:
            trend_ok = ema20.iloc[-1] < ema50.iloc[-1] and ema20.iloc[-1] < ema20.iloc[-4] and closes.iloc[-1] <= ema20.iloc[-1]
            result["trend"] = "BEARISH"
        if not bool(trend_ok):
            failed.append("EMA_TREND_NOT_ALIGNED")
    except (TypeError, ValueError, IndexError):
        failed.append("EMA_TREND_UNAVAILABLE")
    try:
        volume = x["volume"].astype(float)
        baseline = float(volume.iloc[-21:-1].mean())
        ratio = float(volume.iloc[-1]) / baseline if baseline > 0 else 0.0
        result["volume_ratio"] = ratio
        if ratio < OFF_SESSION_MIN_VOLUME_RATIO:
            failed.append("VOLUME_NOT_EXPANDED")
    except (TypeError, ValueError, IndexError):
        failed.append("VOLUME_UNAVAILABLE")
    try:
        spread = float(spread_pct)
        result["spread_pct"] = spread
        if spread < 0 or spread > OFF_SESSION_MAX_SPREAD_PCT:
            failed.append("SPREAD_TOO_WIDE_OR_UNKNOWN")
    except (TypeError, ValueError):
        failed.append("SPREAD_UNAVAILABLE")
    result["allowed"] = not failed
    return result
