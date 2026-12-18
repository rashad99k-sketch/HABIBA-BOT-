"""Fail-closed M15 trend and momentum authorization for live entries.

This module is deliberately pure: it evaluates completed OHLCV supplied by the
caller and never fetches data or submits/manages orders.
"""
from __future__ import annotations

import math
from typing import Any, Dict

import pandas as pd


MIN_CLOSED_BARS = 110
EMA_FAST = 50
EMA_SLOW = 100
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
TSI_LONG = 25
TSI_SHORT = 13
TSI_SIGNAL = 7


def _result(status: str, reason: str, **fields: Any) -> Dict[str, Any]:
    return {"status": status, "reason": reason, **fields}


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _tsi(close: pd.Series) -> tuple[pd.Series, pd.Series]:
    momentum = close.diff()
    smooth_momentum = momentum.ewm(span=TSI_LONG, adjust=False).mean().ewm(
        span=TSI_SHORT, adjust=False
    ).mean()
    smooth_abs_momentum = momentum.abs().ewm(
        span=TSI_LONG, adjust=False
    ).mean().ewm(span=TSI_SHORT, adjust=False).mean()
    tsi = 100.0 * smooth_momentum / smooth_abs_momentum.replace(0.0, float("nan"))
    signal = tsi.ewm(span=TSI_SIGNAL, adjust=False).mean()
    return tsi, signal


def evaluate_trend_momentum_gate(frame: Any, side: str, setup_type: str = "") -> Dict[str, Any]:
    """Authorize only when M15 trend, MACD and TSI all support the requested side.

    The caller must pass the already validated, closed M15 frame. Ambiguous or
    incomplete data returns WAIT; a clearly opposing trend/momentum returns
    REJECT. A BUY/SELL reversal is not permitted until the M15 trend itself has
    transitioned, so lower-timeframe noise cannot overrule the primary regime.
    """
    direction = str(side or "").strip().upper()
    setup = str(setup_type or "").strip().upper()
    reversal_setup = setup in {
        "REVERSAL_ENGINE", "LIQUIDITY_SWEEP_REVERSAL",
        "FAILED_AUCTION_REVERSAL", "EXHAUSTION_REVERSAL",
    }
    # Reversals need MACD/TSI to confirm the new direction, but must not wait
    # for the lagging M15 EMA50/EMA100 regime to flip. Continuations still do.
    trend_required = not reversal_setup
    if direction not in {"BUY", "SELL"}:
        return _result("REJECT", "INVALID_ENTRY_SIDE")

    if not isinstance(frame, pd.DataFrame) or "close" not in frame.columns:
        return _result("WAIT", "M15_CLOSED_DATA_UNAVAILABLE")

    close = pd.to_numeric(frame["close"], errors="coerce").dropna()
    if len(close) < MIN_CLOSED_BARS or not close.map(_finite).all():
        return _result(
            "WAIT", "INSUFFICIENT_M15_CLOSED_HISTORY",
            bars=int(len(close)), required=MIN_CLOSED_BARS,
        )
    if (close <= 0).any():
        return _result("WAIT", "INVALID_M15_CLOSE_VALUES")

    ema_fast = close.ewm(span=EMA_FAST, adjust=False).mean()
    ema_slow = close.ewm(span=EMA_SLOW, adjust=False).mean()
    macd_line = close.ewm(span=MACD_FAST, adjust=False).mean() - close.ewm(
        span=MACD_SLOW, adjust=False
    ).mean()
    macd_signal = macd_line.ewm(span=MACD_SIGNAL, adjust=False).mean()
    histogram = macd_line - macd_signal
    tsi, tsi_signal = _tsi(close)

    values = [
        ema_fast.iloc[-1], ema_fast.iloc[-6], ema_slow.iloc[-1], close.iloc[-1],
        macd_line.iloc[-1], macd_signal.iloc[-1], histogram.iloc[-1],
        histogram.iloc[-2], tsi.iloc[-1], tsi_signal.iloc[-1], tsi.iloc[-2],
    ]
    if not all(_finite(value) for value in values):
        return _result("WAIT", "M15_INDICATOR_WARMUP_OR_INVALID")

    fast_now = float(ema_fast.iloc[-1])
    fast_5_bars_ago = float(ema_fast.iloc[-6])
    slow_now = float(ema_slow.iloc[-1])
    last_close = float(close.iloc[-1])

    if direction == "BUY":
        trend_aligned = fast_now > slow_now and fast_now > fast_5_bars_ago and last_close > fast_now
        trend_opposed = fast_now < slow_now and fast_now < fast_5_bars_ago and last_close < fast_now
        macd_support = (
            float(macd_line.iloc[-1]) > float(macd_signal.iloc[-1])
            and float(histogram.iloc[-1]) > 0
            and float(histogram.iloc[-1]) > float(histogram.iloc[-2])
        )
        macd_opposed = (
            float(macd_line.iloc[-1]) < float(macd_signal.iloc[-1])
            and float(histogram.iloc[-1]) < 0
        )
        tsi_support = (
            float(tsi.iloc[-1]) > float(tsi_signal.iloc[-1])
            and float(tsi.iloc[-1]) > 0
            and float(tsi.iloc[-1]) > float(tsi.iloc[-2])
        )
        tsi_opposed = (
            float(tsi.iloc[-1]) < float(tsi_signal.iloc[-1])
            and float(tsi.iloc[-1]) < 0
        )
    else:
        trend_aligned = fast_now < slow_now and fast_now < fast_5_bars_ago and last_close < fast_now
        trend_opposed = fast_now > slow_now and fast_now > fast_5_bars_ago and last_close > fast_now
        macd_support = (
            float(macd_line.iloc[-1]) < float(macd_signal.iloc[-1])
            and float(histogram.iloc[-1]) < 0
            and float(histogram.iloc[-1]) < float(histogram.iloc[-2])
        )
        macd_opposed = (
            float(macd_line.iloc[-1]) > float(macd_signal.iloc[-1])
            and float(histogram.iloc[-1]) > 0
        )
        tsi_support = (
            float(tsi.iloc[-1]) < float(tsi_signal.iloc[-1])
            and float(tsi.iloc[-1]) < 0
            and float(tsi.iloc[-1]) < float(tsi.iloc[-2])
        )
        tsi_opposed = (
            float(tsi.iloc[-1]) > float(tsi_signal.iloc[-1])
            and float(tsi.iloc[-1]) > 0
        )

    diagnostics = {
        "side": direction,
        "trend": "ALIGNED" if trend_aligned else "OPPOSED" if trend_opposed else "UNCONFIRMED",
        "trend_required": bool(trend_required),
        "setup_type": setup or "UNSPECIFIED",
        "macd_histogram_expanding": bool(
            float(histogram.iloc[-1]) > float(histogram.iloc[-2]) if direction == "BUY"
            else float(histogram.iloc[-1]) < float(histogram.iloc[-2])
        ),
        "ema50": round(fast_now, 10),
        "ema100": round(slow_now, 10),
        "macd": "SUPPORTING" if macd_support else "OPPOSING" if macd_opposed else "WAITING",
        "macd_histogram": round(float(histogram.iloc[-1]), 10),
        "tsi": "SUPPORTING" if tsi_support else "OPPOSING" if tsi_opposed else "WAITING",
        "tsi_value": round(float(tsi.iloc[-1]), 6),
        "bars": int(len(close)),
    }

    if trend_required and trend_opposed:
        return _result("REJECT", "M15_PRIMARY_TREND_OPPOSES_ENTRY", **diagnostics)
    if trend_required and not trend_aligned:
        return _result("WAIT", "M15_PRIMARY_TREND_NOT_CONFIRMED", **diagnostics)
    if macd_opposed or tsi_opposed:
        return _result("REJECT", "MACD_OR_TSI_OPPOSES_ENTRY", **diagnostics)
    if not macd_support or not tsi_support:
        return _result("WAIT", "MACD_AND_TSI_NOT_BOTH_SUPPORTING", **diagnostics)

    return _result(
        "ACCEPT",
        "M15_MACD_TSI_EXPANSION_ALIGNED" if trend_required else "REVERSAL_MACD_TSI_EXPANSION_ALIGNED",
        **diagnostics,
    )
