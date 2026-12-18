"""Closed-candle, multi-evidence opposing-zone failure assessment.

Pure decision support for the unified trade-management board. It never submits
orders and deliberately requires independent price, momentum and volume clues.
"""
from __future__ import annotations

import math
from typing import Any, Dict

import pandas as pd


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def evaluate_zone_failure_momentum(
    frame: Any, *, side: str, zone_price: float, atr: float
) -> Dict[str, Any]:
    direction = str(side or "").upper()
    result: Dict[str, Any] = {
        "status": "UNKNOWN", "failure_score": 0, "failure_confirmed": False,
        "rejection_candles": 0, "macd_state": "UNKNOWN", "tsi_state": "UNKNOWN",
        "volume_state": "UNKNOWN", "reason": "insufficient_closed_candle_evidence",
    }
    if direction not in {"BUY", "SELL"} or not isinstance(frame, pd.DataFrame):
        return result
    required = {"open", "high", "low", "close", "volume"}
    if not required.issubset(frame.columns) or len(frame) < 60:
        return result
    df = frame.tail(80).copy()
    for col in required:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if df[list(required)].isna().any().any() or not all(
        _finite(v) for v in (zone_price, atr)
    ) or float(zone_price) <= 0 or float(atr) <= 0:
        return result

    close = df["close"]
    fast = close.ewm(span=12, adjust=False).mean()
    slow = close.ewm(span=26, adjust=False).mean()
    macd = fast - slow
    macd_signal = macd.ewm(span=9, adjust=False).mean()
    hist = macd - macd_signal

    momentum = close.diff()
    smooth = momentum.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    smooth_abs = momentum.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100.0 * smooth / smooth_abs.replace(0.0, float("nan"))
    tsi_signal = tsi.ewm(span=7, adjust=False).mean()
    if any(not _finite(v) for v in (
        hist.iloc[-1], hist.iloc[-2], hist.iloc[-3],
        tsi.iloc[-1], tsi.iloc[-2], tsi_signal.iloc[-1], tsi_signal.iloc[-2],
    )):
        return result

    recent = df.tail(3)
    rejection_count = 0
    absorption_count = 0
    for _, candle in recent.iterrows():
        body = abs(float(candle["close"]) - float(candle["open"]))
        upper = float(candle["high"]) - max(float(candle["open"]), float(candle["close"]))
        lower = min(float(candle["open"]), float(candle["close"])) - float(candle["low"])
        if direction == "BUY":
            rejected = (
                float(candle["high"]) >= float(zone_price) - 0.20 * float(atr)
                and float(candle["close"]) < float(zone_price)
                and upper >= max(body * 0.8, 0.08 * float(atr))
            )
            counter_body = float(candle["close"]) < float(candle["open"])
            wick = upper
        else:
            rejected = (
                float(candle["low"]) <= float(zone_price) + 0.20 * float(atr)
                and float(candle["close"]) > float(zone_price)
                and lower >= max(body * 0.8, 0.08 * float(atr))
            )
            counter_body = float(candle["close"]) > float(candle["open"])
            wick = lower
        rejection_count += int(rejected)
        candle_range = max(float(candle["high"]) - float(candle["low"]), 1e-12)
        avg_volume = float(df["volume"].iloc[-21:-1].mean())
        volume_ratio = float(candle["volume"]) / avg_volume if avg_volume > 0 else 0.0
        if volume_ratio >= 1.15 and (body / candle_range <= 0.40 or wick >= body):
            absorption_count += 1

    if direction == "BUY":
        macd_weak = (
            float(hist.iloc[-1]) < float(hist.iloc[-2]) < float(hist.iloc[-3])
            or (float(macd.iloc[-1]) < float(macd_signal.iloc[-1]) and float(hist.iloc[-1]) < 0)
        )
        tsi_weak = (
            float(tsi.iloc[-1]) < float(tsi.iloc[-2])
            and (float(tsi.iloc[-1]) < float(tsi_signal.iloc[-1]) or float(tsi.iloc[-1]) <= 0)
        )
    else:
        macd_weak = (
            float(hist.iloc[-1]) > float(hist.iloc[-2]) > float(hist.iloc[-3])
            or (float(macd.iloc[-1]) > float(macd_signal.iloc[-1]) and float(hist.iloc[-1]) > 0)
        )
        tsi_weak = (
            float(tsi.iloc[-1]) > float(tsi.iloc[-2])
            and (float(tsi.iloc[-1]) > float(tsi_signal.iloc[-1]) or float(tsi.iloc[-1]) >= 0)
        )

    vol_mean = float(df["volume"].iloc[-21:-1].mean())
    current_vol_ratio = float(df["volume"].iloc[-1]) / vol_mean if vol_mean > 0 else 0.0
    volume_absorption = absorption_count >= 1 or current_vol_ratio < 0.75
    score = 0
    score += 25 if rejection_count >= 2 else 12 if rejection_count == 1 else 0
    score += 15 if macd_weak else 0
    score += 15 if tsi_weak else 0
    score += 10 if volume_absorption else 0
    score += 10 if rejection_count >= 2 and (macd_weak or tsi_weak) else 0

    confirmed = rejection_count >= 2 and (macd_weak + tsi_weak + volume_absorption >= 2) and score >= 55
    result.update({
        "status": "VALID", "failure_score": int(score),
        "failure_confirmed": bool(confirmed), "rejection_candles": rejection_count,
        "macd_state": "WEAKENING" if macd_weak else "EXPANDING_OR_NEUTRAL",
        "tsi_state": "WEAKENING" if tsi_weak else "EXPANDING_OR_NEUTRAL",
        "volume_state": "ABSORPTION_OR_FADE" if volume_absorption else "ACTIVE",
        "volume_ratio": round(current_vol_ratio, 3),
        "reason": "multi_evidence_failed_push" if confirmed else "insufficient_confluence_to_exit",
    })
    return result
