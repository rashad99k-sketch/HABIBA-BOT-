"""Shared closed-candle MACD/TSI confluence scoring for all entry strategies.

This is a ranking/confluence component, never a hard entry veto. Structural setup
validation and execution authorization remain with their existing owners.
"""
from __future__ import annotations

import math
from typing import Any, Dict

import pandas as pd


def score_macd_tsi_confluence(frame: Any, side: str) -> Dict[str, Any]:
    direction = str(side or "").strip().upper()
    result: Dict[str, Any] = {
        "score": 0.0, "max_score": 20.0, "state": "UNAVAILABLE",
        "reasons": [], "macd": "UNKNOWN", "tsi": "UNKNOWN",
        "fresh_cross": False, "expansion": False,
    }
    if direction not in {"BUY", "SELL"} or not isinstance(frame, pd.DataFrame) or "close" not in frame:
        return result
    close = pd.to_numeric(frame["close"], errors="coerce").dropna()
    if len(close) < 60 or (close <= 0).any():
        return result

    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    macd_signal = macd.ewm(span=9, adjust=False).mean()
    hist = macd - macd_signal
    delta = close.diff()
    smooth = delta.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    abs_smooth = delta.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100.0 * smooth / abs_smooth.replace(0.0, float("nan"))
    tsi_signal = tsi.ewm(span=13, adjust=False).mean()
    values = [macd.iloc[-1], macd_signal.iloc[-1], hist.iloc[-1], hist.iloc[-2],
              tsi.iloc[-1], tsi_signal.iloc[-1], tsi.iloc[-2]]
    if any(not math.isfinite(float(v)) for v in values):
        return result

    sign = 1.0 if direction == "BUY" else -1.0
    mgap = (macd - macd_signal) * sign
    tgap = (tsi - tsi_signal) * sign
    hdir = hist * sign
    macd_ok = float(mgap.iloc[-1]) > 0
    tsi_ok = float(tgap.iloc[-1]) > 0
    score = 0.0
    reasons = []
    if macd_ok and tsi_ok:
        score += 8.0
        reasons.append("macd_tsi_directional_alignment")
    elif macd_ok or tsi_ok:
        score += 4.0
        reasons.append("partial_macd_tsi_alignment")
    expanding = (float(mgap.iloc[-1]) > float(mgap.iloc[-2])
                 and float(tgap.iloc[-1]) > float(tgap.iloc[-2])
                 and float(hdir.iloc[-1]) > float(hdir.iloc[-2]))
    if expanding and macd_ok and tsi_ok:
        score += 6.0
        reasons.append("macd_tsi_lines_and_histogram_expanding")

    def fresh_cross(gap: pd.Series) -> bool:
        for age in (0, 1, 2):
            idx = len(gap) - 1 - age
            if idx > 0 and float(gap.iloc[idx - 1]) <= 0 < float(gap.iloc[idx]):
                return True
        return False

    mcross, tcross = fresh_cross(mgap), fresh_cross(tgap)
    fresh = mcross and tcross
    if fresh:
        score += 4.0
        reasons.append("fresh_macd_tsi_cross_within_3_closed_candles")
    elif macd_ok and tsi_ok:
        score += 2.0
        reasons.append("aligned_but_cross_not_fresh")

    # A clear opposing momentum state earns no positive points; it does not
    # override a structurally valid reversal/continuation decision by itself.
    opposed = (float(mgap.iloc[-1]) < 0 and float(tgap.iloc[-1]) < 0)
    result.update({
        "score": round(score, 2), "state": "ALIGNED" if macd_ok and tsi_ok else
        "PARTIAL" if macd_ok or tsi_ok else "OPPOSED" if opposed else "NEUTRAL",
        "reasons": reasons, "macd": "SUPPORTING" if macd_ok else "OPPOSING",
        "tsi": "SUPPORTING" if tsi_ok else "OPPOSING",
        "fresh_cross": fresh, "macd_fresh_cross": mcross, "tsi_fresh_cross": tcross,
        "expansion": expanding, "macd_gap": float(mgap.iloc[-1]),
        "tsi_gap": float(tgap.iloc[-1]), "histogram_directional": float(hdir.iloc[-1]),
    })
    return result
