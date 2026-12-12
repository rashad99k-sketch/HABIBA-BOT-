"""Fail-closed M15 entry authorization; never manages orders or open positions."""
from __future__ import annotations

import math
from typing import Any, Dict

import pandas as pd

MIN_CLOSED_BARS = 110
EMA_FAST, EMA_SLOW = 50, 100
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
TSI_LONG, TSI_SHORT, TSI_SIGNAL = 25, 13, 7
# Entry at the onset of a paired momentum turn, not after a mature trend.
MAX_CROSS_AGE = 1
MAX_CROSS_AGE_GAP = 1
EXPANSION_LOOKBACK = 2


def _result(status: str, reason: str, **fields: Any) -> Dict[str, Any]:
    return {"status": status, "reason": reason, **fields}


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _tsi(close: pd.Series) -> tuple[pd.Series, pd.Series]:
    momentum = close.diff()
    smooth = momentum.ewm(span=TSI_LONG, adjust=False).mean().ewm(
        span=TSI_SHORT, adjust=False
    ).mean()
    smooth_abs = momentum.abs().ewm(span=TSI_LONG, adjust=False).mean().ewm(
        span=TSI_SHORT, adjust=False
    ).mean()
    tsi = 100.0 * smooth / smooth_abs.replace(0.0, float("nan"))
    return tsi, tsi.ewm(span=TSI_SIGNAL, adjust=False).mean()


def _cross_age(spread: pd.Series, sign: int) -> int | None:
    signed = pd.to_numeric(spread, errors="coerce").dropna() * sign
    crossed = (signed.shift(1) <= 0) & (signed > 0)
    hits = [i for i, hit in enumerate(crossed.tolist()) if hit]
    return len(signed) - 1 - hits[-1] if hits else None


def _expanding(series: pd.Series, sign: int) -> bool:
    recent = (pd.to_numeric(series, errors="coerce").dropna() * sign).tail(
        EXPANSION_LOOKBACK
    )
    return bool(
        len(recent) == EXPANSION_LOOKBACK
        and recent.map(_finite).all()
        and (recent > 0).all()
        and (recent.diff().dropna() > 0).all()
    )


def _expanding_now(series: pd.Series, sign: int) -> bool:
    """One closed-bar confirmation of expansion immediately after the cross."""
    recent = (pd.to_numeric(series, errors="coerce").dropna() * sign).tail(2)
    return bool(len(recent) == 2 and recent.map(_finite).all()
                and recent.iloc[-1] > 0 and recent.iloc[-1] > recent.iloc[-2])


def evaluate_trend_momentum_gate(frame: Any, side: str) -> Dict[str, Any]:
    """Require aligned M15 regime plus fresh, expanding MACD and TSI crosses.

    Only the supplied closed candles are evaluated. This is an entry gate only.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return _result("REJECT", "INVALID_ENTRY_SIDE")
    if not isinstance(frame, pd.DataFrame) or "close" not in frame.columns:
        return _result("WAIT", "M15_CLOSED_DATA_UNAVAILABLE")

    close = pd.to_numeric(frame["close"], errors="coerce").dropna()
    if len(close) < MIN_CLOSED_BARS or not close.map(_finite).all():
        return _result("WAIT", "INSUFFICIENT_M15_CLOSED_HISTORY",
                       bars=int(len(close)), required=MIN_CLOSED_BARS)
    if (close <= 0).any():
        return _result("WAIT", "INVALID_M15_CLOSE_VALUES")

    ema50 = close.ewm(span=EMA_FAST, adjust=False).mean()
    ema100 = close.ewm(span=EMA_SLOW, adjust=False).mean()
    macd = close.ewm(span=MACD_FAST, adjust=False).mean() - close.ewm(
        span=MACD_SLOW, adjust=False
    ).mean()
    macd_signal = macd.ewm(span=MACD_SIGNAL, adjust=False).mean()
    histogram = macd - macd_signal
    tsi, tsi_signal = _tsi(close)
    macd_spread, tsi_spread = macd - macd_signal, tsi - tsi_signal

    required = [ema50.iloc[-1], ema50.iloc[-6], ema100.iloc[-1], close.iloc[-1],
                macd_spread.iloc[-1], histogram.iloc[-1], tsi.iloc[-1],
                tsi_spread.iloc[-1], tsi.diff().iloc[-1]]
    if not all(_finite(v) for v in required):
        return _result("WAIT", "M15_INDICATOR_WARMUP_OR_INVALID")

    sign = 1 if direction == "BUY" else -1
    f_now, f_old, s_now, price = map(float, (
        ema50.iloc[-1], ema50.iloc[-6], ema100.iloc[-1], close.iloc[-1]
    ))
    if direction == "BUY":
        trend_ok = f_now > s_now and f_now > f_old and price > f_now
        trend_bad = f_now < s_now and f_now < f_old and price < f_now
    else:
        trend_ok = f_now < s_now and f_now < f_old and price < f_now
        trend_bad = f_now > s_now and f_now > f_old and price > f_now

    macd_age = _cross_age(macd_spread, sign)
    tsi_age = _cross_age(tsi_spread, sign)
    macd_ok = sign * float(macd_spread.iloc[-1]) > 0 and sign * float(histogram.iloc[-1]) > 0
    # TSI can remain below zero during a valid early reversal.
    tsi_ok = (sign * float(tsi_spread.iloc[-1]) > 0
              and sign * float(tsi.diff().iloc[-1]) > 0)
    macd_opposed = sign * float(macd_spread.iloc[-1]) < 0 and sign * float(histogram.iloc[-1]) < 0
    tsi_opposed = sign * float(tsi_spread.iloc[-1]) < 0 and sign * float(tsi.iloc[-1]) < 0
    hist_expanding = _expanding_now(histogram, sign)
    tsi_expanding = _expanding_now(tsi_spread, sign)
    fresh_cross_pair = (
        macd_age is not None and tsi_age is not None
        and macd_age <= MAX_CROSS_AGE and tsi_age <= MAX_CROSS_AGE
        and abs(macd_age - tsi_age) <= MAX_CROSS_AGE_GAP
    )
    momentum_onset = fresh_cross_pair and macd_ok and tsi_ok and hist_expanding and tsi_expanding

    diagnostics = {
        "side": direction,
        "trend": "ALIGNED" if trend_ok else "OPPOSED" if trend_bad else "UNCONFIRMED",
        "ema50": round(f_now, 10), "ema100": round(s_now, 10),
        "macd": "SUPPORTING" if macd_ok else "OPPOSING" if macd_opposed else "WAITING",
        "macd_histogram": round(float(histogram.iloc[-1]), 10),
        "macd_cross_age": macd_age, "macd_expanding": hist_expanding,
        "tsi": "SUPPORTING" if tsi_ok else "OPPOSING" if tsi_opposed else "WAITING",
        "tsi_value": round(float(tsi.iloc[-1]), 6),
        "tsi_cross_age": tsi_age, "tsi_expanding": tsi_expanding,
        "fresh_cross_pair": fresh_cross_pair, "momentum_onset": momentum_onset,
        "bars": int(len(close)),
    }

    # A fresh paired cross is the entry trigger and may precede lagging EMA regime alignment.
    # Structural/location, ADX, liquidity, risk and execution gates remain upstream.
    if momentum_onset:
        return _result("ACCEPT", "M15_FRESH_MACD_TSI_CROSS_ONSET", **diagnostics)
    if macd_opposed or tsi_opposed:
        return _result("REJECT", "MACD_OR_TSI_OPPOSES_ENTRY", **diagnostics)
    if trend_bad:
        return _result("REJECT", "M15_PRIMARY_TREND_OPPOSES_ENTRY", **diagnostics)
    if not trend_ok:
        return _result("WAIT", "M15_PRIMARY_TREND_NOT_CONFIRMED", **diagnostics)
    if not macd_ok or not tsi_ok:
        return _result("WAIT", "MACD_AND_TSI_NOT_BOTH_SUPPORTING", **diagnostics)
    if not fresh_cross_pair:
        return _result("WAIT", "MOMENTUM_CROSS_NOT_AT_ONSET", **diagnostics)
    if not hist_expanding or not tsi_expanding:
        return _result("WAIT", "MOMENTUM_ONSET_NOT_CONFIRMED", **diagnostics)
    return _result("ACCEPT", "M15_FRESH_MACD_TSI_CROSS_ONSET", **diagnostics)
