"""M15 closed-candle momentum-onset authorization for new entries only.

The gate adapts momentum confirmation to the validated structural setup:
reversals and legacy entries need a fresh turn, while confirmed continuation
retests may use persistent directional support without a synchronized cross.
It never fetches market data, submits orders, or manages open positions.
"""
from __future__ import annotations

import math
from typing import Any, Dict

import pandas as pd

MIN_CLOSED_BARS = 110
EMA_FAST, EMA_SLOW = 50, 100
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
TSI_LONG, TSI_SHORT, TSI_SIGNAL = 25, 13, 13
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
    """Age in closed bars of the most recent crossover in the requested direction."""
    signed = pd.to_numeric(spread, errors="coerce")
    valid = signed.notna()
    signed = signed[valid] * sign
    crossed = (signed.shift(1) <= 0) & (signed > 0)
    hits = [i for i, hit in enumerate(crossed.tolist()) if hit]
    return len(signed) - 1 - hits[-1] if hits else None


def _expanding_now(series: pd.Series, sign: int) -> bool:
    """Require the latest closed bar to extend directional momentum."""
    recent = (pd.to_numeric(series, errors="coerce").dropna() * sign).tail(2)
    return bool(
        len(recent) == 2
        and recent.map(_finite).all()
        and recent.iloc[-1] > 0
        and recent.iloc[-1] > recent.iloc[-2]
    )


def evaluate_trend_momentum_gate(
    frame: Any, side: str, setup_type: str | None = None, evidence: Any = None,
    cross_timestamp: int | None = None,
) -> Dict[str, Any]:
    """Evaluate closed-M15 momentum using the requirements of the confirmed setup.

    Reversals can turn before lagging EMA alignment only after sweep/failed-auction,
    reclaim, MSS, retest and trigger evidence. Continuations need persistent
    directional MACD+TSI support, not perfectly synchronized signal-line crosses.
    Unknown/legacy callers retain the strict paired-onset policy.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return _result("REJECT", "INVALID_ENTRY_SIDE")
    if not isinstance(frame, pd.DataFrame) or "close" not in frame.columns:
        return _result("WAIT", "M15_CLOSED_DATA_UNAVAILABLE")
    close = pd.to_numeric(frame["close"], errors="coerce").dropna()
    if len(close) < MIN_CLOSED_BARS:
        return _result("WAIT", "INSUFFICIENT_M15_CLOSED_HISTORY",
                       bars=int(len(close)), required=MIN_CLOSED_BARS)
    if not close.map(_finite).all() or (close <= 0).any():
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

    required = [
        ema50.iloc[-1], ema50.iloc[-6], ema100.iloc[-1], close.iloc[-1],
        histogram.iloc[-1], histogram.iloc[-2], tsi.iloc[-1],
        tsi_spread.iloc[-1], tsi_spread.iloc[-2], tsi.diff().iloc[-1],
    ]
    if not all(_finite(value) for value in required):
        return _result("WAIT", "M15_INDICATOR_WARMUP_OR_INVALID")

    sign = 1 if direction == "BUY" else -1
    fast_now, fast_old, slow_now, price = map(float, (
        ema50.iloc[-1], ema50.iloc[-6], ema100.iloc[-1], close.iloc[-1]
    ))
    if direction == "BUY":
        trend_ok = fast_now > slow_now and fast_now > fast_old and price > fast_now
        trend_bad = fast_now < slow_now and fast_now < fast_old and price < fast_now
    else:
        trend_ok = fast_now < slow_now and fast_now < fast_old and price < fast_now
        trend_bad = fast_now > slow_now and fast_now > fast_old and price > fast_now

    macd_age, tsi_age = _cross_age(macd_spread, sign), _cross_age(tsi_spread, sign)
    macd_support = sign * float(histogram.iloc[-1]) > 0
    tsi_support = sign * float(tsi_spread.iloc[-1]) > 0
    macd_opposed = sign * float(histogram.iloc[-1]) < 0
    tsi_opposed = sign * float(tsi_spread.iloc[-1]) < 0
    macd_expanding = _expanding_now(histogram, sign)
    tsi_expanding = _expanding_now(tsi_spread, sign)
    interval_start = None
    if cross_timestamp is not None and "timestamp" in frame.columns:
        try:
            timestamps = pd.to_numeric(frame.loc[close.index, "timestamp"], errors="coerce")
            matches = timestamps[timestamps >= int(cross_timestamp)]
            if len(matches):
                interval_start = int(matches.index[0])
        except (TypeError, ValueError, OverflowError, KeyError):
            interval_start = None
    if interval_start is not None:
        interval_hist = (histogram.loc[interval_start:] * sign).dropna()
        interval_tsi = (tsi_spread.loc[interval_start:] * sign).dropna()
        interval_support = min(
            float(interval_hist.iloc[-1]) if len(interval_hist) else 0.0,
            float(interval_tsi.iloc[-1]) if len(interval_tsi) else 0.0,
        )
        peak_support = min(
            float(interval_hist.max()) if len(interval_hist) else 0.0,
            float(interval_tsi.max()) if len(interval_tsi) else 0.0,
        )
        decline_ratio = (peak_support - interval_support) / peak_support if peak_support > 0 else 0.0
        opposing_bars = int(((interval_hist < 0) | (interval_tsi < 0)).sum())
        momentum_declined_after_cross = bool(
            len(interval_hist) >= 3 and decline_ratio >= 0.35 and opposing_bars == 0
        )
    else:
        decline_ratio = None
        opposing_bars = None
        momentum_declined_after_cross = False
    fresh_cross_pair = (
        macd_age is not None and tsi_age is not None
        and macd_age <= MAX_CROSS_AGE and tsi_age <= MAX_CROSS_AGE
        and abs(macd_age - tsi_age) <= MAX_CROSS_AGE_GAP
    )
    recent_directional_turn = any(age is not None and age <= 2 for age in (macd_age, tsi_age))
    momentum_onset = bool(
        fresh_cross_pair and macd_support and tsi_support
        and macd_expanding and tsi_expanding
    )

    setup = str(setup_type or "").strip().upper()
    setup = {"REVERSAL_ENGINE": "LIQUIDITY_SWEEP_REVERSAL",
             "TREND_CONTINUATION_ENGINE": "TREND_CONTINUATION_RETEST"}.get(setup, setup)
    evidence_items = [
        str(item).strip().lower() for item in (evidence or [])
        if isinstance(item, (str, int, float))
    ]
    has_post_retest = any(item.startswith("post_mss_retest:") for item in evidence_items)
    has_reclaim = "reclaim" in evidence_items
    has_mss = "closed_mss" in evidence_items
    has_trigger = "directional_trigger" in evidence_items
    reversal_evidence_ok = (
        has_post_retest and has_reclaim and has_mss and has_trigger
        and (
            (setup == "LIQUIDITY_SWEEP_REVERSAL"
             and ("sweep" in evidence_items or "prior_liquidity_pool" in evidence_items))
            or (setup == "FAILED_AUCTION_REVERSAL"
                and "failed_auction" in evidence_items
                and "outside_acceptance_failed" in evidence_items)
        )
    )
    has_bos = any("bos" in item or "choch" in item for item in evidence_items)
    has_retest = any(
        token in item for item in evidence_items
        for token in ("retest:", "pullback:", "micro_pullback:")
    )
    has_trend_alignment = "trend_ema20_ema50_alignment" in evidence_items
    continuation_evidence_ok = (
        has_bos and "displacement" in evidence_items and has_retest
        and "post_retest_trigger" in evidence_items and has_trend_alignment
    )

    diagnostics = {
        "side": direction,
        "setup_type": setup or "LEGACY_PAIRED_ONSET",
        "momentum_mode": (
            "STRUCTURAL_REVERSAL" if setup in {"LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL"}
            else "STRUCTURAL_CONTINUATION" if setup == "TREND_CONTINUATION_RETEST"
            else "LEGACY_PAIRED_ONSET"
        ),
        "trend": "ALIGNED" if trend_ok else "OPPOSED" if trend_bad else "UNCONFIRMED",
        "ema50": round(fast_now, 10), "ema100": round(slow_now, 10),
        "macd": "SUPPORTING" if macd_support else "OPPOSING" if macd_opposed else "WAITING",
        "macd_histogram": round(float(histogram.iloc[-1]), 10),
        "macd_cross_age": macd_age, "macd_expanding": bool(macd_expanding),
        "tsi": "SUPPORTING" if tsi_support else "OPPOSING" if tsi_opposed else "WAITING",
        "tsi_value": round(float(tsi.iloc[-1]), 6),
        "tsi_spread": round(float(tsi_spread.iloc[-1]), 6),
        "tsi_signal_length": TSI_SIGNAL, "tsi_cross_age": tsi_age,
        "tsi_expanding": bool(tsi_expanding),
        "cross_age_gap": abs(macd_age - tsi_age) if macd_age is not None and tsi_age is not None else None,
        "fresh_cross_pair": bool(fresh_cross_pair),
        "recent_directional_turn": bool(recent_directional_turn),
        "momentum_onset": bool(momentum_onset), "bars": int(len(close)),
        "cross_timestamp": int(cross_timestamp) if cross_timestamp is not None else None,
        "momentum_interval_decline_ratio": round(float(decline_ratio), 4) if decline_ratio is not None else None,
        "momentum_interval_opposing_bars": opposing_bars,
        "momentum_declined_after_cross": momentum_declined_after_cross,
    }

    if momentum_declined_after_cross:
        return _result("REJECT", "MOMENTUM_DECLINED_AFTER_CROSS", **diagnostics)

    # Strong structural reversal evidence permits an early turn before EMA50/100 catch up.
    if setup in {"LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL"}:
        if not reversal_evidence_ok:
            return _result("WAIT", "REVERSAL_STRUCTURE_EVIDENCE_INCOMPLETE", **diagnostics)
        if macd_opposed or tsi_opposed:
            return _result("REJECT", "REVERSAL_MOMENTUM_OPPOSED", **diagnostics)
        if not (macd_support and tsi_support):
            return _result("WAIT", "REVERSAL_MACD_TSI_NOT_BOTH_SUPPORTING", **diagnostics)
        if not (macd_expanding or tsi_expanding or recent_directional_turn):
            return _result("WAIT", "REVERSAL_MOMENTUM_HAS_NO_FRESH_IMPULSE", **diagnostics)
        diagnostics["trend_override"] = "STRUCTURAL_REVERSAL" if trend_bad else None
        return _result("ACCEPT", "M15_REVERSAL_STRUCTURE_MOMENTUM_CONFIRMED", **diagnostics)

    # A continuation has its own BOS/displacement/retest/trigger/trend-alignment proof.
    if setup == "TREND_CONTINUATION_RETEST":
        if not continuation_evidence_ok:
            return _result("WAIT", "CONTINUATION_STRUCTURE_EVIDENCE_INCOMPLETE", **diagnostics)
        if trend_bad:
            return _result("REJECT", "M15_PRIMARY_TREND_OPPOSES_ENTRY", **diagnostics)
        if macd_opposed or tsi_opposed:
            return _result("REJECT", "CONTINUATION_MACD_TSI_OPPOSE_ENTRY", **diagnostics)
        if not (macd_support and tsi_support):
            return _result("WAIT", "CONTINUATION_MACD_TSI_NOT_BOTH_SUPPORTING", **diagnostics)
        # For a fully confirmed continuation retest, persistent directional support
        # is sufficient. Requiring a fresh MACD/TSI impulse here rejects healthy
        # pullbacks simply because momentum cooled during the retest. Opposing
        # momentum and a mature opposing M15 regime remain hard blockers.
        diagnostics["momentum_confirmation"] = (
            "FRESH_IMPULSE" if (macd_expanding or tsi_expanding or recent_directional_turn)
            else "PERSISTENT_SUPPORT"
        )
        return _result("ACCEPT", "M15_CONTINUATION_STRUCTURE_WITH_PERSISTENT_MOMENTUM", **diagnostics)

    # Backward-compatible legacy path: both crosses must still be fresh and paired.
    if trend_bad and not momentum_onset:
        return _result("REJECT", "M15_PRIMARY_TREND_OPPOSES_ENTRY", **diagnostics)
    if momentum_onset:
        return _result("ACCEPT", "M15_FRESH_MACD_TSI_CROSS_ONSET", **diagnostics)
    if macd_opposed or tsi_opposed:
        return _result("REJECT", "MACD_OR_TSI_OPPOSES_ENTRY", **diagnostics)
    if not fresh_cross_pair:
        return _result("WAIT", "MOMENTUM_CROSS_NOT_AT_ONSET", **diagnostics)
    if not (macd_support and tsi_support):
        return _result("WAIT", "MACD_AND_TSI_NOT_BOTH_SUPPORTING", **diagnostics)
    if not (macd_expanding and tsi_expanding):
        return _result("WAIT", "MOMENTUM_ONSET_NOT_CONFIRMED", **diagnostics)
    if not trend_ok:
        return _result("WAIT", "M15_PRIMARY_TREND_NOT_CONFIRMED", **diagnostics)
    return _result("ACCEPT", "M15_FRESH_MACD_TSI_CROSS_ONSET", **diagnostics)
