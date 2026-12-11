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


def _m15_exhaustion(frame: pd.DataFrame, side: str) -> Dict[str, Any]:
    """Block only when several independent signs show a mature impulse is fading."""
    high, low, close, open_ = frame.high, frame.low, frame.close, frame.open
    previous = close.shift(1)
    tr = pd.concat([high-low, (high-previous).abs(), (low-previous).abs()], axis=1).max(axis=1)
    up, down = high.diff(), -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    alpha = 1.0 / 14.0
    atr = tr.ewm(alpha=alpha, adjust=False, min_periods=14).mean()
    plus_di = 100.0 * plus_dm.ewm(alpha=alpha, adjust=False, min_periods=14).mean() / atr.replace(0, float("nan"))
    minus_di = 100.0 * minus_dm.ewm(alpha=alpha, adjust=False, min_periods=14).mean() / atr.replace(0, float("nan"))
    dx = 100.0 * (plus_di-minus_di).abs() / (plus_di+minus_di).replace(0, float("nan"))
    adx = dx.ewm(alpha=alpha, adjust=False, min_periods=14).mean()
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    macd_signal = macd.ewm(span=9, adjust=False).mean()
    hist = macd - macd_signal
    momentum = close.diff()
    tsi_num = momentum.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi_den = momentum.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100.0 * tsi_num / tsi_den.replace(0, float("nan"))
    tsi_signal = tsi.ewm(span=7, adjust=False).mean()
    values = [atr.iloc[-1], adx.iloc[-1], adx.iloc[-3],
              plus_di.iloc[-1], plus_di.iloc[-3], minus_di.iloc[-1], minus_di.iloc[-3],
              hist.iloc[-1], hist.iloc[-2], hist.iloc[-3],
              tsi.iloc[-1], tsi.iloc[-2], tsi.iloc[-3], tsi_signal.iloc[-1]]
    if not all(_finite(value) for value in values):
        return {"status": "WAIT", "reason": "M15_EXHAUSTION_DATA_UNAVAILABLE"}
    volatility = float(atr.iloc[-1])
    adx_now, adx_old = float(adx.iloc[-1]), float(adx.iloc[-3])
    tsi_rising = float(tsi.iloc[-1]) > float(tsi.iloc[-2]) > float(tsi.iloc[-3])
    tsi_falling = float(tsi.iloc[-1]) < float(tsi.iloc[-2]) < float(tsi.iloc[-3])
    hist_rising = float(hist.iloc[-1]) > float(hist.iloc[-2]) > float(hist.iloc[-3])
    hist_falling = float(hist.iloc[-1]) < float(hist.iloc[-2]) < float(hist.iloc[-3])
    ema50 = close.ewm(span=50, adjust=False).mean().iloc[-1]
    if side == "SELL":
        spread_now = float(minus_di.iloc[-1] - plus_di.iloc[-1])
        spread_old = float(minus_di.iloc[-3] - plus_di.iloc[-3])
        momentum_fading = (hist_rising and tsi_rising) or (
            float(tsi.iloc[-1]) > float(tsi_signal.iloc[-1]) and float(tsi.iloc[-1]) < 0
        )
        pressure_fading = adx_now >= 25.0 and adx_now < adx_old and spread_now < spread_old
        extreme = float(low.iloc[-30:].min())
        distance = (float(close.iloc[-1]) - extreme) / volatility
        extension = (float(ema50) - float(close.iloc[-1])) / volatility
        counter = float(close.iloc[-1]) > float(open_.iloc[-1]) and (
            float(close.iloc[-1]) - float(open_.iloc[-1]) >= 0.30 * volatility
        )
    else:
        spread_now = float(plus_di.iloc[-1] - minus_di.iloc[-1])
        spread_old = float(plus_di.iloc[-3] - minus_di.iloc[-3])
        momentum_fading = (hist_falling and tsi_falling) or (
            float(tsi.iloc[-1]) < float(tsi_signal.iloc[-1]) and float(tsi.iloc[-1]) > 0
        )
        pressure_fading = adx_now >= 25.0 and adx_now < adx_old and spread_now < spread_old
        extreme = float(high.iloc[-30:].max())
        distance = (extreme - float(close.iloc[-1])) / volatility
        extension = (float(close.iloc[-1]) - float(ema50)) / volatility
        counter = float(close.iloc[-1]) < float(open_.iloc[-1]) and (
            float(open_.iloc[-1]) - float(close.iloc[-1]) >= 0.30 * volatility
        )
    terminal_rejection = extension >= 1.0 and distance <= 0.65 and counter
    flags = {
        "momentum_fading": bool(momentum_fading),
        "adx_di_pressure_fading": bool(pressure_fading),
        "terminal_extension_rejection": bool(terminal_rejection),
    }
    active = sum(flags.values())
    return {
        "status": "EXHAUSTION_RISK" if active >= 2 else "CLEAR",
        "reason": "MULTI_SIGNAL_LATE_TREND_EXHAUSTION" if active >= 2 else "NO_MULTI_SIGNAL_EXHAUSTION",
        "signals": flags, "active_signals": int(active),
        "adx": round(adx_now, 3), "adx_delta_2_bars": round(adx_now-adx_old, 3),
        "di_spread": round(spread_now, 3), "di_spread_delta_2_bars": round(spread_now-spread_old, 3),
        "extension_atr": round(extension, 3), "distance_from_30bar_extreme_atr": round(distance, 3),
    }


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
    latest = frame.iloc[-1]
    # A close decisively through the far edge invalidates the setup; do not
    # reuse an older wick rejection after the zone has already failed.
    invalidation_buffer = 0.10 * atr
    if side == "BUY" and float(latest.close) < zone_low - invalidation_buffer:
        return {"status": "REJECT", "reason": "M3_SUPPORT_ZONE_CLOSED_THROUGH"}
    if side == "SELL" and float(latest.close) > zone_high + invalidation_buffer:
        return {"status": "REJECT", "reason": "M3_RESISTANCE_ZONE_CLOSED_THROUGH"}
    start = max(0, len(frame) - 6)
    base_volume = float(frame.volume.iloc[-21:-1].mean())
    for i in range(len(frame) - 1, start - 1, -1):
        candle = frame.iloc[i]
        touched = float(candle.low) <= zone_high and float(candle.high) >= zone_low
        body = abs(float(candle.close) - float(candle.open))
        volume_ratio = float(candle.volume) / base_volume if base_volume > 0 else 0.0
        if side == "BUY":
            wick = min(float(candle.open), float(candle.close)) - float(candle.low)
            rejected = (float(candle.close) > float(candle.open)
                        and float(candle.close) >= midpoint
                        and float(candle.close) > float(frame.close.iloc[i-1])
                        and body >= 0.15 * atr
                        and volume_ratio >= 0.85
                        and wick >= max(body * 0.35, atr * 0.08))
        else:
            wick = float(candle.high) - max(float(candle.open), float(candle.close))
            rejected = (float(candle.close) < float(candle.open)
                        and float(candle.close) <= midpoint
                        and float(candle.close) < float(frame.close.iloc[i-1])
                        and body >= 0.15 * atr
                        and volume_ratio >= 0.85
                        and wick >= max(body * 0.35, atr * 0.08))
        if touched and rejected:
            return {
                "status": "ACCEPT", "reason": "M3_ZONE_RETEST_AND_REJECTION_CONFIRMED",
                "timestamp": int(candle.timestamp), "retest_high": float(candle.high),
                "retest_low": float(candle.low), "zone_low": zone_low,
                "zone_high": zone_high, "wick_atr": round(wick / atr, 3),
                "body_atr": round(body / atr, 3), "volume_ratio": round(volume_ratio, 3),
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
    exhaustion = _m15_exhaustion(cleaned["M15"], direction)
    if exhaustion.get("status") == "WAIT":
        return {"status": "WAIT", "reason": exhaustion.get("reason"), "m15": m15,
                "exhaustion": exhaustion}
    if exhaustion.get("status") == "EXHAUSTION_RISK":
        return {"status": "REJECT", "reason": "M15_LATE_TREND_EXHAUSTION",
                "m15": m15, "exhaustion": exhaustion}
    m5 = _m5_structure(cleaned["M5"], direction)
    if m5.get("status") != "ACCEPT":
        return {"status": m5["status"], "reason": m5["reason"],
                "m15": m15, "m5": m5}
    if int(cleaned["M15"].timestamp.iloc[-1]) > int(m5["timestamp"]):
        return {"status": "WAIT", "reason": "MTF_CANDLE_SEQUENCE_INVALID",
                "m15": m15, "m5": m5}
    m3 = _m3_retest(cleaned["M3"], direction, zone_low, zone_high)
    if m3.get("status") != "ACCEPT":
        return {"status": m3["status"], "reason": m3["reason"],
                "m15": m15, "m5": m5, "m3": m3}
    try:
        zone_timestamp = int(zone.get("available_timestamp"))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return {"status": "WAIT", "reason": "INSTITUTIONAL_ZONE_TIMESTAMP_UNAVAILABLE",
                "m15": m15, "m5": m5, "m3": m3}
    if zone_timestamp <= 0 or int(m3["timestamp"]) <= zone_timestamp:
        return {"status": "WAIT", "reason": "M3_RETEST_PRECEDES_KNOWN_INSTITUTIONAL_ZONE",
                "m15": m15, "m5": m5, "m3": m3}
    if int(m3["timestamp"]) <= int(m5["timestamp"]):
        return {"status": "WAIT", "reason": "M3_RETEST_PRECEDES_M5_STRUCTURE",
                "m15": m15, "m5": m5, "m3": m3}
    if int(cleaned["M1"].timestamp.iloc[-1]) <= int(m3["timestamp"]):
        return {"status": "WAIT", "reason": "M1_TRIGGER_NOT_AFTER_M3_RETEST",
                "m15": m15, "m5": m5, "m3": m3}
    m1 = _m1_trigger(cleaned["M1"], direction, m3, reference_price)
    if m1.get("status") != "ACCEPT":
        return {"status": m1["status"], "reason": m1["reason"],
                "m15": m15, "m5": m5, "m3": m3, "m1": m1}
    return {
        "status": "ACCEPT", "reason": "INSTITUTIONAL_M15_M5_M3_M1_CONFIRMED",
        "side": direction, "m15": m15, "exhaustion": exhaustion, "m5": m5, "m3": m3, "m1": m1,
        "closed_timestamps": {
            label: int(cleaned[label].timestamp.iloc[-1])
            for label in ("M15", "M5", "M3", "M1")
        },
    }
