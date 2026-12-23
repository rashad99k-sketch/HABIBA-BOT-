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
    """Score opposing-zone failure evidence; advisory only, closed candles only."""
    direction = str(side or "").upper()
    result: Dict[str, Any] = {
        "status": "UNKNOWN", "failure_score": 0, "failure_confirmed": False,
        "warning_stage": 0, "warning": "NONE", "warning_reasons": [],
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
    macd_line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    macd_signal = macd_line.ewm(span=9, adjust=False).mean()
    hist = macd_line - macd_signal
    momentum = close.diff()
    smooth = momentum.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    smooth_abs = momentum.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100.0 * smooth / smooth_abs.replace(0.0, float("nan"))
    tsi_signal = tsi.ewm(span=7, adjust=False).mean()
    vals = [hist.iloc[-1], hist.iloc[-2], hist.iloc[-3], tsi.iloc[-1],
            tsi.iloc[-2], tsi_signal.iloc[-1], tsi_signal.iloc[-2]]
    if not all(_finite(v) for v in vals):
        return result

    rejection_count = 0
    absorption_count = 0
    prior_volume = df["volume"].iloc[-21:-1].mean()
    avg_volume = float(prior_volume) if _finite(prior_volume) and prior_volume > 0 else 0.0
    for _, candle in df.tail(3).iterrows():
        op, hi, lo, cl, vol = (float(candle[k]) for k in ("open","high","low","close","volume"))
        body = abs(cl - op)
        upper = hi - max(op, cl)
        lower = min(op, cl) - lo
        rng = max(hi - lo, 1e-12)
        if direction == "BUY":
            rejection = hi >= float(zone_price) - 0.20 * float(atr) and cl < float(zone_price) and upper >= max(body * 0.8, 0.08 * float(atr))
            wick = upper
            counter_body = cl < op
        else:
            rejection = lo <= float(zone_price) + 0.20 * float(atr) and cl > float(zone_price) and lower >= max(body * 0.8, 0.08 * float(atr))
            wick = lower
            counter_body = cl > op
        rejection_count += int(rejection)
        vol_ratio = vol / avg_volume if avg_volume > 0 else 0.0
        if vol_ratio >= 1.15 and (body / rng <= 0.40 or wick >= body):
            absorption_count += 1

    if direction == "BUY":
        macd_weak = (float(hist.iloc[-1]) < float(hist.iloc[-2]) < float(hist.iloc[-3])
                     or (float(macd_line.iloc[-1]) < float(macd_signal.iloc[-1]) and float(hist.iloc[-1]) < 0))
        tsi_weak = (float(tsi.iloc[-1]) < float(tsi.iloc[-2])
                    and (float(tsi.iloc[-1]) < float(tsi_signal.iloc[-1]) or float(tsi.iloc[-1]) <= 0))
    else:
        macd_weak = (float(hist.iloc[-1]) > float(hist.iloc[-2]) > float(hist.iloc[-3])
                     or (float(macd_line.iloc[-1]) > float(macd_signal.iloc[-1]) and float(hist.iloc[-1]) > 0))
        tsi_weak = (float(tsi.iloc[-1]) > float(tsi.iloc[-2])
                    and (float(tsi.iloc[-1]) > float(tsi_signal.iloc[-1]) or float(tsi.iloc[-1]) >= 0))

    latest_ratio = float(df["volume"].iloc[-1]) / avg_volume if avg_volume > 0 else 0.0
    volume_absorption = absorption_count >= 1 or latest_ratio < 0.75
    score = 0
    reasons = []
    if rejection_count >= 2:
        score += 30
        reasons.append("repeated_closed_candle_rejection")
    elif rejection_count == 1:
        score += 12
        reasons.append("single_rejection_observed")
    if macd_weak:
        score += 20
        reasons.append("macd_histogram_fading_or_crossed")
    if tsi_weak:
        score += 20
        reasons.append("tsi_strength_fading")
    if volume_absorption:
        score += 15
        reasons.append("volume_absorption_or_participation_fade")
    # Warn 1: a nearby strong zone plus the first independent weakness evidence.
    stage1 = rejection_count >= 1 and (macd_weak or tsi_weak or volume_absorption)
    # Warn 2: repeated rejection plus at least two independent weakness domains.
    stage2 = rejection_count >= 2 and sum((macd_weak, tsi_weak, volume_absorption)) >= 2 and score >= 65
    result.update({
        "status": "VALID", "failure_score": int(score),
        "failure_confirmed": bool(stage2), "warning_stage": 2 if stage2 else 1 if stage1 else 0,
        "warning": "EXIT_RISK_CONFIRMED" if stage2 else "CAUTION_ZONE_PUSH_WEAKENING" if stage1 else "NONE",
        "warning_reasons": reasons, "rejection_candles": rejection_count,
        "macd_state": "WEAKENING" if macd_weak else "EXPANDING_OR_NEUTRAL",
        "tsi_state": "WEAKENING" if tsi_weak else "EXPANDING_OR_NEUTRAL",
        "volume_state": "ABSORPTION_OR_FADE" if volume_absorption else "ACTIVE",
        "volume_ratio": round(latest_ratio, 3),
        "reason": "multi_evidence_failed_push" if stage2 else "early_weakness_watch" if stage1 else "continuation_not_invalidated",
    })
    return result
