"""Closed-candle MACD + TSI early-expansion timing gate.

This is a shared entry-timing check. Strategy-specific setup/location authorization
remains owned by the caller; this module does not size, manage, or execute trades.
"""
from __future__ import annotations

import math
from typing import Any

import pandas as pd


MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
TSI_LONG = 25
TSI_SHORT = 13
TSI_SIGNAL = 13
CROSS_WINDOW_BARS = 2
MIN_CLOSED_BARS = 60


def _ema(values: pd.Series, span: int) -> pd.Series:
    return values.ewm(span=span, adjust=False).mean()


def _cross_age(main: pd.Series, signal: pd.Series, side: str) -> int | None:
    """Return bars since the latest directional cross, limited to recent history."""
    gap = main - signal
    for age in range(CROSS_WINDOW_BARS):
        idx = len(gap) - 1 - age
        if idx <= 0:
            continue
        before, after = float(gap.iloc[idx - 1]), float(gap.iloc[idx])
        crossed = before <= 0 < after if side == "BUY" else before >= 0 > after
        if crossed:
            return age
    return None


def evaluate_early_expansion_gate(frame: Any, side: str) -> dict[str, Any]:
    """Accept only a fresh, synchronized MACD/TSI cross with expanding momentum.

    The caller must pass completed candles only. Missing/invalid evidence fails
    closed as WAIT. A mature move without a recent cross is classified as late.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return {"status": "REJECT", "reason": "INVALID_ENTRY_SIDE"}
    if not isinstance(frame, pd.DataFrame) or "close" not in frame.columns:
        return {"status": "WAIT", "reason": "CLOSED_CANDLE_DATA_UNAVAILABLE"}
    close = pd.to_numeric(frame["close"], errors="coerce")
    if len(close) < MIN_CLOSED_BARS or close.isna().any() or not all(math.isfinite(float(x)) for x in close):
        return {"status": "WAIT", "reason": "INSUFFICIENT_VALID_CLOSED_HISTORY",
                "bars": int(len(close)), "required": MIN_CLOSED_BARS}
    if (close <= 0).any():
        return {"status": "WAIT", "reason": "INVALID_CLOSE_VALUES"}

    macd_line = _ema(close, MACD_FAST) - _ema(close, MACD_SLOW)
    macd_signal = _ema(macd_line, MACD_SIGNAL)
    histogram = macd_line - macd_signal

    delta = close.diff()
    smooth = _ema(_ema(delta, TSI_LONG), TSI_SHORT)
    smooth_abs = _ema(_ema(delta.abs(), TSI_LONG), TSI_SHORT)
    tsi = 100.0 * smooth / smooth_abs.replace(0.0, float("nan"))
    tsi_signal = _ema(tsi, TSI_SIGNAL)

    series = (macd_line, macd_signal, histogram, tsi, tsi_signal)
    if any(len(s.dropna()) < 4 or not math.isfinite(float(s.iloc[-1])) for s in series):
        return {"status": "WAIT", "reason": "INDICATOR_WARMUP_OR_INVALID"}

    macd_age = _cross_age(macd_line, macd_signal, direction)
    tsi_age = _cross_age(tsi, tsi_signal, direction)
    if macd_age is None or tsi_age is None:
        return {"status": "WAIT", "reason": "FRESH_MACD_AND_TSI_CROSSES_REQUIRED",
                "macd_cross_age": macd_age, "tsi_cross_age": tsi_age}
    if abs(macd_age - tsi_age) > 1:
        return {"status": "WAIT", "reason": "MACD_TSI_CROSSES_NOT_SYNCHRONIZED",
                "macd_cross_age": macd_age, "tsi_cross_age": tsi_age}

    macd_gap = (macd_line - macd_signal) * (1 if direction == "BUY" else -1)
    tsi_gap = (tsi - tsi_signal) * (1 if direction == "BUY" else -1)
    hist_directional = histogram * (1 if direction == "BUY" else -1)
    gaps_positive = macd_gap.iloc[-1] > 0 and tsi_gap.iloc[-1] > 0
    expanding = (macd_gap.iloc[-1] > macd_gap.iloc[-2]
                 and tsi_gap.iloc[-1] > tsi_gap.iloc[-2]
                 and hist_directional.iloc[-1] > hist_directional.iloc[-2])
    if not gaps_positive:
        return {"status": "WAIT", "reason": "CROSSES_NOT_CURRENTLY_DIRECTIONAL",
                "macd_cross_age": macd_age, "tsi_cross_age": tsi_age}
    if not expanding:
        return {"status": "WAIT", "reason": "MOMENTUM_EXPANSION_NOT_CONFIRMED",
                "macd_cross_age": macd_age, "tsi_cross_age": tsi_age,
                "macd_gap": float(macd_gap.iloc[-1]), "tsi_gap": float(tsi_gap.iloc[-1])}

    return {
        "status": "ACCEPT",
        "reason": "FRESH_SYNCHRONIZED_MACD_TSI_EARLY_EXPANSION",
        "side": direction,
        "macd_cross_age": macd_age,
        "tsi_cross_age": tsi_age,
        "macd_gap": float(macd_gap.iloc[-1]),
        "tsi_gap": float(tsi_gap.iloc[-1]),
        "histogram_directional": float(hist_directional.iloc[-1]),
    }
