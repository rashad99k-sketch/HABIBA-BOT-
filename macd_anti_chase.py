"""Closed-candle MACD opposing-cross veto and anti-chase filter.

Both chart configurations observed in the user's TradingView screenshots are
checked. This module is veto-only: it never creates direction or manages trades.
"""
from __future__ import annotations

from typing import Any, Dict
import math

import numpy as np
import pandas as pd


# TradingView standard MACD plus the custom profile visible on the AAVE chart.
MACD_PROFILES = (
    {"name": "TV_STANDARD", "fast": 12, "slow": 26, "signal": 9},
    {"name": "CUSTOM_9_26_12", "fast": 9, "slow": 26, "signal": 12},
)
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
ATR_PERIOD = 14
MIN_CLOSED_BARS = 60
OPPOSING_CROSS_MAX_AGE = 2
EXTREME_LOOKBACK = 120
PRICE_LOCATION_LOOKBACK = 50
EXTREME_PERCENTILE = 85.0
BUY_RANGE_EXTREME = 0.82
SELL_RANGE_EXTREME = 0.18
EMA_EXTENSION_ATR = 0.80


def _result(decision: str, reason: str, **fields: Any) -> Dict[str, Any]:
    return {
        "decision": decision,
        "reason": reason,
        "role": "ANTI_CHASE_ONLY_NOT_ENTRY_SIGNAL",
        "macd_settings": {"fast": MACD_FAST, "slow": MACD_SLOW, "signal": MACD_SIGNAL},
        "macd_profiles": [dict(profile) for profile in MACD_PROFILES],
        **fields,
    }


def _macd_series(close: pd.Series, profile: Dict[str, Any]):
    fast = close.ewm(span=profile["fast"], adjust=False, min_periods=profile["fast"]).mean()
    slow = close.ewm(span=profile["slow"], adjust=False, min_periods=profile["slow"]).mean()
    line = fast - slow
    signal = line.ewm(span=profile["signal"], adjust=False, min_periods=profile["signal"]).mean()
    return line, signal, line - signal


def _find_recent_opposing_cross(line, signal, histogram, side: str, profile_name: str):
    """Return a confirmed opposing signal-line cross on the last two closed bars."""
    start = max(1, len(line) - OPPOSING_CROSS_MAX_AGE - 1)
    latest = None
    for index in range(start, len(line)):
        previous = float(line.iloc[index - 1] - signal.iloc[index - 1])
        current = float(line.iloc[index] - signal.iloc[index])
        if not (math.isfinite(previous) and math.isfinite(current)):
            continue
        if side == "BUY":
            crossed = previous >= 0.0 and current < 0.0
            direction = "BEARISH"
        else:
            crossed = previous <= 0.0 and current > 0.0
            direction = "BULLISH"
        if crossed:
            latest = {
                "profile": profile_name,
                "cross_direction": direction,
                "cross_age_bars": int(len(line) - 1 - index),
                "cross_line_at_event": float(line.iloc[index]),
                "cross_signal_at_event": float(signal.iloc[index]),
                "macd_line": float(line.iloc[-1]),
                "signal_line": float(signal.iloc[-1]),
                "histogram": float(histogram.iloc[-1]),
            }
    if latest is None:
        return None

    # A cross must still be active on the latest closed candle; a recross cancels it.
    if side == "BUY":
        remains_opposed = latest["macd_line"] < latest["signal_line"] and latest["histogram"] < 0.0
    else:
        remains_opposed = latest["macd_line"] > latest["signal_line"] and latest["histogram"] > 0.0
    return latest if remains_opposed else None


def evaluate_macd_anti_chase(
    frame: Any,
    side: str,
    execution_price: float | None = None,
) -> Dict[str, Any]:
    """PASS, WAIT, or BLOCK from validated closed candles.

    BLOCK: either configured MACD has a fresh opposing crossover (last 2 closed
    candles) and remains on the opposing side of its signal line. The zero-line
    location does not exempt an opposing crossover.
    WAIT: mature directional momentum is extended, contracting, and at a price
    extreme. No in-progress candle is used.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return _result("WAIT", "INVALID_SIDE")

    required = {"open", "high", "low", "close"}
    if not isinstance(frame, pd.DataFrame) or not required.issubset(frame.columns):
        return _result("WAIT", "MACD_FRAME_UNAVAILABLE")
    if len(frame) < MIN_CLOSED_BARS:
        return _result("WAIT", "MACD_INSUFFICIENT_CLOSED_CANDLES",
                       closed_bars=int(len(frame)), required_bars=MIN_CLOSED_BARS)

    data = frame.copy()
    for column in ("open", "high", "low", "close"):
        data[column] = pd.to_numeric(data[column], errors="coerce")
    values = data[["open", "high", "low", "close"]].to_numpy(dtype=float)
    if not np.isfinite(values).all():
        return _result("WAIT", "MACD_NONFINITE_CANDLE_DATA")
    if np.any(data["high"].to_numpy() < data["low"].to_numpy()):
        return _result("WAIT", "MACD_INVALID_CANDLE_RANGE")

    close = data["close"]
    profiles = {}
    opposing_crosses = []
    for profile in MACD_PROFILES:
        line, signal, histogram = _macd_series(close, profile)
        if not all(np.isfinite(series.iloc[-1]) for series in (line, signal, histogram)):
            return _result("WAIT", "MACD_WARMUP_OR_INDICATOR_UNAVAILABLE",
                           profile=profile["name"])
        profiles[profile["name"]] = (line, signal, histogram)
        cross = _find_recent_opposing_cross(line, signal, histogram, direction, profile["name"])
        if cross is not None:
            opposing_crosses.append(cross)

    if opposing_crosses:
        # Either observed chart configuration is sufficient to veto this entry.
        cross = min(opposing_crosses, key=lambda item: item["cross_age_bars"])
        return _result(
            "BLOCK", "OPPOSING_MACD_CROSS_CONFIRMED",
            side=direction,
            opposing_crosses=opposing_crosses,
            triggered_profile=cross["profile"],
            cross_direction=cross["cross_direction"],
            cross_age_bars=cross["cross_age_bars"],
            cross_line_at_event=cross["cross_line_at_event"],
            cross_signal_at_event=cross["cross_signal_at_event"],
            macd_line=cross["macd_line"],
            signal_line=cross["signal_line"],
            histogram=cross["histogram"],
            zero_line_location_at_cross=(
                "ABOVE_ZERO" if cross["cross_line_at_event"] > 0.0
                else "BELOW_ZERO" if cross["cross_line_at_event"] < 0.0
                else "AT_ZERO"
            ),
        )

    # Keep the existing anti-chase WAIT behavior, using TradingView standard 12/26/9.
    macd, signal, hist = profiles["TV_STANDARD"]
    previous_close = close.shift(1)
    true_range = pd.concat(
        [
            data["high"] - data["low"],
            (data["high"] - previous_close).abs(),
            (data["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = true_range.rolling(ATR_PERIOD, min_periods=ATR_PERIOD).mean()
    if not np.isfinite(atr.iloc[-1]):
        return _result("WAIT", "MACD_ATR_UNAVAILABLE")

    line_now = float(macd.iloc[-1])
    signal_now = float(signal.iloc[-1])
    hist_now = float(hist.iloc[-1])
    atr_now = float(atr.iloc[-1])
    if atr_now <= 0 or not all(math.isfinite(x) for x in (line_now, signal_now, hist_now, atr_now)):
        return _result("WAIT", "MACD_INVALID_NORMALIZATION")

    normalized = (macd / atr.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
    history = normalized.iloc[-EXTREME_LOOKBACK:].dropna()
    normalized_now = float(normalized.iloc[-1]) if pd.notna(normalized.iloc[-1]) else float("nan")
    if direction == "BUY":
        same_side = history[history > 0.0]
        contraction = bool(hist.iloc[-4] > hist.iloc[-3] > hist.iloc[-2] > hist.iloc[-1] > 0.0)
    else:
        same_side = -history[history < 0.0]
        contraction = bool(hist.iloc[-4] < hist.iloc[-3] < hist.iloc[-2] < hist.iloc[-1] < 0.0)

    percentile = None
    if len(same_side) >= 30 and math.isfinite(normalized_now):
        magnitude = normalized_now if direction == "BUY" else -normalized_now
        percentile = float((same_side <= magnitude).mean() * 100.0)

    lookback = data.iloc[-PRICE_LOCATION_LOOKBACK:]
    range_high = float(lookback["high"].max())
    range_low = float(lookback["low"].min())
    price = float(execution_price) if execution_price is not None else float(close.iloc[-1])
    if not math.isfinite(price) or price <= 0 or range_high <= range_low:
        return _result("WAIT", "MACD_PRICE_CONTEXT_UNAVAILABLE", side=direction)

    range_position = (price - range_low) / (range_high - range_low)
    ema9 = float(close.ewm(span=9, adjust=False, min_periods=9).mean().iloc[-1])
    extension_atr = ((price - ema9) / atr_now) if direction == "BUY" else ((ema9 - price) / atr_now)
    price_at_extreme = range_position >= BUY_RANGE_EXTREME if direction == "BUY" else range_position <= SELL_RANGE_EXTREME
    price_stretched = extension_atr >= EMA_EXTENSION_ATR
    extreme_momentum = percentile is not None and percentile >= EXTREME_PERCENTILE

    if extreme_momentum and contraction and (price_at_extreme or price_stretched):
        return _result(
            "WAIT", "EXTENDED_MOMENTUM_CONTRACTING_AT_PRICE_EXTREME",
            side=direction, macd_line=line_now, signal_line=signal_now,
            histogram=hist_now, normalized_macd=normalized_now,
            normalized_macd_percentile=round(percentile, 2),
            histogram_contracting=True, range_position=round(range_position, 4),
            ema9_extension_atr=round(extension_atr, 4),
            price_at_extreme=bool(price_at_extreme), price_stretched=bool(price_stretched),
        )

    return _result(
        "PASS", "NO_CONFIRMED_MACD_OPPOSING_CROSS",
        side=direction, macd_line=line_now, signal_line=signal_now,
        histogram=hist_now, normalized_macd=normalized_now,
        normalized_macd_percentile=round(percentile, 2) if percentile is not None else None,
        histogram_contracting=bool(contraction), range_position=round(range_position, 4),
        ema9_extension_atr=round(extension_atr, 4),
        macd_values={"macd_line": line_now, "signal_line": signal_now, "histogram": hist_now},
    )
