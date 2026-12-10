"""MACD/TSI late-entry protection for already-open trades.

Indicator values are calculated from completed candles only. This module is
observational and returns a compact decision snapshot; it never sends orders.
"""
from __future__ import annotations

import math
import pandas as pd


def _finite(value, default=0.0):
    try:
        value = float(value)
        return value if math.isfinite(value) else default
    except (TypeError, ValueError):
        return default


def _ema(series, length):
    return series.ewm(span=int(length), adjust=False, min_periods=int(length)).mean()


def indicator_snapshot(frame, side):
    """Return TradingView-matched MACD(12,26,9) and TSI(25,13,13) state."""
    empty = {
        "valid": False, "late_entry": False, "macd_touch": False,
        "tsi_touch": False, "macd_hist": 0.0, "macd_prev_hist": 0.0,
        "tsi": 0.0, "tsi_signal": 0.0, "tsi_prev_gap": 0.0,
        "tsi_gap": 0.0, "evidence": [], "reason": "insufficient_data",
    }
    if frame is None or len(frame) < 60 or "close" not in frame:
        return empty.copy()
    close = pd.to_numeric(frame["close"], errors="coerce").dropna()
    if len(close) < 60:
        return empty.copy()
    direction = str(side or "").upper()
    if direction not in {"BUY", "SELL"}:
        return empty.copy()

    macd_line = _ema(close, 12) - _ema(close, 26)
    macd_signal = _ema(macd_line, 9)
    hist = (macd_line - macd_signal).dropna()
    momentum = close.diff()
    smooth_mom = _ema(_ema(momentum, 25), 13)
    smooth_abs = _ema(_ema(momentum.abs(), 25), 13)
    tsi_series = (100.0 * smooth_mom / smooth_abs.replace(0, float("nan"))).dropna()
    tsi_signal_series = _ema(tsi_series, 13).dropna()
    common = min(len(hist), len(tsi_series), len(tsi_signal_series))
    if common < 3:
        return empty.copy()
    hist = hist.iloc[-3:]
    tsi_series = tsi_series.iloc[-3:]
    tsi_signal_series = tsi_signal_series.iloc[-3:]
    mh, mph = _finite(hist.iloc[-1]), _finite(hist.iloc[-2])
    t, tp = _finite(tsi_series.iloc[-1]), _finite(tsi_series.iloc[-2])
    sg, sp = _finite(tsi_signal_series.iloc[-1]), _finite(tsi_signal_series.iloc[-2])
    gap, prev_gap = t - sg, tp - sp
    price = max(abs(_finite(close.iloc[-1])), 1e-12)
    adverse_sign = -1.0 if direction == "BUY" else 1.0

    macd_adverse = mh * adverse_sign > 0
    tsi_adverse = gap * adverse_sign > 0
    macd_slope_adverse = (mh - mph) * adverse_sign > 0
    tsi_slope_adverse = (gap - prev_gap) * adverse_sign > 0
    macd_near = abs(mh) / price <= 0.00008
    tsi_near = abs(gap) <= 1.0
    macd_converging = abs(mh) < abs(mph)
    tsi_converging = abs(gap) < abs(prev_gap)
    evidence = []
    for ok, label in (
        (macd_adverse, "macd_opposes_trade"),
        (tsi_adverse, "tsi_opposes_trade"),
        (macd_slope_adverse, "macd_slope_adverse"),
        (tsi_slope_adverse, "tsi_slope_adverse"),
        (macd_near or tsi_near, "near_opposing_touch"),
        (macd_converging or tsi_converging, "lines_converging"),
    ):
        if ok:
            evidence.append(label)
    # Require independent momentum opposition plus at least two corroborating
    # conditions. Proximity alone can never classify a healthy trade as late.
    opposing_count = int(macd_adverse) + int(tsi_adverse)
    corroboration = sum((macd_slope_adverse, tsi_slope_adverse,
                         macd_near or tsi_near,
                         macd_converging or tsi_converging))
    # Either both independent oscillators oppose the position plus one
    # corroborating deterioration clue, or one opposes plus two clues.
    late = bool((opposing_count == 2 and corroboration >= 1) or
                (opposing_count == 1 and corroboration >= 2))

    def touched(current_gap, previous_gap, threshold):
        # BUY protection triggers only on/through the bearish side; SELL only
        # on/through the bullish side. A harmless same-side touch is ignored.
        if direction == "BUY":
            return current_gap <= 0 and (previous_gap > 0 or abs(current_gap) <= threshold)
        return current_gap >= 0 and (previous_gap < 0 or abs(current_gap) <= threshold)

    return {
        "valid": True,
        "late_entry": late,
        "macd_touch": touched(mh, mph, price * 0.00008),
        "tsi_touch": touched(gap, prev_gap, 1.0),
        "macd_hist": mh,
        "macd_prev_hist": mph,
        "tsi": t,
        "tsi_signal": sg,
        "tsi_gap": gap,
        "tsi_prev_gap": prev_gap,
        "evidence": evidence,
        "reason": "multi_factor_opposition" if late else "momentum_supportive_or_unclear",
    }



def entry_risk_decision(frame, side):
    """Fail closed on unavailable momentum data; block entries with multi-factor
    MACD/TSI opposition already present at the final authorization candle.
    This is an entry veto only; it never submits or closes orders.
    """
    snapshot = indicator_snapshot(frame, side)
    if not snapshot.get("valid"):
        return {
            "blocked": True,
            "reason": "entry_momentum_data_unavailable",
            "snapshot": snapshot,
        }
    if snapshot.get("late_entry"):
        return {
            "blocked": True,
            "reason": "late_entry_opposing_momentum_at_authorization",
            "snapshot": snapshot,
        }
    return {"blocked": False, "reason": "momentum_not_classified_as_late_entry",
            "snapshot": snapshot}
