"""Closed-candle MACD/TSI early-alignment authority shared by entry and management.

The institutional engines remain responsible for their own structural setup
(reversal, continuation, liquidity/zone/retest). This module grades the timing of
momentum alignment and confirms meaningful loss-of-thesis reversals; it never
submits orders or mutates a position.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable

import pandas as pd

# TSI (25, 13, 13) and MACD (12, 26, 9), matching the intended chart setup.
MIN_CLOSED_BARS = 80
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
TSI_LONG, TSI_SHORT, TSI_SIGNAL = 25, 13, 13
EMA_ENTRY = 9
ATR_PERIOD = 14

# Timing guardrails are normalized so they work across different symbols/prices.
MACD_EARLY_GAP_ATR_MAX = 0.20
TSI_EARLY_SIGNAL_GAP_MAX = 12.0
TSI_OPPOSING_SIGNAL_GAP = 10.0
MAX_ENTRY_EXTENSION_ATR = 0.85
MAX_RETEST_ENTRY_EXTENSION_ATR = 1.10
MAX_MOMENTUM_ALIGNMENT_AGE_BARS = 5
# EMA9 thresholds classify price context only; none are entry vetoes.
EMA9_NEAR_ATR = 0.20
EMA9_PULLBACK_TOUCH_ATR = 0.15
EMA9_SLOPE_FLAT_ATR = 0.02


def _result(status: str, reason: str, **fields: Any) -> Dict[str, Any]:
    return {"status": status, "reason": reason, **fields}


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _tsi(close: pd.Series):
    momentum = close.diff()
    smoothed_momentum = (
        momentum.ewm(span=TSI_LONG, adjust=False).mean()
        .ewm(span=TSI_SHORT, adjust=False).mean()
    )
    smoothed_abs = (
        momentum.abs().ewm(span=TSI_LONG, adjust=False).mean()
        .ewm(span=TSI_SHORT, adjust=False).mean()
    )
    tsi = 100.0 * smoothed_momentum / smoothed_abs.replace(0.0, float("nan"))
    signal = tsi.ewm(span=TSI_SIGNAL, adjust=False).mean()
    return tsi, signal


def _prepare_closed_frame(frame: Any) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame) or "close" not in frame.columns:
        return pd.DataFrame()
    required = [c for c in ("open", "high", "low", "close", "timestamp") if c in frame.columns]
    x = frame.loc[:, required].copy()
    for col in required:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    x = x.dropna(subset=["close"])
    if {"high", "low"}.issubset(x.columns):
        x = x.dropna(subset=["high", "low"])
    if "open" not in x.columns:
        x["open"] = x["close"].shift(1).fillna(x["close"])
    if "high" not in x.columns:
        x["high"] = x[["open", "close"]].max(axis=1)
    if "low" not in x.columns:
        x["low"] = x[["open", "close"]].min(axis=1)
    return x.reset_index(drop=True)


def calculate_authority_indicators(frame: Any) -> Dict[str, Any]:
    """Calculate indicators from a frame already filtered to completed candles."""
    x = _prepare_closed_frame(frame)
    if x.empty:
        return {"status": "WAIT", "reason": "CLOSED_CANDLE_DATA_UNAVAILABLE"}
    close = pd.to_numeric(x["close"], errors="coerce")
    if len(close) < MIN_CLOSED_BARS:
        return {
            "status": "WAIT", "reason": "INSUFFICIENT_CLOSED_HISTORY",
            "bars": int(len(close)), "required": MIN_CLOSED_BARS,
        }
    if not close.map(_finite).all() or (close <= 0).any():
        return {"status": "WAIT", "reason": "INVALID_CLOSED_CLOSE_VALUES", "bars": int(len(close))}

    ema9 = close.ewm(span=EMA_ENTRY, adjust=False).mean()
    macd = close.ewm(span=MACD_FAST, adjust=False).mean() - close.ewm(span=MACD_SLOW, adjust=False).mean()
    macd_signal = macd.ewm(span=MACD_SIGNAL, adjust=False).mean()
    histogram = macd - macd_signal
    tsi, tsi_signal = _tsi(close)

    previous_close = close.shift(1)
    true_range = pd.concat(
        [x["high"] - x["low"], (x["high"] - previous_close).abs(), (x["low"] - previous_close).abs()],
        axis=1,
    ).max(axis=1)
    atr = true_range.rolling(ATR_PERIOD, min_periods=ATR_PERIOD).mean()

    required_values = [
        ema9.iloc[-1], ema9.iloc[-2], close.iloc[-1], close.iloc[-2],
        macd.iloc[-1], macd.iloc[-2], macd_signal.iloc[-1], macd_signal.iloc[-2],
        histogram.iloc[-1], histogram.iloc[-2], histogram.iloc[-3],
        tsi.iloc[-1], tsi.iloc[-2], tsi.iloc[-3],
        tsi_signal.iloc[-1], tsi_signal.iloc[-2], atr.iloc[-1],
        x["open"].iloc[-1],
    ]
    if not all(_finite(value) for value in required_values) or float(atr.iloc[-1]) <= 0:
        return {"status": "WAIT", "reason": "INDICATOR_WARMUP_OR_INVALID", "bars": int(len(close))}

    if "timestamp" in x.columns:
        timestamp = int(x["timestamp"].iloc[-1]) if _finite(x["timestamp"].iloc[-1]) else None
    else:
        timestamp = None

    tsi_gap = tsi - tsi_signal
    return {
        "status": "OK", "reason": "INDICATORS_VALID", "bars": int(len(close)),
        "timestamp": timestamp,
        "close": float(close.iloc[-1]), "previous_close": float(close.iloc[-2]),
        "open": float(x["open"].iloc[-1]),
        "high": float(x["high"].iloc[-1]), "low": float(x["low"].iloc[-1]),
        "ema9": float(ema9.iloc[-1]), "ema9_prev": float(ema9.iloc[-2]),
        "ema9_previous_close": float(ema9.iloc[-2]),
        "atr": float(atr.iloc[-1]),
        "ema9_distance_atr": float((close.iloc[-1] - ema9.iloc[-1]) / atr.iloc[-1]),
        "macd": float(macd.iloc[-1]), "macd_prev": float(macd.iloc[-2]),
        "macd_signal": float(macd_signal.iloc[-1]), "macd_signal_prev": float(macd_signal.iloc[-2]),
        "histogram": float(histogram.iloc[-1]), "histogram_prev": float(histogram.iloc[-2]),
        "histogram_prev2": float(histogram.iloc[-3]),
        "tsi": float(tsi.iloc[-1]), "tsi_prev": float(tsi.iloc[-2]), "tsi_prev2": float(tsi.iloc[-3]),
        "tsi_signal": float(tsi_signal.iloc[-1]), "tsi_signal_prev": float(tsi_signal.iloc[-2]),
        "tsi_gap": float(tsi_gap.iloc[-1]), "tsi_gap_prev": float(tsi_gap.iloc[-2]),
        # Short tails support deterministic closed-candle confirmation without
        # exposing a large pandas object to the execution layer.
        "histogram_tail": [float(v) for v in histogram.iloc[-8:].tolist()],
        "tsi_gap_tail": [float(v) for v in tsi_gap.iloc[-8:].tolist()],
        "ema9_tail": [float(v) for v in ema9.iloc[-3:].tolist()],
        "close_tail": [float(v) for v in close.iloc[-3:].tolist()],
    }


def _alignment_age(histogram_tail: Iterable[float], tsi_gap_tail: Iterable[float], direction: int) -> int:
    hist = list(histogram_tail)
    tsi_gap = list(tsi_gap_tail)
    if len(hist) != len(tsi_gap) or not hist:
        return 0
    age = 0
    for h, t in zip(reversed(hist), reversed(tsi_gap)):
        if direction * h > 0 and direction * t > 0:
            age += 1
        else:
            break
    return age



def classify_ema9_context(
    side: str,
    *,
    close: float,
    previous_close: float,
    open_price: float,
    high: float,
    low: float,
    ema9: float,
    previous_ema9: float,
    atr: float,
    extension_limit_atr: float,
) -> Dict[str, Any]:
    """Describe EMA9 price behaviour for context only; never authorize/reject an entry."""
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"} or not _finite(atr) or float(atr) <= 0:
        return {
            "ema9_role": "ADVISORY_ONLY",
            "ema9_behavior": "UNAVAILABLE",
            "ema9_price_side": "UNKNOWN",
            "ema9_slope_state": "UNKNOWN",
            "ema9_extension_state": "UNKNOWN",
            "ema9_pullback_state": "UNKNOWN",
            "ema9_advisory": "EMA9_CONTEXT_UNAVAILABLE",
        }

    sign = 1.0 if direction == "BUY" else -1.0
    atr_value = float(atr)
    distance = sign * (float(close) - float(ema9)) / atr_value
    slope = sign * (float(ema9) - float(previous_ema9)) / atr_value
    previous_distance = sign * (float(previous_close) - float(previous_ema9)) / atr_value
    directional_body = sign * (float(close) - float(open_price))
    near_atr = EMA9_NEAR_ATR
    touch_atr = EMA9_PULLBACK_TOUCH_ATR

    if distance > near_atr:
        price_side = "FAVORABLE_SIDE"
    elif distance < -near_atr:
        price_side = "COUNTER_SIDE"
    else:
        price_side = "AT_EMA9"

    if slope > EMA9_SLOPE_FLAT_ATR:
        slope_state = "RISING_WITH_TRADE"
    elif slope < -EMA9_SLOPE_FLAT_ATR:
        slope_state = "FALLING_AGAINST_TRADE"
    else:
        slope_state = "FLAT"

    if price_side == "FAVORABLE_SIDE" and slope_state == "RISING_WITH_TRADE":
        behavior = "SUPPORTIVE"
    elif price_side == "COUNTER_SIDE" and slope_state == "FALLING_AGAINST_TRADE":
        behavior = "COUNTER_TREND"
    else:
        behavior = "MIXED"

    if distance < -near_atr:
        extension_state = "COUNTER_SIDE"
    elif distance > float(extension_limit_atr):
        extension_state = "EXTENDED"
    elif abs(distance) <= near_atr:
        extension_state = "NEAR_EMA9"
    else:
        extension_state = "NORMAL_DISTANCE"

    touched = (
        float(low) <= float(ema9) + touch_atr * atr_value
        if direction == "BUY"
        else float(high) >= float(ema9) - touch_atr * atr_value
    )
    recovered_to_favourable_side = distance > near_atr and directional_body > 0
    was_in_prior_direction = previous_distance > near_atr

    if was_in_prior_direction and touched and recovered_to_favourable_side:
        pullback_state = "RECLAIMED"
    elif was_in_prior_direction and distance < -near_atr:
        pullback_state = "LOST"
    elif touched and abs(distance) <= 2.0 * near_atr:
        pullback_state = "TESTING"
    else:
        pullback_state = "NOT_PRESENT"

    if pullback_state == "RECLAIMED":
        advisory = "PULLBACK_RECLAIM_CONFIRMED"
    elif pullback_state == "TESTING":
        advisory = "PULLBACK_TEST_IN_PROGRESS"
    elif pullback_state == "LOST":
        advisory = "PULLBACK_SUPPORT_LOST"
    elif extension_state == "EXTENDED":
        advisory = "EXTENDED_MONITOR_FOR_PULLBACK"
    elif behavior == "SUPPORTIVE":
        advisory = "EMA9_PRICE_BEHAVIOUR_SUPPORTIVE"
    elif behavior == "COUNTER_TREND":
        advisory = "EMA9_PRICE_BEHAVIOUR_COUNTER_TREND"
    else:
        advisory = "EMA9_PRICE_BEHAVIOUR_MIXED"

    return {
        "ema9_role": "ADVISORY_ONLY",
        "ema9_behavior": behavior,
        "ema9_price_side": price_side,
        "ema9_slope_state": slope_state,
        "ema9_slope_atr": round(slope, 4),
        "ema9_absolute_distance_atr": round(abs(distance), 4),
        "ema9_extension_state": extension_state,
        "ema9_pullback_state": pullback_state,
        "ema9_advisory": advisory,
    }

def evaluate_early_momentum_gate(
    frame: Any,
    side: str,
    setup_type: str = "",
    evidence: Any = None,
) -> Dict[str, Any]:
    """Grade the beginning of MACD+TSI alignment, not an already mature move.

    Structural authorization remains with the selected RORO setup. This gate
    checks only closed-candle MACD/TSI alignment and its freshness. EMA9 values
    remain available as diagnostics and for post-entry reversal management, but
    EMA9 confirmation or distance must never veto an otherwise valid entry.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return _result("REJECT", "INVALID_ENTRY_SIDE")
    ind = calculate_authority_indicators(frame)
    if ind.get("status") != "OK":
        return _result(ind.get("status", "WAIT"), ind.get("reason", "INDICATOR_DATA_UNAVAILABLE"),
                       **{k: v for k, v in ind.items() if k not in {"status", "reason"}})

    sign = 1 if direction == "BUY" else -1
    hist, hist_prev, hist_prev2 = (ind[k] for k in ("histogram", "histogram_prev", "histogram_prev2"))
    macd_gap = sign * hist
    macd_delta = sign * (hist - hist_prev)
    macd_delta_prev = sign * (hist_prev - hist_prev2)
    macd_line_delta = sign * (ind["macd"] - ind["macd_prev"])
    atr = ind["atr"]

    if macd_gap > 0 and macd_delta > 0 and macd_line_delta > 0:
        macd_state = "SUPPORTING"
    elif (macd_delta > 0 and macd_delta_prev > 0 and macd_line_delta > 0
          and abs(macd_gap) / atr <= MACD_EARLY_GAP_ATR_MAX):
        macd_state = "EARLY"
    elif macd_gap < -MACD_EARLY_GAP_ATR_MAX * atr and macd_delta < 0 and macd_delta_prev <= 0:
        macd_state = "OPPOSING"
    else:
        macd_state = "WAITING"

    tsi_gap = sign * ind["tsi_gap"]
    tsi_gap_delta = sign * (ind["tsi_gap"] - ind["tsi_gap_prev"])
    tsi_slope = sign * (ind["tsi"] - ind["tsi_prev"])
    if tsi_gap > 0 and tsi_slope > 0:
        tsi_state = "SUPPORTING"
    elif (tsi_slope > 0 and tsi_gap_delta > 0
          and abs(tsi_gap) <= TSI_EARLY_SIGNAL_GAP_MAX):
        tsi_state = "EARLY"
    elif tsi_gap < -TSI_OPPOSING_SIGNAL_GAP and tsi_slope < 0 and tsi_gap_delta < 0:
        tsi_state = "OPPOSING"
    else:
        tsi_state = "WAITING"

    close = ind["close"]
    ema9 = ind["ema9"]
    previous_close = ind["previous_close"]
    previous_ema9 = ind["ema9_prev"]
    ema_distance = sign * (close - ema9) / atr
    ema_slope = sign * (ema9 - previous_ema9)
    ema_reclaim = sign * (previous_close - previous_ema9) <= 0 and ema_distance >= 0
    candle_body = sign * (close - ind["open"])
    ema9_confirmed = ema_distance >= 0 and (ema_slope > 0 or ema_reclaim or candle_body > 0)

    evidence_items = evidence if isinstance(evidence, (list, tuple, set)) else []
    evidence_text = " ".join(str(v).lower() for v in evidence_items)
    setup = str(setup_type or "").upper()
    fresh_retest = any(token in evidence_text for token in ("retest", "pullback", "micro_pullback"))
    if not evidence_text:
        fresh_retest = setup in {"TREND_CONTINUATION_RETEST", "LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL"}

    extension_limit = MAX_RETEST_ENTRY_EXTENSION_ATR if fresh_retest else MAX_ENTRY_EXTENSION_ATR
    alignment_age = _alignment_age(ind["histogram_tail"], ind["tsi_gap_tail"], sign)
    ema9_context = classify_ema9_context(
        direction,
        close=close,
        previous_close=previous_close,
        open_price=ind["open"],
        high=ind["high"],
        low=ind["low"],
        ema9=ema9,
        previous_ema9=previous_ema9,
        atr=atr,
        extension_limit_atr=extension_limit,
    )
    diag = {
        **ema9_context,
        "side": direction, "setup_type": setup or "UNCLASSIFIED",
        "macd": macd_state, "macd_histogram": round(hist, 12),
        "macd_histogram_delta": round(hist - hist_prev, 12),
        "tsi": tsi_state, "tsi_value": round(ind["tsi"], 6),
        "tsi_signal_gap": round(ind["tsi_gap"], 6),
        "ema9": "CONFIRMED" if ema9_confirmed else "WAITING",
        "ema9_distance_atr": round(ema_distance, 4),
        "entry_extension_limit_atr": extension_limit,
        "momentum_alignment_age_bars": alignment_age,
        "fresh_retest_evidence": bool(fresh_retest),
        "bars": ind["bars"], "closed_candle_timestamp": ind.get("timestamp"),
        "tsi_parameters": "25,13,13", "macd_parameters": "12,26,9",
    }

    if macd_state == "OPPOSING" or tsi_state == "OPPOSING":
        return _result("REJECT", "MACD_OR_TSI_CLEARLY_OPPOSES_ENTRY", **diag)
    if macd_state not in {"EARLY", "SUPPORTING"} or tsi_state not in {"EARLY", "SUPPORTING"}:
        return _result("WAIT", "WAITING_FOR_EARLY_MACD_TSI_ALIGNMENT", **diag)
    # EMA9 is intentionally diagnostic-only for entry timing. Do not reject
    # a structurally authorized setup because price is extended from EMA9.
    if alignment_age > MAX_MOMENTUM_ALIGNMENT_AGE_BARS and not fresh_retest:
        return _result("WAIT", "MACD_TSI_ALIGNMENT_ALREADY_MATURE", **diag)

    # A fresh structural retest may legitimately restart an established trend.
    # Without a fresh retest, the common gate accepts only a young alignment.
    return _result("ACCEPT", "EARLY_MACD_TSI_ALIGNMENT", **diag)


def evaluate_trend_momentum_gate(frame: Any, side: str) -> Dict[str, Any]:
    """Backward-compatible alias; callers should supply the setup-aware API."""
    return evaluate_early_momentum_gate(frame, side)


def evaluate_loss_reversal(frame: Any, side: str) -> Dict[str, Any]:
    """Confirm a meaningful reversal against an open position on two closed bars.

    Both MACD and TSI must remain on the opposing side of their signal lines for
    two adjacent completed candles, and price must remain beyond EMA9 in the
    reversal direction. A single crossover or an EMA9 touch is not enough.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return _result("REJECT", "INVALID_POSITION_SIDE")
    ind = calculate_authority_indicators(frame)
    if ind.get("status") != "OK":
        return _result(ind.get("status", "WAIT"), ind.get("reason", "INDICATOR_DATA_UNAVAILABLE"),
                       **{k: v for k, v in ind.items() if k not in {"status", "reason"}})

    sign = 1 if direction == "BUY" else -1
    hist_tail = ind["histogram_tail"]
    tsi_tail = ind["tsi_gap_tail"]
    close_tail = ind["close_tail"]
    ema_tail = ind["ema9_tail"]
    if len(hist_tail) < 2 or len(tsi_tail) < 2 or len(close_tail) < 2 or len(ema_tail) < 2:
        return _result("WAIT", "INSUFFICIENT_REVERSAL_CONFIRMATION_BARS", side=direction)

    # Negative directional gap means both indicators oppose the held position.
    macd_ok = all(sign * value < 0 for value in hist_tail[-2:])
    tsi_ok = all(sign * value < 0 for value in tsi_tail[-2:])
    ema9_ok = all(sign * (price - average) < 0 for price, average in zip(close_tail[-2:], ema_tail[-2:]))
    ema9_slope_ok = sign * (ema_tail[-1] - ema_tail[-2]) < 0
    accepted = macd_ok and tsi_ok and ema9_ok and ema9_slope_ok
    return _result(
        "ACCEPT" if accepted else "WAIT",
        "MACD_TSI_EMA9_CONFIRMED_LOSS_REVERSAL" if accepted else "MACD_TSI_EMA9_REVERSAL_NOT_CONFIRMED",
        side=direction,
        macd="REVERSING" if macd_ok else "NOT_CONFIRMED",
        tsi="REVERSING" if tsi_ok else "NOT_CONFIRMED",
        ema9="REVERSING" if ema9_ok and ema9_slope_ok else "NOT_CONFIRMED",
        confirmation_bars=2,
        bars=ind["bars"], histogram=ind["histogram"], tsi_value=ind["tsi"],
        closed_candle_timestamp=ind.get("timestamp"),
    )
