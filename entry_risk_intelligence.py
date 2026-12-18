"""Immutable entry-risk snapshot helpers for the trade-management advisor.

This module is deliberately advisory: it records what was observable at fill
time and never authorizes, sizes, protects, or executes a trade.
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict

import pandas as pd

def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _num(value: Any, default: float = 0.0) -> float:
    try:
        value = float(value)
        return value if math.isfinite(value) else default
    except (TypeError, ValueError, OverflowError):
        return default


def build_entry_risk_snapshot(
    frame: Any, *, side: str, entry_price: float, atr: float,
    context: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Capture immutable entry-time facts using only the supplied closed bars."""
    ctx = context if isinstance(context, dict) else {}
    direction = str(side or "").upper()
    entry = _num(entry_price)
    atr_value = _num(atr)
    result: Dict[str, Any] = {
        "status": "UNKNOWN", "captured_at": time.time(),
        "side": direction, "entry_price": entry, "atr": atr_value,
        "late_entry": False, "extension_atr": None,
        "opposing_zone_price": 0.0, "opposing_zone_distance_atr": None,
        "opposing_zone_strength": 0.0, "reverse_liquidity_sweep": False,
        "rejection_at_entry": False, "macd_entry_state": "UNKNOWN",
        "tsi_entry_state": "UNKNOWN", "volume_entry_state": "UNKNOWN",
        "entry_zone_low": _num(ctx.get("entry_zone_low")),
        "entry_zone_high": _num(ctx.get("entry_zone_high")),
        "entry_behavior": str(ctx.get("entry_behavior") or "UNKNOWN"),
        "entry_behavior_confidence": _num(ctx.get("entry_behavior_confidence")),
        "reasons": [],
    }
    if direction not in {"BUY", "SELL"} or entry <= 0 or atr_value <= 0:
        result["reasons"] = ["invalid_entry_context"]
        return result

    # A missing/ambiguous side or entry must not be reinterpreted. The market
    # frame is explicitly revalidated by caller as closed bars before use.
    # Freeze support/resistance levels exactly as supplied by the entry pipeline.
    sr = ctx.get("support_resistance") if isinstance(ctx.get("support_resistance"), dict) else {}
    levels = sr.get("resistances" if direction == "BUY" else "supports", [])
    candidates = []
    if isinstance(levels, (list, tuple)):
        for item in levels:
            level = _num(item.get("price") if isinstance(item, dict) else item)
            if level > 0 and ((direction == "BUY" and level > entry) or
                              (direction == "SELL" and level < entry)):
                candidates.append(level)
    if candidates:
        zone = min(candidates, key=lambda x: abs(x-entry))
        result["opposing_zone_price"] = zone
        result["opposing_zone_distance_atr"] = round(abs(zone-entry)/atr_value, 4)
        result["reasons"].append("near_opposing_structure" if abs(zone-entry) <= atr_value else "opposing_structure_recorded")

    # Entry behavior labels are retained as facts; do not infer late entry from
    # a post-fill candle or rewrite the strategy's original classification.
    behavior = result["entry_behavior"].upper()
    result["late_entry"] = any(token in behavior for token in ("LATE_ENTRY", "EXTENDED_ENTRY"))
    if result["late_entry"]:
        result["reasons"].append("entry_pipeline_flagged_late")

    if isinstance(frame, pd.DataFrame) and len(frame) >= 3:
        required = {"open", "high", "low", "close", "volume"}
        if required.issubset(frame.columns):
            candles = frame.tail(80).copy()
            for column in required:
                candles[column] = pd.to_numeric(candles[column], errors="coerce")
            if candles[list(required)].notna().all().all():
                closes = candles["close"]
                if len(closes) >= 9:
                    ema9 = _num(closes.ewm(span=9, adjust=False).mean().iloc[-1])
                    extension = ((entry - ema9) / atr_value) if direction == "BUY" else ((ema9 - entry) / atr_value)
                    result["extension_atr"] = round(extension, 4)
                    if extension >= 1.20:
                        result["late_entry"] = True
                        result["reasons"].append("entry_extended_from_ema9")
                if len(closes) >= 35:
                    macd_line = closes.ewm(span=12, adjust=False).mean() - closes.ewm(span=26, adjust=False).mean()
                    macd_signal = macd_line.ewm(span=9, adjust=False).mean()
                    hist = macd_line - macd_signal
                    momentum = closes.diff()
                    smooth = momentum.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
                    smooth_abs = momentum.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
                    tsi = 100.0 * smooth / smooth_abs.replace(0.0, float("nan"))
                    tsi_signal = tsi.ewm(span=7, adjust=False).mean()
                    values = (hist.iloc[-1], hist.iloc[-2], tsi.iloc[-1], tsi.iloc[-2], tsi_signal.iloc[-1])
                    if all(_finite(value) for value in values):
                        result["macd_entry_state"] = "SUPPORTING" if ((direction == "BUY" and hist.iloc[-1] > 0 and hist.iloc[-1] > hist.iloc[-2]) or (direction == "SELL" and hist.iloc[-1] < 0 and hist.iloc[-1] < hist.iloc[-2])) else "OPPOSING_OR_WEAK"
                        result["tsi_entry_state"] = "SUPPORTING" if ((direction == "BUY" and tsi.iloc[-1] > tsi_signal.iloc[-1] and tsi.iloc[-1] > tsi.iloc[-2]) or (direction == "SELL" and tsi.iloc[-1] < tsi_signal.iloc[-1] and tsi.iloc[-1] < tsi.iloc[-2])) else "OPPOSING_OR_WEAK"
                bars = candles.tail(3)
                last = bars.iloc[-1]
                op, hi, lo, cl, vol = (_num(last[k]) for k in ("open", "high", "low", "close", "volume"))
                body = abs(cl - op)
                upper, lower = hi - max(op, cl), min(op, cl) - lo
                result["rejection_at_entry"] = bool((direction == "BUY" and upper >= max(body * 0.8, atr_value * 0.08) and cl < hi - atr_value * 0.15) or (direction == "SELL" and lower >= max(body * 0.8, atr_value * 0.08) and cl > lo + atr_value * 0.15))
                prior_volume = bars.iloc[:-1]["volume"].mean()
                result["volume_entry_state"] = "HIGH_PARTICIPATION" if prior_volume > 0 and vol / prior_volume >= 1.5 else "NORMAL_OR_UNKNOWN"
                prior_high = _num(bars.iloc[:-1]["high"].max())
                prior_low = _num(bars.iloc[:-1]["low"].min())
                result["reverse_liquidity_sweep"] = bool((direction == "BUY" and hi > prior_high and cl < prior_high) or (direction == "SELL" and lo < prior_low and cl > prior_low))
                if result["rejection_at_entry"]:
                    result["reasons"].append("closed_candle_rejection_at_entry")
                if result["reverse_liquidity_sweep"]:
                    result["reasons"].append("reverse_liquidity_sweep_at_entry")
    result["status"] = "CAPTURED"
    return result
