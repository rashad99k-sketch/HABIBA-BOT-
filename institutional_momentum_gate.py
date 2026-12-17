"""Lightweight MACD expansion + TSI strength confirmation for institutional entries.

This is a momentum-quality gate only. Strategy-specific structure, zones, retests,
and reversal/continuation decisions remain owned by their existing strategy paths.
"""
from __future__ import annotations

import math
from typing import Any, Dict

import pandas as pd

from ggp_momentum_management import macd_tsi_snapshot


def evaluate_institutional_momentum_gate(
    frame: Any,
    side: str,
    setup_type: str,
    *,
    tsi_signal_period: int = 7,
) -> Dict[str, Any]:
    direction = str(side or "").strip().upper()
    setup = str(setup_type or "").strip().upper()
    out: Dict[str, Any] = {
        "valid": False, "allowed": False, "side": direction,
        "setup_type": setup, "reason": "invalid_market_frame",
        "closed_candle_only": True, "tsi_signal_period": int(tsi_signal_period),
    }
    if direction not in {"BUY", "SELL"} or not isinstance(frame, pd.DataFrame):
        out["reason"] = "invalid_side_or_frame"
        return out
    if not {"timestamp", "open", "high", "low", "close", "volume"}.issubset(frame.columns):
        out["reason"] = "missing_ohlcv"
        return out
    if int(tsi_signal_period) < 1:
        out["reason"] = "invalid_tsi_signal_period"
        return out

    try:
        snapshot = macd_tsi_snapshot(
            frame, direction, minimum_rows=60,
            tsi_signal_period=int(tsi_signal_period),
        )
        if not snapshot.get("valid"):
            out["reason"] = snapshot.get("reason", "momentum_data_unavailable")
            return out

        sign = 1.0 if direction == "BUY" else -1.0
        hist_now = sign * float(snapshot["macd_hist"])
        # Previous histogram is calculated from the same indicator series.
        data = frame.sort_values("timestamp").dropna(subset=["close"])
        close = pd.to_numeric(data["close"], errors="coerce").astype(float)
        macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
        signal = macd.ewm(span=9, adjust=False).mean()
        hist = (macd - signal) * sign
        hist_prev = float(hist.iloc[-2])
        hist_expanding = hist_now > hist_prev
        # The histogram must have reached the trade side of zero and be expanding.
        # This catches the first meaningful expansion after a fresh crossover,
        # without requiring MACD and TSI to cross on the same candle.
        macd_expansion = hist_now >= 0.0 and hist_expanding

        tsi_now = sign * float(snapshot["tsi"])
        tsi_prev = sign * float(snapshot["tsi_previous"])
        tsi_signal = sign * float(snapshot["tsi_signal"])
        tsi_rising = tsi_now > tsi_prev
        tsi_above_signal = tsi_now >= tsi_signal
        tsi_support = tsi_rising or tsi_above_signal
        tsi_opposing = tsi_now < tsi_prev and tsi_now < tsi_signal

        # A modest directional improvement in TSI is enough to confirm the
        # expanding MACD; it does not need a simultaneous TSI crossover.
        allowed = bool(macd_expansion and tsi_support and not tsi_opposing)
        if not macd_expansion:
            reason = "MACD_HISTOGRAM_NOT_EXPANDING_IN_TRADE_DIRECTION"
        elif not tsi_support or tsi_opposing:
            reason = "TSI_MOMENTUM_OPPOSING_OR_NOT_IMPROVING"
        else:
            reason = "MACD_EXPANSION_CONFIRMED_BY_TSI"

        out.update({
            "valid": True, "allowed": allowed, "reason": reason,
            "macd_expanding": bool(macd_expansion),
            "macd_histogram": hist_now, "macd_histogram_previous": hist_prev,
            "tsi_rising": bool(tsi_rising), "tsi_above_signal": bool(tsi_above_signal),
            "tsi_supporting": bool(tsi_support), "tsi_opposing": bool(tsi_opposing),
            "tsi": float(snapshot["tsi"]), "tsi_signal": float(snapshot["tsi_signal"]),
            "macd_hist": float(snapshot["macd_hist"]),
            "momentum_grade": "STRONG" if allowed and tsi_above_signal else ("EARLY" if allowed else "WAIT"),
            "ema_required": False,
        })
        return out
    except (TypeError, ValueError, KeyError, IndexError, OverflowError) as exc:
        out["reason"] = "momentum_calculation_error"
        out["error_type"] = type(exc).__name__
        return out
