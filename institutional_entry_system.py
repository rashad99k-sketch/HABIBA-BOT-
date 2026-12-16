"""Canonical two-strategy institutional entry contracts.

This module is deliberately execution-free.  It normalizes the existing setup
engines, evaluates only closed candles, and produces evidence for the existing
UnifiedEntryAuthority/execution path.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from enum import Enum
import hashlib
import math
from typing import Any, Iterable, Mapping, Optional

import pandas as pd


INSTITUTIONAL_ZONE_GOLDEN_CROSS = "INSTITUTIONAL_ZONE_GOLDEN_CROSS"
INSTITUTIONAL_PRICE_ACTION = "INSTITUTIONAL_PRICE_ACTION"
PRICE_ACTION_SETUPS = frozenset({
    "LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL",
    "TREND_CONTINUATION_RETEST", "ACCEPTANCE_CONTINUATION",
    "EXHAUSTION_REVERSAL",
})
GOLDEN_CROSS_SETUP = "INSTITUTIONAL_GOLDEN_CROSS"


class OpportunityState(str, Enum):
    NEAR_SETUP = "NEAR_SETUP"
    SETUP_FORMING = "SETUP_FORMING"
    WAITING_FOR_RETEST = "WAITING_FOR_RETEST"
    RETEST_CONFIRMED = "RETEST_CONFIRMED"
    ENTRY_READY = "ENTRY_READY"
    INVALIDATED = "INVALIDATED"
    EXPIRED = "EXPIRED"


def strategy_for_setup(setup_type: Any) -> str:
    """Map legacy setup labels to exactly one canonical entry strategy."""
    setup = str(setup_type or "").strip().upper()
    if setup in PRICE_ACTION_SETUPS:
        return INSTITUTIONAL_PRICE_ACTION
    # The legacy early cross is retained as an implementation detail of the
    # canonical golden-cross family; it is not a third strategy.
    if setup in {"EARLY_CROSS_CONTINUATION", GOLDEN_CROSS_SETUP,
                 "INSTITUTIONAL_ZONE_GOLDEN_CROSS"}:
        return INSTITUTIONAL_ZONE_GOLDEN_CROSS
    return "NONE"


def setup_family(setup_type: Any) -> str:
    strategy = strategy_for_setup(setup_type)
    return "PRICE_ACTION_SETUP" if strategy == INSTITUTIONAL_PRICE_ACTION else strategy


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def canonical_cross_symbol(symbol: Any) -> str:
    """Normalize exchange/base symbols for stable cross-event identity."""
    value = str(symbol or "").strip().upper().replace(" ", "")
    if not value:
        return ""
    value = value.split(":", 1)[0].replace("-PERP", "").replace("_PERP", "")
    if "/" in value:
        value = value.split("/", 1)[0]
    elif value.endswith("USDT"):
        value = value[:-4]
    return value


def build_cross_event_key(symbol: Any, direction: Any, timeframe_ms: int, timestamp: Any) -> str:
    """Build the one canonical identity key shared by discovery and entry analysis."""
    return (
        f"{canonical_cross_symbol(symbol)}|{str(direction or '').upper()}|"
        f"{int(timeframe_ms)}|{int(timestamp)}|EMA50_100"
    )


def build_cross_event_id(symbol: Any, direction: Any, timeframe_ms: int, timestamp: Any) -> str:
    """Return the stable hash for a closed EMA50/EMA100 cross event."""
    return hashlib.sha256(build_cross_event_key(symbol, direction, timeframe_ms, timestamp).encode()).hexdigest()[:24]


def _closed_frame(frame: Any, now_ms: Optional[int] = None,
                  timeframe_ms: int = 900_000) -> pd.DataFrame:
    required = ["timestamp", "open", "high", "low", "close", "volume"]
    if not isinstance(frame, pd.DataFrame) or any(c not in frame.columns for c in required):
        return pd.DataFrame(columns=required)
    x = frame.loc[:, required].copy()
    for col in required:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    x = x.dropna().sort_values("timestamp").drop_duplicates("timestamp")
    if x.empty or (x.volume < 0).any() or (x[["open", "high", "low", "close"]] <= 0).any().any():
        return pd.DataFrame(columns=required)
    if (x.high < x[["open", "close", "low"]].max(axis=1)).any() or (x.low > x[["open", "close", "high"]].min(axis=1)).any():
        return pd.DataFrame(columns=required)
    if now_ms is not None:
        x = x[x.timestamp + int(timeframe_ms) <= int(now_ms)]
    return x.reset_index(drop=True)


def _atr(x: pd.DataFrame, period: int = 14) -> float:
    prev = x.close.shift(1)
    tr = pd.concat([x.high - x.low, (x.high - prev).abs(), (x.low - prev).abs()], axis=1).max(axis=1)
    value = tr.rolling(period, min_periods=period).mean().iloc[-1] if len(x) else float("nan")
    return float(value) if _finite(value) and float(value) > 0 else float("nan")


def _adx(x: pd.DataFrame, period: int = 14) -> float:
    if len(x) < period + 2:
        return float("nan")
    up, down = x.high.diff(), -x.low.diff()
    tr = pd.concat([x.high - x.low, (x.high - x.close.shift()).abs(), (x.low - x.close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    plus = 100 * up.where((up > down) & (up > 0), 0.0).ewm(alpha=1 / period, adjust=False).mean() / atr.replace(0, float("nan"))
    minus = 100 * down.where((down > up) & (down > 0), 0.0).ewm(alpha=1 / period, adjust=False).mean() / atr.replace(0, float("nan"))
    dx = 100 * (plus - minus).abs() / (plus + minus).replace(0, float("nan"))
    value = dx.ewm(alpha=1 / period, adjust=False, min_periods=period).mean().iloc[-1]
    return float(value) if _finite(value) else float("nan")


def _last_signal_cross(line: pd.Series, signal: pd.Series) -> dict[str, Any]:
    """Describe the latest closed-candle line/signal cross and its zero-line location."""
    spread = line - signal
    cross_idx, cross_direction = None, "NONE"
    for idx in range(len(spread) - 1, 0, -1):
        previous, current = spread.iloc[idx - 1], spread.iloc[idx]
        if not (_finite(previous) and _finite(current)):
            continue
        if float(previous) <= 0 < float(current):
            cross_idx, cross_direction = idx, "BULLISH"
            break
        if float(previous) >= 0 > float(current):
            cross_idx, cross_direction = idx, "BEARISH"
            break
    current_spread = spread.iloc[-1] if len(spread) else float("nan")
    current_direction = (
        "BULLISH" if _finite(current_spread) and float(current_spread) > 0 else
        "BEARISH" if _finite(current_spread) and float(current_spread) < 0 else
        "NEUTRAL"
    )
    reference = line.iloc[cross_idx] if cross_idx is not None else (line.iloc[-1] if len(line) else float("nan"))
    zero_position = (
        "ABOVE_ZERO" if _finite(reference) and float(reference) > 1e-12 else
        "BELOW_ZERO" if _finite(reference) and float(reference) < -1e-12 else
        "AT_ZERO" if _finite(reference) else "UNKNOWN"
    )
    age = len(spread) - 1 - cross_idx if cross_idx is not None else None
    location = f"{cross_direction}_{zero_position}" if cross_direction != "NONE" else "NO_RECENT_CROSS"
    return {
        "direction": current_direction,
        "cross_direction": cross_direction,
        "cross_age_bars": age,
        "zero_position": zero_position,
        "cross_location": location,
        "available": bool(_finite(line.iloc[-1]) and _finite(signal.iloc[-1])) if len(line) and len(signal) else False,
    }


def _last_zero_cross(line: pd.Series) -> dict[str, Any]:
    """Detect the latest closed-candle cross of the indicator's own zero line."""
    cross_direction, cross_idx = "NONE", None
    for idx in range(len(line) - 1, 0, -1):
        previous, current = line.iloc[idx - 1], line.iloc[idx]
        if not (_finite(previous) and _finite(current)):
            continue
        if float(previous) <= 0 < float(current):
            cross_direction, cross_idx = "BULLISH", idx
            break
        if float(previous) >= 0 > float(current):
            cross_direction, cross_idx = "BEARISH", idx
            break
    return {
        "direction": cross_direction,
        "age_bars": len(line) - 1 - cross_idx if cross_idx is not None else None,
    }


def _momentum(x: pd.DataFrame) -> dict[str, Any]:
    """Calculate MACD/TSI signal-line crosses on closed candles, not indicator slope."""
    close = x.close
    fast = close.ewm(span=12, adjust=False).mean()
    slow = close.ewm(span=26, adjust=False).mean()
    macd = fast - slow
    macd_signal = macd.ewm(span=9, adjust=False).mean()
    macd_hist = macd - macd_signal

    change = close.diff()
    tsi_num = change.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi_den = change.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100 * tsi_num / tsi_den.replace(0, float("nan"))
    tsi_signal = tsi.ewm(span=13, adjust=False).mean()

    macd_state = _last_signal_cross(macd, macd_signal)
    tsi_state = _last_signal_cross(tsi, tsi_signal)
    macd_zero_cross = _last_zero_cross(macd)
    tsi_zero_cross = _last_zero_cross(tsi)
    return {
        "macd": float(macd.iloc[-1]) if _finite(macd.iloc[-1]) else None,
        "macd_signal": float(macd_signal.iloc[-1]) if _finite(macd_signal.iloc[-1]) else None,
        "macd_histogram": float(macd_hist.iloc[-1]) if _finite(macd_hist.iloc[-1]) else None,
        "macd_direction": macd_state["direction"],
        "macd_cross_direction": macd_state["cross_direction"],
        "macd_cross_age_bars": macd_state["cross_age_bars"],
        "macd_zero_position": macd_state["zero_position"],
        "macd_cross_location": macd_state["cross_location"],
        "macd_zero_cross_direction": macd_zero_cross["direction"],
        "macd_zero_cross_age_bars": macd_zero_cross["age_bars"],
        "macd_available": macd_state["available"],
        "tsi": float(tsi.iloc[-1]) if _finite(tsi.iloc[-1]) else None,
        "tsi_signal": float(tsi_signal.iloc[-1]) if _finite(tsi_signal.iloc[-1]) else None,
        "tsi_direction": tsi_state["direction"],
        "tsi_cross_direction": tsi_state["cross_direction"],
        "tsi_cross_age_bars": tsi_state["cross_age_bars"],
        "tsi_zero_position": tsi_state["zero_position"],
        "tsi_cross_location": tsi_state["cross_location"],
        "tsi_zero_cross_direction": tsi_zero_cross["direction"],
        "tsi_zero_cross_age_bars": tsi_zero_cross["age_bars"],
        "tsi_available": tsi_state["available"],
    }


def build_momentum_assessment(momentum: Mapping[str, Any], side: str) -> dict[str, Any]:
    """Create an advisory 0-20 momentum score; it never authorizes or blocks an entry."""
    direction = str(side or "").upper()
    expected = "BULLISH" if direction == "BUY" else "BEARISH" if direction == "SELL" else ""
    opposite = "BEARISH" if expected == "BULLISH" else "BULLISH"

    def component(name: str, early_zero: str) -> dict[str, Any]:
        current = str(momentum.get(f"{name}_direction") or "NEUTRAL").upper()
        cross = str(momentum.get(f"{name}_cross_direction") or "NONE").upper()
        age_raw = momentum.get(f"{name}_cross_age_bars")
        try:
            age = int(age_raw) if age_raw is not None else None
        except (TypeError, ValueError, OverflowError):
            age = None
        zero = str(momentum.get(f"{name}_zero_position") or "UNKNOWN").upper()
        available = momentum.get(f"{name}_available")
        if available is None:
            available = current in {"BULLISH", "BEARISH"} or cross in {"BULLISH", "BEARISH"}
        zero_cross = str(momentum.get(f"{name}_zero_cross_direction") or "NONE").upper()
        zero_age_raw = momentum.get(f"{name}_zero_cross_age_bars")
        try:
            zero_age = int(zero_age_raw) if zero_age_raw is not None else None
        except (TypeError, ValueError, OverflowError):
            zero_age = None
        fresh_cross = age is not None and 0 <= age <= 3
        fresh_zero_cross = zero_age is not None and 0 <= zero_age <= 3
        early_cross = bool(
            available and fresh_cross and cross == expected and zero == early_zero
        )
        if not available:
            points, state = 5, "UNAVAILABLE"
        elif fresh_cross and cross == expected:
            points = 10 if zero == early_zero else 9 if zero == "AT_ZERO" else 7
            if fresh_zero_cross and zero_cross == expected:
                points = max(points, 8)
            state = "SUPPORTIVE"
        elif fresh_zero_cross and zero_cross == expected:
            points, state = 8, "SUPPORTIVE"
        elif current == expected:
            points, state = 6, "SUPPORTIVE"
        elif (fresh_cross and cross == opposite) or (fresh_zero_cross and zero_cross == opposite):
            points, state = 2, "OPPOSING"
        elif current == opposite:
            points, state = 3, "OPPOSING"
        else:
            points, state = 5, "NEUTRAL"
        return {
            "state": state, "points": points, "max_points": 10,
            "direction": current, "cross_direction": cross,
            "cross_age_bars": age, "zero_position": zero,
            "cross_location": momentum.get(f"{name}_cross_location") or "UNKNOWN",
            "zero_line_cross_direction": zero_cross,
            "zero_line_cross_age_bars": zero_age,
            "zero_line_confirmation": bool(fresh_zero_cross and zero_cross == expected),
            "early_cross": early_cross, "available": bool(available),
        }

    macd = component("macd", "BELOW_ZERO" if expected == "BULLISH" else "ABOVE_ZERO")
    tsi = component("tsi", "BELOW_ZERO" if expected == "BULLISH" else "ABOVE_ZERO")
    score = int(macd["points"] + tsi["points"])
    available = [item for item in (macd, tsi) if item["available"]]
    if not available:
        signal = "UNAVAILABLE"
    elif all(item["state"] == "SUPPORTIVE" for item in available):
        signal = "SUPPORTIVE"
    elif all(item["state"] == "OPPOSING" for item in available):
        signal = "OPPOSING"
    else:
        signal = "MIXED" if any(item["state"] in {"SUPPORTIVE", "OPPOSING"} for item in available) else "NEUTRAL"
    grade = "STRONG" if score >= 16 else "MODERATE" if score >= 11 else "NEUTRAL" if score >= 8 else "WEAK"
    early = bool(macd["early_cross"] or tsi["early_cross"])
    return {
        "score": score, "max_score": 20, "grade": grade, "signal": signal,
        "recommendation": "EARLY_OPPORTUNITY" if early else signal,
        "early_opportunity": early, "entry_blocking": False,
        "components": {"macd": macd, "tsi": tsi},
    }


def evaluate_momentum_quality(
    frame: pd.DataFrame, side: str, *, now_ms: Optional[int] = None,
    timeframe_ms: int = 900_000,
) -> dict[str, Any]:
    """Return a closed-candle MACD/TSI assessment for Watchlist display only."""
    direction = str(side or "").upper()
    x = _closed_frame(frame, now_ms, timeframe_ms)
    if direction not in {"BUY", "SELL"} or len(x) < 35:
        return build_momentum_assessment({}, direction)
    return build_momentum_assessment(_momentum(x), direction)


def detect_ema50_100_cross(frame: pd.DataFrame, side: str, *, now_ms: Optional[int] = None,
                           timeframe_ms: int = 900_000, max_age_bars: int = 48,
                           symbol: str = "") -> dict[str, Any]:
    """Detect a fresh EMA50/EMA100 event using closed candles only."""
    direction = str(side or "").upper()
    x = _closed_frame(frame, now_ms, timeframe_ms)
    if direction not in {"BUY", "SELL"} or len(x) < 105:
        return {"status": "WAIT", "reason": "INSUFFICIENT_CLOSED_HISTORY", "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS}
    ema50 = x.close.ewm(span=50, adjust=False, min_periods=50).mean()
    ema100 = x.close.ewm(span=100, adjust=False, min_periods=100).mean()
    cross_idx = None
    cross_direction = None
    # The latest cross of either direction owns the regime. An older BUY cross
    # cannot remain executable after a newer SELL cross (and vice versa).
    for idx in range(len(x) - 1, max(0, len(x) - max(1, int(max_age_bars)) - 2), -1):
        prev_gap = float(ema50.iloc[idx - 1] - ema100.iloc[idx - 1])
        gap = float(ema50.iloc[idx] - ema100.iloc[idx])
        if prev_gap <= 0 < gap:
            cross_idx, cross_direction = idx, "BUY"
            break
        if prev_gap >= 0 > gap:
            cross_idx, cross_direction = idx, "SELL"
            break
    if cross_idx is None:
        return {"status": "WAIT", "reason": "NO_FRESH_EMA50_EMA100_CROSS", "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS,
            "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1])}
    if cross_direction != direction:
        return {"status": "WAIT", "reason": "LATEST_EMA50_EMA100_CROSS_OPPOSES_DIRECTION",
            "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS, "direction": cross_direction,
            "cross_timestamp": int(x.timestamp.iloc[cross_idx]),
            "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1])}
    ts = int(x.timestamp.iloc[cross_idx])
    event_key = build_cross_event_key(symbol, direction, timeframe_ms, ts)
    event_id = build_cross_event_id(symbol, direction, timeframe_ms, ts)
    return {"status": "CONFIRMED", "reason": "CLOSED_EMA50_EMA100_CROSS", "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS,
            "direction": direction, "cross_timestamp": ts, "cross_event_id": event_id,
            "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1]),
            "cross_location_timestamp": ts, "cross_age_bars": len(x) - 1 - cross_idx,
            "cross_event_key": event_key}


def evaluate_golden_cross_setup(
    frame: pd.DataFrame, side: str, zones: Iterable[Mapping[str, Any]], *,
    now_ms: Optional[int] = None, timeframe_ms: int = 900_000, symbol: str = "",
) -> dict[str, Any]:
    """Evaluate the EMA50/EMA100 regime with strong retest and early-scalp modes."""
    direction = str(side or "").upper()
    x = _closed_frame(frame, now_ms, timeframe_ms)
    cross = detect_ema50_100_cross(
        x, direction, max_age_bars=max(len(x), 1),
        timeframe_ms=timeframe_ms, symbol=symbol,
    )
    momentum_assessment = evaluate_momentum_quality(
        x, direction, timeframe_ms=timeframe_ms,
    )
    base = {"strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS, "setup_type": GOLDEN_CROSS_SETUP,
            "side": direction, "cross": cross, "state": OpportunityState.SETUP_FORMING.value,
            "momentum_assessment": momentum_assessment}
    if cross.get("status") != "CONFIRMED":
        base.update({"state": OpportunityState.NEAR_SETUP.value, "reason": cross.get("reason")})
        return base
    if direction == "BUY" and float(cross.get("ema50", 0) or 0) <= float(cross.get("ema100", 0) or 0):
        base.update({"state": OpportunityState.NEAR_SETUP.value, "reason": "BULLISH_EMA_REGIME_LOST"})
        return base
    if direction == "SELL" and float(cross.get("ema50", 0) or 0) >= float(cross.get("ema100", 0) or 0):
        base.update({"state": OpportunityState.NEAR_SETUP.value, "reason": "BEARISH_EMA_REGIME_LOST"})
        return base
    cross_ts = int(cross["cross_timestamp"])
    cross_idx = next((i for i, ts in enumerate(x.timestamp) if int(ts) == cross_ts), None)
    if cross_idx is None:
        base.update({"state": OpportunityState.INVALIDATED.value, "reason": "cross_candle_not_closed"})
        return base

    from zone_quality_evaluator import evaluate_zone_quality

    expected_kind = {"BUY": {"DEMAND", "ORDER_BLOCK", "BULLISH"},
                     "SELL": {"SUPPLY", "ORDER_BLOCK", "BEARISH"}}.get(direction, set())
    candidates, last_quality = [], None
    latest_ts, rows = int(x.timestamp.iloc[-1]), x.to_dict("records")
    for raw in zones or ():
        if not isinstance(raw, Mapping):
            continue
        try:
            low, high = float(raw.get("low")), float(raw.get("high"))
        except (TypeError, ValueError):
            continue
        kind = str(raw.get("kind") or raw.get("type") or "").upper()
        if not (0 < low < high and kind in expected_kind):
            continue
        candidate = dict(raw)
        candidate.setdefault("zone_id", f"zone:{direction}:{cross_ts}:{low:.12g}:{high:.12g}")
        candidate["kind"] = kind
        if candidate.get("formation_timestamp") is None:
            candidate["formation_timestamp"] = next(
                (candidate.get(key) for key in (
                    "zone_created_timestamp", "created_timestamp", "origin_timestamp",
                    "created_at_timestamp", "available_timestamp",
                ) if candidate.get(key) is not None), None,
            )
        formation = candidate.get("formation_timestamp")
        try:
            if formation is not None and int(formation) > latest_ts:
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        if candidate.get("fresh") is None:
            candidate.pop("fresh", None)
        provisional = evaluate_zone_quality(
            direction, candidate, rows,
            crossover={"status": "ACCEPT", "timestamp": cross_ts,
                       "cross_event_id": cross["cross_event_id"]},
            as_of_timestamp=latest_ts,
        )
        last_quality = provisional
        if provisional.get("status") != "VALID" or int(provisional.get("score", 0) or 0) < 50:
            continue
        formation_idx = next((i for i, ts in enumerate(x.timestamp)
                              if formation is not None and int(ts) >= int(formation)), None)
        zone_start_idx = max(cross_idx + 1, (formation_idx + 1) if formation_idx is not None else cross_idx + 1)
        candidates.append((candidate, provisional, low, high, zone_start_idx))

    if not candidates:
        base.update({"state": OpportunityState.INVALIDATED.value,
                     "reason": "NO_CAUSAL_QUALIFIED_INSTITUTIONAL_ZONE",
                     "zone_quality": last_quality})
        return base
    price = float(x.close.iloc[-1])
    candidates.sort(key=lambda item: (
        int(item[1].get("score", 0) or 0),
        -max(item[2] - price, 0.0, price - item[3]),
    ), reverse=True)

    waiting, consumed, stale = None, [], []
    for selected, provisional, low, high, zone_start_idx in candidates:
        score = int(provisional.get("score", 0) or 0)
        breakout_idx = None
        if score >= 70:
            # STRONG zone: retain structural breakout -> first retest.
            for i in range(zone_start_idx, len(x)):
                candle = x.iloc[i]
                is_breakout = (
                    float(candle.close) > high and float(candle.close) > float(candle.open)
                    if direction == "BUY" else
                    float(candle.close) < low and float(candle.close) < float(candle.open)
                )
                if is_breakout:
                    breakout_idx = i
                    break
            if breakout_idx is None:
                if waiting is None:
                    waiting = (selected, provisional, None, "WAITING_FOR_DIRECTIONAL_ZONE_BREAKOUT")
                continue
            retest_start_idx, mode = breakout_idx + 1, "TREND_RETEST"
        else:
            # MODERATE zone: first post-formation touch/rejection is scalp-only.
            retest_start_idx, mode = zone_start_idx, "EARLY_SCALP"

        retest_idx = next((i for i in range(retest_start_idx, len(x))
            if float(x.low.iloc[i]) <= high and float(x.high.iloc[i]) >= low), None)
        if retest_idx is None:
            if waiting is None:
                waiting = (selected, provisional, breakout_idx,
                           "RETEST_PENDING" if breakout_idx is not None else "SCALP_ZONE_TOUCH_PENDING")
            continue
        candle = x.iloc[retest_idx]
        rejected = (
            float(candle.close) > float(candle.open) and float(candle.close) > high
            if direction == "BUY" else
            float(candle.close) < float(candle.open) and float(candle.close) < low
        )
        retest = {
            "timestamp": int(candle.timestamp), "cross_event_id": cross["cross_event_id"],
            "breakout_timestamp": int(x.timestamp.iloc[breakout_idx]) if breakout_idx is not None else None,
            "confirmed": bool(rejected), "attempt_number": 1,
            "failed_attempts_before": 0, "mode": mode,
        }
        if not rejected:
            consumed.append({"zone": selected, "zone_quality": provisional,
                "breakout": None if breakout_idx is None else {
                    "timestamp": int(x.timestamp.iloc[breakout_idx]), "confirmed": True},
                "retest": retest})
            continue
        final_quality = evaluate_zone_quality(
            direction, selected, rows,
            crossover={"status": "ACCEPT", "timestamp": cross_ts,
                       "cross_event_id": cross["cross_event_id"]},
            retest=retest, as_of_timestamp=latest_ts,
        )
        retest["quality_score_after_retest"] = int(final_quality.get("score", 0) or 0)
        threshold = 70 if mode == "TREND_RETEST" else 50
        if final_quality.get("status") != "VALID" or int(final_quality.get("score", 0) or 0) < threshold:
            consumed.append({"zone": selected, "zone_quality": final_quality,
                "breakout": None if breakout_idx is None else {
                    "timestamp": int(x.timestamp.iloc[breakout_idx]), "confirmed": True},
                "retest": retest})
            continue
        if latest_ts - int(retest["timestamp"]) > int(timeframe_ms):
            stale.append({"zone": selected, "zone_quality": final_quality,
                "breakout": None if breakout_idx is None else {
                    "timestamp": int(x.timestamp.iloc[breakout_idx]), "confirmed": True},
                "retest": retest})
            continue

        momentum, adx = _momentum(x), _adx(x)
        momentum_assessment = build_momentum_assessment(momentum, direction)
        volume_base = float(x.volume.iloc[max(0, len(x) - 21):-1].mean()) if len(x) >= 21 else 0.0
        volume_ratio = float(x.volume.iloc[-1]) / volume_base if volume_base > 0 else 0.0
        momentum_components = momentum_assessment.get("components", {})
        macd_state = momentum_components.get("macd", {})
        tsi_state = momentum_components.get("tsi", {})
        confirmations = {
            "macd_aligned": macd_state.get("state") == "SUPPORTIVE",
            "tsi_aligned": tsi_state.get("state") == "SUPPORTIVE",
            "macd_opposes": macd_state.get("state") == "OPPOSING",
            "tsi_opposes": tsi_state.get("state") == "OPPOSING",
            "opposing_momentum": momentum_assessment.get("signal") == "OPPOSING",
            "adx_supportive": _finite(adx) and adx >= 18,
            "volume_supportive": volume_ratio >= 1.0,
            # MACD/TSI are advisory scoring only; structural entry proof remains authoritative.
            "entry_allowed": True,
        }
        event_id = hashlib.sha256(
            f"{cross['cross_event_id']}|{selected['zone_id']}|{retest['timestamp']}|{mode}".encode()
        ).hexdigest()[:24]
        return {
            **base, "state": OpportunityState.ENTRY_READY.value,
            "reason": "GOLDEN_CROSS_EARLY_SCALP_READY" if mode == "EARLY_SCALP" else "GOLDEN_CROSS_ENTRY_READY",
            "entry_mode": mode, "zone": selected, "zone_quality": final_quality,
            "retest": retest, "confirmations": confirmations, "adx": adx,
            "volume_ratio": volume_ratio, "momentum": momentum,
            "momentum_assessment": momentum_assessment, "event_id": event_id,
            "zone_event_id": str(selected["zone_id"]),
        }

    if waiting is not None:
        selected, quality, breakout_idx, reason = waiting
        base.update({"state": OpportunityState.WAITING_FOR_RETEST.value,
            "reason": reason, "zone": selected, "zone_quality": quality,
            "breakout": None if breakout_idx is None else {
                "timestamp": int(x.timestamp.iloc[breakout_idx]), "confirmed": True}})
        return base
    if consumed:
        item = consumed[0]
        # Preserve the established rejection reason for a failed first touch;
        # use a separate reason when the retest candle was valid but quality fell.
        consumed_reason = (
            "FIRST_RETEST_FAILED_ZONE_CONSUMED"
            if item.get("retest", {}).get("confirmed") is False
            else "ZONE_QUALITY_BELOW_THRESHOLD_AFTER_RETEST"
        )
        base.update({"state": OpportunityState.INVALIDATED.value,
            "reason": consumed_reason,
            "zone": item["zone"], "zone_quality": item["zone_quality"],
            "breakout": item["breakout"], "retest": item["retest"],
            "consumed_zone_count": len(consumed)})
        return base
    if stale:
        item = stale[0]
        base.update({"state": OpportunityState.INVALIDATED.value,
            "reason": "RETEST_CONFIRMATION_STALE_ZONE_CONSUMED",
            "zone": item["zone"], "zone_quality": item["zone_quality"],
            "breakout": item["breakout"], "retest": item["retest"],
            "stale_zone_count": len(stale)})
        return base
    base.update({"state": OpportunityState.INVALIDATED.value,
                 "reason": "NO_QUALIFIED_INSTITUTIONAL_ZONE_AFTER_RETEST"})
    return base

def evaluate_zone_score(zone: Mapping[str, Any], *, side: str = "BUY") -> dict[str, Any]:
    """Return the documented 0-100 institutional zone score and audit fields."""
    direction = str(side or "").upper()
    weights = {"origin_strength": 15, "displacement": 15, "bos_mss": 15,
               "liquidity_context": 10, "volume": 10, "freshness": 10,
               "retest_quality": 10, "mitigation": 5, "invalidation": 5,
               "distance": 5}
    def yes(*keys: str) -> bool:
        return any(zone.get(k) is True or zone.get(k) == 1 for k in keys)
    points = {
        "origin_strength": 15 if float(zone.get("strength", 0) or 0) >= 7 else 0,
        "displacement": 15 if yes("displacement_confirmed", "displacement") else 0,
        "bos_mss": 15 if yes("bos_confirmed", "mss_confirmed", "choch_confirmed") else 0,
        "liquidity_context": 10 if yes("liquidity_sweep_confirmed", "liquidity_confirmed") else 0,
        "volume": 10 if yes("volume_confirmed") else 0,
        "freshness": 10 if (zone.get("fresh") is True and int(zone.get("touch_count", 0) or 0) <= 1) else 0,
        "retest_quality": 10 if yes("retest_confirmed", "rejection_confirmed") else 0,
        "mitigation": 5 if int(zone.get("mitigation_count", 0) or 0) == 0 else 0,
        "invalidation": 5 if not yes("invalidated") else 0,
        "distance": 5 if _finite(zone.get("distance_atr")) and float(zone.get("distance_atr")) <= 1.5 else 0,
    }
    score = int(sum(points.values()))
    if yes("invalidated"):
        classification = "INVALIDATED ZONE"
    elif score >= 85:
        classification = "STRONG INSTITUTIONAL ZONE"
    elif score >= 70:
        classification = "HIGH QUALITY ZONE"
    elif score >= 55:
        classification = "MODERATE ZONE"
    else:
        classification = "WEAK / REJECTED"
    return {"score": score, "classification": classification, "side": direction,
            "invalidated": bool(yes("invalidated")), "weights": weights, "points": points}


def classify_opportunity(row: Mapping[str, Any]) -> str:
    decision_state = str(row.get("decision_state", "")).upper()
    if decision_state == "ENTRY_READY":
        return OpportunityState.ENTRY_READY.value
    if decision_state == "WAITING_FOR_RETEST":
        return OpportunityState.WAITING_FOR_RETEST.value
    if decision_state == "WAITING_FOR_CONFIRMATION":
        return OpportunityState.SETUP_FORMING.value
    if decision_state in {"INVALIDATED", "REJECTED"}:
        return OpportunityState.INVALIDATED.value
    if row.get("invalidated"):
        return OpportunityState.INVALIDATED.value
    if row.get("retest_confirmed"):
        return OpportunityState.RETEST_CONFIRMED.value
    if row.get("cross_confirmed") or row.get("setup_type") in PRICE_ACTION_SETUPS:
        return OpportunityState.WAITING_FOR_RETEST.value if row.get("retest_pending", True) else OpportunityState.SETUP_FORMING.value
    return OpportunityState.NEAR_SETUP.value


def normalize_analysis(row: Mapping[str, Any]) -> dict[str, Any]:
    """Attach canonical strategy and transparent scanner/watchlist fields."""
    out = dict(row)
    setup = str(out.get("decision_setup_type") or out.get("setup_type") or "").upper()
    out["strategy"] = strategy_for_setup(setup)
    out["setup_family"] = setup_family(setup)
    # One executable entry strategy is enabled in this deployment.
    out["strategy_count"] = 1
    out["opportunity_state"] = classify_opportunity(out)
    out["rejection_reason"] = out.get("decision_reason") if out.get("decision_state") != "ENTRY_READY" else ""
    return out


@dataclass(frozen=True)
class UnifiedAuthorization:
    authority: str
    strategy: str
    setup_type: str
    symbol: str
    side: str
    event_id: str
    cross_event_id: str = ""
    zone_event_id: str = ""
    liquidity_event_id: str = ""
    setup_event_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def authorize_analysis(row: Mapping[str, Any]) -> tuple[bool, str, Optional[UnifiedAuthorization]]:
    """Validate strategy identity only; existing execution guards remain authoritative."""
    normalized = normalize_analysis(row)
    strategy = normalized.get("strategy")
    if strategy not in {INSTITUTIONAL_ZONE_GOLDEN_CROSS, INSTITUTIONAL_PRICE_ACTION}:
        return False, "unsupported_entry_strategy", None
    if normalized.get("decision_state") != "ENTRY_READY":
        return False, str(normalized.get("decision_reason") or "setup_not_entry_ready"), None
    event_id = str(normalized.get("event_id") or normalized.get("cross_event_id") or "")
    if not event_id:
        return False, "missing_setup_event_id", None
    auth = UnifiedAuthorization("UNIFIED_ENTRY_AUTHORITY", strategy,
        str(normalized.get("decision_setup_type") or normalized.get("setup_type") or ""),
        str(normalized.get("symbol") or ""), str(normalized.get("side") or ""), event_id,
        str(normalized.get("cross_event_id") or ""), str(normalized.get("zone_event_id") or ""),
        str(normalized.get("liquidity_event_id") or ""), event_id)
    return True, "authorized_existing_execution_path", auth
