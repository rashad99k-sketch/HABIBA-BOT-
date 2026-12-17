"""Central closed-candle MACD/TSI authorization for institutional entries.

This module is pure: it never submits orders or changes sizing/SL/TP. The caller
must pass the exact validated closed-candle frame captured for authorization.
"""
from __future__ import annotations

import math
from typing import Any, Dict

import pandas as pd

from ggp_momentum_management import macd_tsi_snapshot


TREND_SETUP_TOKENS = ("CONTINUATION", "TREND", "GOLDEN_CROSS")


def _adx_series(frame: pd.DataFrame, period: int = 14) -> pd.Series:
    high = pd.to_numeric(frame["high"], errors="coerce").astype(float)
    low = pd.to_numeric(frame["low"], errors="coerce").astype(float)
    close = pd.to_numeric(frame["close"], errors="coerce").astype(float)
    up = high.diff()
    down = -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    tr = pd.concat(
        [high - low, (high - close.shift(1)).abs(), (low - close.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    alpha = 1.0 / float(period)
    atr = tr.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    plus = plus_dm.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    minus = minus_dm.ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    plus_di = 100.0 * plus / atr.replace(0, float("nan"))
    minus_di = 100.0 * minus / atr.replace(0, float("nan"))
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, float("nan"))
    return dx.ewm(alpha=alpha, adjust=False, min_periods=period).mean()


def evaluate_institutional_momentum_gate(
    frame: Any,
    side: str,
    setup_type: str,
    *,
    adx_min: float = 18.0,
    tsi_signal_period: int = 7,
) -> Dict[str, Any]:
    """Require directional MACD+TSI and ADX; EMA50/100 is continuation-only.

    Reversal setups retain their own sweep/structure/zone proof and are not
    forced into a continuation EMA regime. Indicators use completed candles.
    """
    direction = str(side or "").strip().upper()
    setup = str(setup_type or "").strip().upper()
    out: Dict[str, Any] = {
        "valid": False, "allowed": False, "side": direction,
        "setup_type": setup, "reason": "invalid_or_insufficient_closed_candles",
        "closed_candle_only": True, "tsi_signal_period": int(tsi_signal_period),
    }
    if direction not in {"BUY", "SELL"} or not isinstance(frame, pd.DataFrame):
        out["reason"] = "invalid_side_or_frame"
        return out
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    if not required.issubset(frame.columns):
        out["reason"] = "missing_timestamp_or_ohlcv"
        return out
    if not math.isfinite(float(adx_min)) or float(adx_min) < 0 or int(tsi_signal_period) < 1:
        out["reason"] = "invalid_gate_configuration"
        return out

    data = frame.loc[:, ["timestamp", "open", "high", "low", "close", "volume"]].copy()
    for col in data.columns:
        data[col] = pd.to_numeric(data[col], errors="coerce")
    if data.isna().any().any() or len(data) < 60:
        return out
    data = data.sort_values("timestamp").reset_index(drop=True)
    if data["timestamp"].duplicated().any() or not data["timestamp"].is_monotonic_increasing:
        out["reason"] = "timestamps_not_unique_and_ordered"
        return out
    if not all(math.isfinite(float(v)) for v in data.iloc[-1].tolist()):
        out["reason"] = "non_finite_closed_candle"
        return out
    if (data["close"] <= 0).any() or (data["high"] < data["low"]).any():
        out["reason"] = "invalid_ohlcv_geometry"
        return out

    try:
        snapshot = macd_tsi_snapshot(
            data, direction, minimum_rows=60, tsi_signal_period=int(tsi_signal_period)
        )
        if not snapshot.get("valid"):
            out["reason"] = snapshot.get("reason", "momentum_snapshot_invalid")
            return out
        adx = _adx_series(data)
        adx_value = float(adx.iloc[-1])
        if not math.isfinite(adx_value):
            out["reason"] = "adx_unavailable"
            return out

        macd_ok = bool(snapshot.get("macd_supporting"))
        tsi_ok = bool(snapshot.get("tsi_supporting"))
        opposite_cross = bool(snapshot.get("macd_opposite_cross") or snapshot.get("tsi_opposite_cross"))
        adx_ok = adx_value >= float(adx_min)
        ema_required = any(token in setup for token in TREND_SETUP_TOKENS)
        ema_ok = True
        ema50_value = ema100_value = None
        if ema_required:
            if len(data) < 110:
                out["reason"] = "insufficient_history_for_continuation_ema_regime"
                return out
            close = data["close"].astype(float)
            ema50 = close.ewm(span=50, adjust=False).mean()
            ema100 = close.ewm(span=100, adjust=False).mean()
            if direction == "BUY":
                ema_ok = bool(ema50.iloc[-1] > ema100.iloc[-1] and ema50.iloc[-1] > ema50.iloc[-2])
            else:
                ema_ok = bool(ema50.iloc[-1] < ema100.iloc[-1] and ema50.iloc[-1] < ema50.iloc[-2])
            ema50_value, ema100_value = float(ema50.iloc[-1]), float(ema100.iloc[-1])

        failures = []
        if not macd_ok:
            failures.append("MACD_DIRECTION_NOT_CONFIRMED")
        if not tsi_ok:
            failures.append("TSI_DIRECTION_NOT_CONFIRMED")
        if opposite_cross:
            failures.append("OPPOSING_MACD_OR_TSI_CROSS")
        if not adx_ok:
            failures.append("ADX_BELOW_MINIMUM")
        if ema_required and not ema_ok:
            failures.append("CONTINUATION_EMA50_EMA100_MISALIGNED")
        allowed = macd_ok and tsi_ok and not opposite_cross and adx_ok and (ema_ok or not ema_required)
        out.update({
            "valid": True, "allowed": bool(allowed),
            "reason": "DIRECTIONAL_MOMENTUM_CONFIRMED" if allowed else "|".join(failures),
            "macd_aligned": macd_ok, "tsi_aligned": tsi_ok,
            "macd_opposite_cross": bool(snapshot.get("macd_opposite_cross")),
            "tsi_opposite_cross": bool(snapshot.get("tsi_opposite_cross")),
            "adx": adx_value, "adx_min": float(adx_min),
            "ema_required": ema_required, "ema_aligned": bool(ema_ok),
            "ema50": ema50_value, "ema100": ema100_value,
            "macd": snapshot.get("macd"), "macd_signal": snapshot.get("macd_signal"),
            "macd_hist": snapshot.get("macd_hist"),
            "tsi": snapshot.get("tsi"), "tsi_signal": snapshot.get("tsi_signal"),
            "closed_candle_ts": float(data["timestamp"].iloc[-1]),
            "failures": failures,
        })
        return out
    except Exception as exc:
        out["reason"] = "indicator_calculation_error"
        out["error_type"] = type(exc).__name__
        return out
