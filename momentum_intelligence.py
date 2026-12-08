"""MACD + True Strength Index momentum intelligence.

This module is deliberately analytical and execution-free. It consumes validated
completed candles and returns explainable assessments for the existing entry and
trade-management authorities.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from enum import Enum
from typing import Any, Dict, Optional, Sequence
import math

import numpy as np
import pandas as pd


class MomentumAssessment(str, Enum):
    SUPPORTING = "SUPPORTING"
    NEUTRAL = "NEUTRAL"
    CAUTION = "CAUTION"
    EXHAUSTION_WARNING = "EXHAUSTION_WARNING"
    LATE_ENTRY_REJECT = "LATE_ENTRY_REJECT"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class IndicatorState:
    macd_line: float
    macd_signal: float
    macd_histogram: float
    macd_histogram_slope: float
    macd_distance: float
    macd_distance_change: float
    macd_momentum_slope: float
    macd_zero_position: str
    macd_direction: str
    tsi_line: float
    tsi_signal: float
    tsi_slope: float
    tsi_distance: float
    tsi_distance_change: float
    tsi_direction: str
    tsi_early_reversal: bool
    candle_timestamp: Optional[float]


@dataclass(frozen=True)
class MomentumResult:
    assessment: str
    exhaustion_score: float
    reason: str
    reasons: tuple
    indicator_state: Dict[str, Any]
    valid: bool = True
    stage: str = "UNKNOWN"
    price_extension_atr: Optional[float] = None
    direction_disagreement: bool = False
    macd_deterioration: bool = False
    tsi_deterioration: bool = False
    continuation_supported: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _finite(value: Any) -> Optional[float]:
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _closed_frame(frame: Any) -> Optional[pd.DataFrame]:
    if frame is None or not isinstance(frame, pd.DataFrame) or frame.empty:
        return None
    required = {"close"}
    if not required.issubset(frame.columns):
        return None
    data = frame.copy()
    for column in ("close", "open", "high", "low", "volume"):
        if column in data.columns:
            data[column] = pd.to_numeric(data[column], errors="coerce")
    data = data.dropna(subset=["close"])
    return data if not data.empty else None


def compute_macd_details(frame: Any, fast: int = 12, slow: int = 26, signal: int = 9) -> Dict[str, Any]:
    """Return MACD series and derived momentum observations from closed candles."""
    data = _closed_frame(frame)
    minimum = max(int(slow) + int(signal) + 5, 40)
    if data is None or len(data) < minimum:
        return {"valid": False, "reason": "insufficient_closed_candles"}
    close = data["close"].astype(float)
    line = close.ewm(span=fast, adjust=False, min_periods=1).mean() - close.ewm(span=slow, adjust=False, min_periods=1).mean()
    signal_line = line.ewm(span=signal, adjust=False, min_periods=1).mean()
    hist = line - signal_line
    distance = (line - signal_line).abs()
    return {
        "valid": True, "line": line, "signal": signal_line, "histogram": hist,
        "distance": distance, "data": data,
    }


def compute_tsi_details(frame: Any, first: int = 13, second: int = 13, signal: int = 25) -> Dict[str, Any]:
    """Compute the True Strength Index: double-smoothed momentum / abs momentum."""
    data = _closed_frame(frame)
    minimum = max(int(first) + int(second) + int(signal) + 5, 45)
    if data is None or len(data) < minimum:
        return {"valid": False, "reason": "insufficient_closed_candles"}
    close = data["close"].astype(float)
    momentum = close.diff()
    smooth_momentum = momentum.ewm(span=first, adjust=False, min_periods=1).mean().ewm(span=second, adjust=False, min_periods=1).mean()
    smooth_abs = momentum.abs().ewm(span=first, adjust=False, min_periods=1).mean().ewm(span=second, adjust=False, min_periods=1).mean()
    tsi = (100.0 * smooth_momentum / smooth_abs.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    signal_line = tsi.ewm(span=signal, adjust=False, min_periods=1).mean()
    return {"valid": True, "line": tsi, "signal": signal_line, "data": data}


def _timestamp(data: pd.DataFrame) -> Optional[float]:
    try:
        raw = data["timestamp"].iloc[-1] if "timestamp" in data.columns else data.index[-1]
        value = float(raw)
        return value / 1000.0 if value > 1e12 else value
    except Exception:
        return None


def indicator_state(frame: Any) -> Optional[IndicatorState]:
    macd = compute_macd_details(frame)
    tsi = compute_tsi_details(frame)
    if not macd.get("valid") or not tsi.get("valid"):
        return None
    line, sig, hist, dist = macd["line"], macd["signal"], macd["histogram"], macd["distance"]
    tline, tsig = tsi["line"], tsi["signal"]
    h_slope = float(hist.iloc[-1] - hist.iloc[-2])
    d_change = float(dist.iloc[-1] - dist.iloc[-2])
    m_slope = float(line.iloc[-1] - line.iloc[-3]) if len(line) >= 3 else h_slope
    tsi_slope = float(tline.iloc[-1] - tline.iloc[-2])
    tsi_dist = float(tline.iloc[-1] - tsig.iloc[-1])
    tsi_dist_change = float((tline.iloc[-1] - tsig.iloc[-1]) - (tline.iloc[-2] - tsig.iloc[-2]))
    macd_direction = "BULLISH" if line.iloc[-1] > sig.iloc[-1] else "BEARISH" if line.iloc[-1] < sig.iloc[-1] else "NEUTRAL"
    tsi_direction = "BULLISH" if tline.iloc[-1] > tsig.iloc[-1] else "BEARISH" if tline.iloc[-1] < tsig.iloc[-1] else "NEUTRAL"
    early = (tsi_dist > 0 and tsi_slope <= 0 and tsi_dist_change < 0) or (tsi_dist < 0 and tsi_slope >= 0 and tsi_dist_change > 0)
    return IndicatorState(
        macd_line=float(line.iloc[-1]), macd_signal=float(sig.iloc[-1]), macd_histogram=float(hist.iloc[-1]),
        macd_histogram_slope=h_slope, macd_distance=float(dist.iloc[-1]), macd_distance_change=d_change,
        macd_momentum_slope=m_slope, macd_zero_position="ABOVE" if line.iloc[-1] > 0 else "BELOW" if line.iloc[-1] < 0 else "AT_ZERO",
        macd_direction=macd_direction, tsi_line=float(tline.iloc[-1]), tsi_signal=float(tsig.iloc[-1]),
        tsi_slope=tsi_slope, tsi_distance=tsi_dist, tsi_distance_change=tsi_dist_change,
        tsi_direction=tsi_direction, tsi_early_reversal=bool(early), candle_timestamp=_timestamp(macd["data"]),
    )


def _consecutive_hist_shrink(hist: pd.Series, side: str) -> bool:
    if len(hist) < 3:
        return False
    values = [float(v) for v in hist.iloc[-3:]]
    if side == "BUY":
        # Before a bearish crossover, positive bars contract. After a confirmed
        # crossover, increasingly negative bars are also adverse deterioration.
        return ((values[-1] > 0 and values[-2] > 0 and values[-3] > 0 and values[-1] < values[-2] < values[-3])
                or (values[-1] < 0 and values[-2] < 0 and values[-3] < 0 and values[-1] < values[-2] < values[-3]))
    return ((values[-1] < 0 and values[-2] < 0 and values[-3] < 0 and values[-1] > values[-2] > values[-3])
            or (values[-1] > 0 and values[-2] > 0 and values[-3] > 0 and values[-1] > values[-2] > values[-3]))


def _extension(frame: pd.DataFrame, side: str, atr: float, context: Dict[str, Any]) -> Optional[float]:
    price = _finite(context.get("reference_price"))
    if price is None:
        price = _finite(frame["close"].iloc[-1])
    low = _finite(context.get("entry_zone_low"))
    high = _finite(context.get("entry_zone_high"))
    if price is None or atr <= 0 or low is None or high is None or high < low:
        return None
    distance = max(price - high, 0.0) if side == "BUY" else max(low - price, 0.0)
    return max(0.0, distance / atr)


class MomentumExhaustionEngine:
    """Explainable, state-free assessment engine; never places or closes orders."""
    def __init__(self, *, caution_score: float = 30.0, warning_score: float = 55.0,
                 reject_score: float = 75.0, extension_atr: float = 1.25):
        self.caution_score = caution_score
        self.warning_score = warning_score
        self.reject_score = reject_score
        self.extension_atr = extension_atr

    def assess(self, frame: Any, side: str, *, atr: float = 0.0, context: Optional[Dict[str, Any]] = None,
               purpose: str = "ENTRY", current_roe: float = 0.0, peak_roe: float = 0.0,
               peak_drawdown_roe: float = 0.0) -> MomentumResult:
        direction = str(side or "").upper()
        ctx = context if isinstance(context, dict) else {}
        state = indicator_state(frame)
        if direction not in {"BUY", "SELL"} or state is None:
            return MomentumResult(MomentumAssessment.UNKNOWN.value, 0.0, "indicator_data_unknown", ("indicator_data_unknown",), {}, False)
        data = _closed_frame(frame)
        macd = compute_macd_details(data)
        tsi = compute_tsi_details(data)
        hist_shrinking = _consecutive_hist_shrink(macd["histogram"], direction)
        macd_converging = state.macd_distance_change < 0 and ((state.macd_direction == direction_to_indicator(direction)))
        tsi_weakening = (state.tsi_slope <= 0 and direction == "BUY") or (state.tsi_slope >= 0 and direction == "SELL")
        tsi_approaching = (state.tsi_distance > 0 and direction == "BUY" and state.tsi_distance_change < 0) or (state.tsi_distance < 0 and direction == "SELL" and state.tsi_distance_change > 0)
        macd_deterioration = bool(hist_shrinking or (macd_converging and state.macd_momentum_slope * (1 if direction == "BUY" else -1) < 0))
        tsi_deterioration = bool(tsi_weakening and tsi_approaching)
        disagreement = (state.macd_direction != direction_to_indicator(direction) and state.macd_direction != "NEUTRAL") or (state.tsi_direction != direction_to_indicator(direction) and state.tsi_direction != "NEUTRAL")
        extension = _extension(data, direction, _finite(atr) or 0.0, {**ctx, "reference_price": ctx.get("reference_price", data["close"].iloc[-1])})
        extended = extension is not None and extension >= self.extension_atr
        continuation = bool(ctx.get("continuation_supported", False))
        no_chase = bool(ctx.get("no_chase", False))
        score = 0.0
        reasons = []
        if hist_shrinking:
            score += 25; reasons.append("macd_histogram_contracting")
        if macd_converging:
            score += 15; reasons.append("macd_signal_convergence")
        if tsi_weakening:
            score += 15; reasons.append("tsi_slope_weakening")
        if tsi_approaching:
            score += 15; reasons.append("tsi_approaching_adverse_crossover")
        if disagreement:
            score += 15; reasons.append("directional_disagreement")
        if extended:
            score += 15; reasons.append(f"price_extended_{extension:.2f}atr")
        if no_chase:
            score += 10; reasons.append("existing_no_chase_evidence")
        if continuation:
            score = max(0.0, score - 15.0); reasons.append("structure_continuation_support")
        if continuation and not macd_deterioration and not tsi_deterioration:
            # A strong continuation setup must not be downgraded by an isolated
            # weak slope or by the absolute size/zero-line position of an indicator.
            score = min(score, self.caution_score - 1.0)
        score = min(100.0, score)
        if score >= self.reject_score and (macd_deterioration and tsi_deterioration) and not continuation:
            assessment = MomentumAssessment.LATE_ENTRY_REJECT if purpose == "ENTRY" else MomentumAssessment.EXHAUSTION_WARNING
        elif score >= self.warning_score and (macd_deterioration or tsi_deterioration):
            assessment = MomentumAssessment.EXHAUSTION_WARNING
        elif score >= self.caution_score:
            assessment = MomentumAssessment.CAUTION
        elif (state.macd_direction == direction_to_indicator(direction) and state.tsi_direction == direction_to_indicator(direction)):
            assessment = MomentumAssessment.SUPPORTING
            reasons.append("macd_tsi_directionally_aligned")
        else:
            assessment = MomentumAssessment.NEUTRAL
        stage = "PROFIT_PROTECTION" if purpose == "MANAGEMENT" and assessment == MomentumAssessment.EXHAUSTION_WARNING and current_roe > 0 and peak_roe >= current_roe and peak_drawdown_roe >= 0 else "EARLY_WARNING" if assessment in {MomentumAssessment.CAUTION, MomentumAssessment.EXHAUSTION_WARNING} else "HOLD"
        return MomentumResult(assessment.value, round(score, 2), ";".join(reasons) or "no_momentum_deterioration", tuple(reasons), asdict(state), True, stage, extension, disagreement, macd_deterioration, tsi_deterioration, continuation)


def direction_to_indicator(side: str) -> str:
    return "BULLISH" if str(side).upper() == "BUY" else "BEARISH"


__all__ = ["MomentumAssessment", "MomentumExhaustionEngine", "compute_macd_details", "compute_tsi_details", "indicator_state"]
