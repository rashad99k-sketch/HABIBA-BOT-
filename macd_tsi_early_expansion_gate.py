"""Closed-candle MACD + TSI fresh-cross and no-chase entry timing gate.

This is a timing/extension guard only. Strategy-specific structure, zone,
retest, risk, sizing, execution and trade management remain authoritative
elsewhere. It never submits or manages orders.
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
ATR_PERIOD = 14
EMA_REFERENCE = 9
CROSS_WINDOW_BARS = 2
MAX_CROSS_AGE_SKEW_BARS = 1
MIN_CLOSED_BARS = 60
# Conservative initial engineering guardrails; validate with out-of-sample data.
MAX_MOVE_FROM_FIRST_CROSS_ATR = 0.80
MAX_EMA9_EXTENSION_ATR = 0.75


def _ema(values: pd.Series, span: int) -> pd.Series:
    return values.ewm(span=span, adjust=False).mean()


def _cross_age(main: pd.Series, signal: pd.Series, side: str) -> int | None:
    """Return bars since the latest directional signal-line cross."""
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


def _atr_series(frame: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    high = pd.to_numeric(frame["high"], errors="coerce")
    low = pd.to_numeric(frame["low"], errors="coerce")
    close = pd.to_numeric(frame["close"], errors="coerce")
    previous = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - previous).abs(), (low - previous).abs()], axis=1
    ).max(axis=1)
    return true_range.rolling(period, min_periods=period).mean()


def _price_extension_metrics(
    frame: pd.DataFrame, side: str, first_cross_age: int
) -> dict[str, float] | None:
    """Measure post-cross displacement and EMA9 extension in ATR units."""
    if not {"high", "low", "close"}.issubset(frame.columns):
        return None
    x = frame.reset_index(drop=True)
    atr = _atr_series(x)
    current_atr = float(atr.iloc[-1]) if len(atr) else float("nan")
    if not math.isfinite(current_atr) or current_atr <= 0:
        return None
    cross_idx = len(x) - 1 - int(first_cross_age)
    if cross_idx < 0:
        return None
    anchor_close = float(x["close"].iloc[cross_idx])
    current_close = float(x["close"].iloc[-1])
    ema9 = float(_ema(pd.to_numeric(x["close"], errors="coerce"), EMA_REFERENCE).iloc[-1])
    if not all(math.isfinite(v) and v > 0 for v in (anchor_close, current_close, ema9)):
        return None
    sign = 1.0 if side == "BUY" else -1.0
    move_atr = sign * (current_close - anchor_close) / current_atr
    ema9_extension_atr = sign * (current_close - ema9) / current_atr
    return {
        "atr": current_atr,
        "cross_anchor_close": anchor_close,
        "move_from_cross_atr": move_atr,
        "ema9": ema9,
        "ema9_extension_atr": ema9_extension_atr,
    }


def evaluate_early_expansion_gate(frame: Any, side: str) -> dict[str, Any]:
    """Accept only fresh synchronized crosses before price becomes extended.

    Input must already be the validated closed-candle frame. A stale cross,
    non-expanding momentum, incomplete data, or excessive extension returns WAIT.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return {"status": "REJECT", "reason": "INVALID_ENTRY_SIDE"}
    required = {"high", "low", "close"}
    if not isinstance(frame, pd.DataFrame) or not required.issubset(frame.columns):
        return {"status": "WAIT", "reason": "CLOSED_CANDLE_DATA_UNAVAILABLE"}
    x = frame.loc[:, ["high", "low", "close"]].copy().reset_index(drop=True)
    for column in required:
        x[column] = pd.to_numeric(x[column], errors="coerce")
    if len(x) < MIN_CLOSED_BARS or x.isna().any().any():
        return {"status": "WAIT", "reason": "INSUFFICIENT_VALID_CLOSED_HISTORY",
                "bars": int(len(x)), "required": MIN_CLOSED_BARS}
    if not all(math.isfinite(float(v)) for v in x.to_numpy().ravel()):
        return {"status": "WAIT", "reason": "INVALID_CLOSED_CANDLE_VALUES"}
    if (x[["high", "low", "close"]] <= 0).any().any() or (x.high < x.low).any():
        return {"status": "WAIT", "reason": "INVALID_CLOSED_CANDLE_GEOMETRY"}

    close = x.close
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
    if abs(macd_age - tsi_age) > MAX_CROSS_AGE_SKEW_BARS:
        return {"status": "WAIT", "reason": "MACD_TSI_CROSSES_NOT_SYNCHRONIZED",
                "macd_cross_age": macd_age, "tsi_cross_age": tsi_age}

    sign = 1.0 if direction == "BUY" else -1.0
    macd_gap = (macd_line - macd_signal) * sign
    tsi_gap = (tsi - tsi_signal) * sign
    directional_histogram = histogram * sign
    if not (macd_gap.iloc[-1] > 0 and tsi_gap.iloc[-1] > 0):
        return {"status": "WAIT", "reason": "CROSSES_NOT_CURRENTLY_DIRECTIONAL",
                "macd_cross_age": macd_age, "tsi_cross_age": tsi_age}
    expanding = (
        macd_gap.iloc[-1] > macd_gap.iloc[-2]
        and tsi_gap.iloc[-1] > tsi_gap.iloc[-2]
        and directional_histogram.iloc[-1] > directional_histogram.iloc[-2]
    )
    if not expanding:
        return {"status": "WAIT", "reason": "MOMENTUM_EXPANSION_NOT_CONFIRMED",
                "macd_cross_age": macd_age, "tsi_cross_age": tsi_age,
                "macd_gap": float(macd_gap.iloc[-1]), "tsi_gap": float(tsi_gap.iloc[-1])}

    extension = _price_extension_metrics(x, direction, max(macd_age, tsi_age))
    if extension is None:
        return {"status": "WAIT", "reason": "ATR_OR_EXTENSION_DATA_UNAVAILABLE"}
    diagnostics = {
        "side": direction,
        "macd_cross_age": macd_age,
        "tsi_cross_age": tsi_age,
        "macd_gap": float(macd_gap.iloc[-1]),
        "tsi_gap": float(tsi_gap.iloc[-1]),
        "histogram_directional": float(directional_histogram.iloc[-1]),
        **{key: round(value, 6) for key, value in extension.items()},
        "max_move_from_cross_atr": MAX_MOVE_FROM_FIRST_CROSS_ATR,
        "max_ema9_extension_atr": MAX_EMA9_EXTENSION_ATR,
    }
    if extension["move_from_cross_atr"] > MAX_MOVE_FROM_FIRST_CROSS_ATR:
        return {"status": "WAIT", "reason": "PRICE_ALREADY_EXTENDED_FROM_FRESH_CROSS_WAIT_RETEST",
                **diagnostics}
    if extension["ema9_extension_atr"] > MAX_EMA9_EXTENSION_ATR:
        return {"status": "WAIT", "reason": "PRICE_TOO_FAR_FROM_EMA9_WAIT_PULLBACK",
                **diagnostics}
    return {"status": "ACCEPT", "reason": "FRESH_SYNCHRONIZED_MACD_TSI_EARLY_EXPANSION",
            **diagnostics}
