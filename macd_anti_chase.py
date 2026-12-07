"""Closed-candle MACD anti-chase guard.

This module is a veto/wait filter only. It never creates a trade direction,
never opens/closes positions, and does not alter sizing or SL/TP.
"""
from __future__ import annotations

from typing import Any, Dict
import math

import numpy as np
import pandas as pd


MACD_FAST = 9
MACD_SLOW = 26
MACD_SIGNAL = 12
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
        **fields,
    }


def evaluate_macd_anti_chase(
    frame: Any,
    side: str,
    execution_price: float | None = None,
    *,
    opposing_cross_only: bool = False,
    ignore_zero_line: bool = False,
) -> Dict[str, Any]:
    """Classify a candidate as PASS, WAIT, or BLOCK from validated closed candles.

    Hard BLOCK:
      Default mode: the existing mature-cycle opposing cross rule.
      opposing_cross_only=True: any recent opposing MACD/signal cross that
      remains active, independent of the zero line.

    Soft WAIT:
      MACD is historically extended, histogram contracts for three closed bars,
      and price is at the extreme of its recent range or stretched from EMA(9).

    Missing/insufficient indicator data returns WAIT, never a false PASS.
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
    fast = close.ewm(span=MACD_FAST, adjust=False, min_periods=MACD_FAST).mean()
    slow = close.ewm(span=MACD_SLOW, adjust=False, min_periods=MACD_SLOW).mean()
    macd = fast - slow
    signal = macd.ewm(span=MACD_SIGNAL, adjust=False, min_periods=MACD_SIGNAL).mean()
    hist = macd - signal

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

    if not all(np.isfinite(series.iloc[-1]) for series in (macd, signal, hist, atr)):
        return _result("WAIT", "MACD_WARMUP_OR_ATR_UNAVAILABLE")

    line_now = float(macd.iloc[-1])
    signal_now = float(signal.iloc[-1])
    hist_now = float(hist.iloc[-1])
    atr_now = float(atr.iloc[-1])
    if atr_now <= 0 or not all(math.isfinite(x) for x in (line_now, signal_now, hist_now, atr_now)):
        return _result("WAIT", "MACD_INVALID_NORMALIZATION")

    # Find the most recent directional crossover on closed candles only.
    last_cross = None
    scan_start = max(1, len(data) - OPPOSING_CROSS_MAX_AGE - 2)
    for index in range(scan_start, len(data)):
        prev_line = float(macd.iloc[index - 1] - signal.iloc[index - 1])
        curr_line = float(macd.iloc[index] - signal.iloc[index])
        if not (math.isfinite(prev_line) and math.isfinite(curr_line)):
            continue
        if prev_line >= 0.0 and curr_line < 0.0:
            last_cross = (index, "BEARISH", float(macd.iloc[index]))
        elif prev_line <= 0.0 and curr_line > 0.0:
            last_cross = (index, "BULLISH", float(macd.iloc[index]))

    cross_direction = last_cross[1] if last_cross else None
    cross_age = len(data) - 1 - last_cross[0] if last_cross else None
    cross_line = last_cross[2] if last_cross else None

    # Strategy-entry mode is stricter than the general anti-chase heuristic:
    # while MACD remains on the opposing side of its signal line, do not enter.
    # This also catches a valid opposing cross older than the short diagnostic
    # window, provided that the opposing state has not been reversed.
    if opposing_cross_only:
        active_opposing = (
            line_now < signal_now if direction == "BUY"
            else line_now > signal_now
        )
        if active_opposing:
            active_direction = "BEARISH" if direction == "BUY" else "BULLISH"
            return _result(
                "BLOCK", "MACD_OPPOSING_STATE_ACTIVE",
                side=direction, macd_line=line_now, signal_line=signal_now,
                histogram=hist_now, cross_direction=cross_direction or active_direction,
                cross_age_bars=cross_age, cross_line_at_event=cross_line,
                zero_line_location_at_cross=(
                    "ABOVE_ZERO" if cross_line is not None and cross_line > 0.0
                    else "BELOW_ZERO" if cross_line is not None and cross_line < 0.0
                    else None
                ),
            )
        return _result(
            "PASS", "NO_ACTIVE_OPPOSING_MACD_CROSS",
            side=direction, macd_line=line_now, signal_line=signal_now,
            histogram=hist_now, cross_direction=cross_direction,
            cross_age_bars=cross_age, cross_line_at_event=cross_line,
        )

    # An opposing cross on the mature side of zero is a hard end-of-cycle warning.
    if direction == "BUY":
        opposing = (
            cross_direction == "BEARISH"
            and cross_line is not None and (ignore_zero_line or cross_line > 0.0)
            and cross_age is not None and cross_age <= OPPOSING_CROSS_MAX_AGE
            and line_now < signal_now
        )
        cross_reason = "RECENT_OPPOSING_MACD_CROSS" if ignore_zero_line else "MATURE_BULL_CYCLE_BEARISH_CROSS"
    else:
        opposing = (
            cross_direction == "BULLISH"
            and cross_line is not None and (ignore_zero_line or cross_line < 0.0)
            and cross_age is not None and cross_age <= OPPOSING_CROSS_MAX_AGE
            and line_now > signal_now
        )
        cross_reason = "RECENT_OPPOSING_MACD_CROSS" if ignore_zero_line else "MATURE_BEAR_CYCLE_BULLISH_CROSS"

    if opposing:
        return _result(
            "BLOCK", cross_reason,
            side=direction, macd_line=line_now, signal_line=signal_now,
            histogram=hist_now, cross_direction=cross_direction,
            cross_age_bars=int(cross_age), cross_line_at_event=cross_line,
            zero_line_location_at_cross="ABOVE_ZERO" if cross_line > 0 else "BELOW_ZERO",
        )

    # Soft exhaustion detection: do not veto a healthy trend just because MACD is
    # positive/negative. Require extension + sustained histogram contraction +
    # price location/extension confluence.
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
            cross_direction=cross_direction, cross_age_bars=cross_age,
        )

    return _result(
        "PASS", "NO_CONFIRMED_MACD_CHASE_PATTERN",
        side=direction, macd_line=line_now, signal_line=signal_now,
        histogram=hist_now, normalized_macd=normalized_now,
        normalized_macd_percentile=round(percentile, 2) if percentile is not None else None,
        histogram_contracting=bool(contraction), range_position=round(range_position, 4),
        ema9_extension_atr=round(extension_atr, 4),
        cross_direction=cross_direction, cross_age_bars=cross_age,
        macd_values={"macd_line": line_now, "signal_line": signal_now, "histogram": hist_now},
    )
