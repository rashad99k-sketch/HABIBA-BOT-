"""Bounded EMA50/EMA100 institutional discovery for GGP.

This module is discovery-only. It never authorizes or submits trades. The
Unified Active Watchlist re-analyzes every candidate in both directions and
requires the existing institutional-zone, retest, and confirmation gates.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
import math
import time

import numpy as np
import pandas as pd

from institutional_entry_system import (
    build_cross_event_id,
    build_cross_event_key,
    canonical_cross_symbol,
)

REQUIRED = ("timestamp", "open", "high", "low", "close", "volume")
EMA_FAST = 50
EMA_SLOW = 100
MIN_CLOSED_CANDLES = 100


def _valid_closed_frame(frame: Any, timeframe_seconds: int, now_ms: Optional[int] = None) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame) or any(c not in frame.columns for c in REQUIRED):
        return pd.DataFrame(columns=REQUIRED)
    x = frame.loc[:, REQUIRED].copy()
    for col in REQUIRED:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    x = x.dropna().sort_values("timestamp").drop_duplicates("timestamp")
    if x.empty or (x.volume < 0).any() or (x[["open", "high", "low", "close"]] <= 0).any().any():
        return pd.DataFrame(columns=REQUIRED)
    if (x.high < x[["open", "close", "low"]].max(axis=1)).any():
        return pd.DataFrame(columns=REQUIRED)
    if (x.low > x[["open", "close", "high"]].min(axis=1)).any():
        return pd.DataFrame(columns=REQUIRED)
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    x = x[x.timestamp + int(timeframe_seconds) * 1000 <= now_ms]
    return x.reset_index(drop=True)


def _atr_series(x: pd.DataFrame, period: int = 14) -> pd.Series:
    prev = x.close.shift(1)
    tr = pd.concat([x.high - x.low, (x.high - prev).abs(), (x.low - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def _adx_di(x: pd.DataFrame, period: int = 14) -> Tuple[pd.Series, pd.Series, pd.Series]:
    high, low, close = x.high, x.low, x.close
    up, down = high.diff(), -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    plus_di = 100 * plus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean() / atr.replace(0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean() / atr.replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx = dx.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    return adx, plus_di, minus_di


def _confirmed_pivots(x: pd.DataFrame, left_right: int = 2) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    highs: List[Tuple[int, float]] = []
    lows: List[Tuple[int, float]] = []
    n = max(1, int(left_right))
    for i in range(n, len(x) - n):
        h, lo = float(x.high.iloc[i]), float(x.low.iloc[i])
        if h > float(x.high.iloc[i - n:i].max()) and h >= float(x.high.iloc[i + 1:i + n + 1].max()):
            highs.append((i, h))
        if lo < float(x.low.iloc[i - n:i].min()) and lo <= float(x.low.iloc[i + 1:i + n + 1].min()):
            lows.append((i, lo))
    return highs, lows


def _cross_discovery(x: pd.DataFrame, symbol: str, timeframe_seconds: int) -> Dict[str, Any]:
    empty = {"candidate": False, "side": "NEUTRAL", "cross_event_id": None}
    if not isinstance(x, pd.DataFrame) or len(x) < MIN_CLOSED_CANDLES:
        return empty
    close = x.close
    ema50 = close.ewm(span=EMA_FAST, adjust=False, min_periods=EMA_FAST).mean()
    ema100 = close.ewm(span=EMA_SLOW, adjust=False, min_periods=EMA_SLOW).mean()
    last = len(x) - 1
    cross_idx = None
    side = None
    # The latest closed cross owns the event. No open candle is present here.
    for idx in range(last, max(1, last - 48), -1):
        previous_gap = float(ema50.iloc[idx - 1] - ema100.iloc[idx - 1])
        current_gap = float(ema50.iloc[idx] - ema100.iloc[idx])
        if previous_gap <= 0 < current_gap:
            cross_idx, side = idx, "BUY"
            break
        if previous_gap >= 0 > current_gap:
            cross_idx, side = idx, "SELL"
            break
    if cross_idx is None:
        return {**empty, "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1])}
    ts = int(x.timestamp.iloc[cross_idx])
    event_key = build_cross_event_key(symbol, side, timeframe_seconds * 1000, ts)
    event_id = build_cross_event_id(symbol, side, timeframe_seconds * 1000, ts)
    gap = abs(float(ema50.iloc[cross_idx] - ema100.iloc[cross_idx]))
    atr = _atr_series(x).iloc[cross_idx]
    gap_atr = gap / float(atr) if pd.notna(atr) and float(atr) > 0 else None
    return {
        "candidate": True, "side": side, "cross_timestamp": ts,
        "cross_event_id": event_id, "cross_age_bars": last - cross_idx,
        "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1]),
        "cross_ema_gap": gap, "cross_gap_atr": round(float(gap_atr), 4) if gap_atr is not None else None,
        "event_key": event_key,
    }


def cross_freshness_score(cross_age_bars: Any) -> int:
    """Return the discovery-priority points assigned to a cross by age."""
    try:
        age = max(0, int(cross_age_bars))
    except (TypeError, ValueError, OverflowError):
        age = 48
    return 10 if age == 0 else 8 if age <= 3 else 5 if age <= 8 else 2 if age <= 16 else 0


def score_professional_frame(frame: pd.DataFrame, min_dollar_volume: float = 500_000.0,
                             timeframe_seconds: int = 900, symbol: str = "") -> Dict[str, Any]:
    """Score a closed-candle EMA50/EMA100 discovery candidate from 0 to 100.

    Institutional-zone provenance is intentionally not inferred from ordinary
    support/resistance. The score records that validation as deferred to the
    Unified Active Watchlist instead of manufacturing an Order Block label.
    """
    result: Dict[str, Any] = {
        "score": 0.0, "side_hint": "NEUTRAL", "reasons": [], "failed_features": [],
        "volume_confirmed": False, "structure_confirmed": False,
        "data_quality": "UNKNOWN_CLOSED_CANDLES", "institutional_zone_validation": "DEFERRED_TO_WATCHLIST",
        "institutional_zone_source_required": True,
    }
    if len(frame) < MIN_CLOSED_CANDLES or any(c not in frame.columns for c in REQUIRED):
        result.update(data_quality="INSUFFICIENT_CLOSED_CANDLES")
        result["failed_features"].append(f"history_under_{MIN_CLOSED_CANDLES}_closed_candles")
        return result
    x = frame.copy()
    cross = _cross_discovery(x, symbol, timeframe_seconds)
    if not cross.get("candidate"):
        result.update(data_quality="VALID_CLOSED_CANDLES", latest_closed_timestamp=int(x.timestamp.iloc[-1]),
                      ema50=cross.get("ema50"), ema100=cross.get("ema100"), cross_event_id=None)
        result["failed_features"].append("no_fresh_ema50_ema100_cross")
        return result

    side = str(cross["side"])
    score = 30.0
    reasons = ["fresh_closed_ema50_ema100_cross"]
    failed: List[str] = []
    cross_age = int(cross.get("cross_age_bars", 0) or 0)
    freshness_score = cross_freshness_score(cross_age)
    score += freshness_score
    if freshness_score:
        reasons.append(f"cross_freshness_{freshness_score}_of_10")
    else:
        failed.append("cross_stale_for_priority")
    adx, plus_di, minus_di = _adx_di(x)
    atr = _atr_series(x)
    idx = len(x) - 1
    adx_now = float(adx.iloc[-1]) if pd.notna(adx.iloc[-1]) else float("nan")
    di_spread = abs(float(plus_di.iloc[-1]) - float(minus_di.iloc[-1])) if pd.notna(plus_di.iloc[-1]) and pd.notna(minus_di.iloc[-1]) else 0.0
    if math.isfinite(adx_now) and adx_now >= 25 and di_spread >= 5:
        score += 10; reasons.append("strong_adx_di_alignment")
    elif math.isfinite(adx_now) and adx_now >= 18 and di_spread >= 3:
        score += 6; reasons.append("acceptable_adx_di_alignment")
    else:
        failed.append("adx_di_alignment")
    volume_base = float(x.volume.iloc[max(0, idx - 20):idx].mean())
    volume_ratio = float(x.volume.iloc[-1]) / volume_base if volume_base > 0 else 0.0
    if volume_ratio >= 1.5:
        score += 10; reasons.append("volume_confirmation_strong")
    elif volume_ratio >= 1.0:
        score += 6; reasons.append("volume_confirmation_present")
    else:
        failed.append("volume_confirmation")
    dollar_volume = float((x.volume.iloc[-20:] * x.close.iloc[-20:]).mean())
    if dollar_volume >= min_dollar_volume:
        score += 10; reasons.append("dollar_liquidity_acceptable")
    else:
        failed.append("average_dollar_liquidity")
    cross_candle = x.iloc[-1 - int(cross.get("cross_age_bars", 0))]
    body = abs(float(cross_candle.close) - float(cross_candle.open))
    cross_atr = float(atr.iloc[-1 - int(cross.get("cross_age_bars", 0))]) if pd.notna(atr.iloc[-1 - int(cross.get("cross_age_bars", 0))]) else 0.0
    if cross_atr > 0 and body / cross_atr >= 0.5:
        score += 10; reasons.append("cross_candle_displacement")
    else:
        failed.append("cross_candle_strength")
    highs, lows = _confirmed_pivots(x.tail(80).reset_index(drop=True))
    levels = [v for _, v in highs[-6:]] + [v for _, v in lows[-6:]]
    price = float(x.close.iloc[-1])
    atr_now = float(atr.iloc[-1]) if pd.notna(atr.iloc[-1]) else 0.0
    swing_proximity = bool(levels and atr_now > 0 and min(abs(price - level) for level in levels) <= 1.5 * atr_now)
    pool_tolerance = max(atr_now * 0.12, price * 0.00015) if atr_now > 0 else price * 0.0003
    high_values = [value for _, value in highs[-8:]]
    low_values = [value for _, value in lows[-8:]]
    def has_equal_pool(values: List[float]) -> bool:
        return any(abs(left - right) <= pool_tolerance
                   for index, left in enumerate(values) for right in values[index + 1:])
    liquidity_pool_confirmed = bool(has_equal_pool(high_values) or has_equal_pool(low_values))
    if swing_proximity:
        score += 5; reasons.append("near_confirmed_swing")
    else:
        failed.append("swing_proximity")
    if liquidity_pool_confirmed:
        score += 5; reasons.append("equal_high_low_liquidity_pool_confirmed")
    else:
        failed.append("liquidity_confirmation_evidence")
    ema50 = x.close.ewm(span=EMA_FAST, adjust=False).mean()
    ema100 = x.close.ewm(span=EMA_SLOW, adjust=False).mean()
    aligned = (side == "BUY" and ema50.iloc[-1] > ema100.iloc[-1]) or (side == "SELL" and ema50.iloc[-1] < ema100.iloc[-1])
    if aligned:
        score += 5; reasons.append("post_cross_regime_alignment")
    else:
        failed.append("post_cross_regime_alignment")
    macd_fast = x.close.ewm(span=12, adjust=False).mean()
    macd_slow = x.close.ewm(span=26, adjust=False).mean()
    macd_hist = (macd_fast - macd_slow) - (macd_fast - macd_slow).ewm(span=9, adjust=False).mean()
    macd_ok = (side == "BUY" and macd_hist.iloc[-1] > 0) or (side == "SELL" and macd_hist.iloc[-1] < 0)
    if macd_ok:
        score += 5; reasons.append("macd_directional_confirmation")
    else:
        failed.append("macd_directional_confirmation")
    # Five points remain deliberately reserved for the Watchlist's validated
    # institutional zone; no generic pivot is promoted to an Order Block here.
    failed.append("institutional_zone_validation_deferred")
    result.update({
        "score": round(min(100.0, score), 2), "side_hint": side, "reasons": reasons,
        "failed_features": failed, "data_quality": "VALID_CLOSED_CANDLES", "price": price,
        "atr": atr_now, "volume_ratio": round(volume_ratio, 3),
        "average_dollar_volume": round(dollar_volume, 2), "volume_confirmed": volume_ratio >= 1.0,
        "structure_confirmed": swing_proximity, "swing_proximity": swing_proximity,
        "liquidity_pool_near": bool(swing_proximity and liquidity_pool_confirmed),
        "liquidity_pool_confirmed": liquidity_pool_confirmed,
        "adx": round(adx_now, 3) if math.isfinite(adx_now) else None,
        "di_spread": round(di_spread, 3), "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1]),
        "cross_event_id": cross["cross_event_id"], "cross_timestamp": cross["cross_timestamp"],
        "cross_age_bars": cross["cross_age_bars"], "cross_freshness_score": freshness_score,
        "cross_gap_atr": cross.get("cross_gap_atr"),
        "latest_closed_timestamp": int(x.timestamp.iloc[-1]),
    })
    return result


def professional_lightweight_scan(symbols: Iterable[str], fetch_frame: Callable[[str], Optional[pd.DataFrame]],
                                  timeframe_seconds: int = 900, top_n: int = 40, min_score: float = 50.0,
                                  max_symbols: int = 80, should_stop: Optional[Callable[[], bool]] = None,
                                  now_ms: Optional[int] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Bounded scan using a caller-provided cache; one failed symbol never aborts the cycle."""
    symbols = list(symbols)[:max(1, int(max_symbols))]
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    stats: Dict[str, Any] = {"total": len(symbols), "valid_data": 0, "data_error": 0,
                             "low_score": 0, "score_qualified": 0, "selected": 0,
                             "deferred_by_top_n": 0, "stopped_early": False, "data_error_reasons": {}}
    rows: List[Dict[str, Any]] = []
    seen_events = set()
    for symbol in symbols:
        if should_stop and should_stop():
            stats["stopped_early"] = True
            break
        try:
            closed = _valid_closed_frame(fetch_frame(symbol), timeframe_seconds, now_ms=now_ms)
            scored = score_professional_frame(closed, timeframe_seconds=timeframe_seconds, symbol=str(symbol))
            if scored.get("data_quality") != "VALID_CLOSED_CANDLES":
                stats["data_error"] += 1
                reason = str(scored.get("data_quality", "invalid_data"))
                stats["data_error_reasons"][reason] = stats["data_error_reasons"].get(reason, 0) + 1
                continue
            stats["valid_data"] += 1
            event_id = scored.get("cross_event_id")
            if event_id and event_id in seen_events:
                continue
            if event_id:
                seen_events.add(event_id)
            rows.append({"symbol": str(symbol), "canonical_symbol": canonical_cross_symbol(symbol),
                         "source": "professional_ema50_ema100_scan", **scored})
        except Exception as exc:
            stats["data_error"] += 1
            reason = f"{type(exc).__name__}:{str(exc)[:80]}"
            stats["data_error_reasons"][reason] = stats["data_error_reasons"].get(reason, 0) + 1
    rows.sort(key=lambda item: (float(item.get("score", 0) or 0),
                               int(item.get("cross_freshness_score", 0) or 0),
                               bool(item.get("volume_confirmed")),
                               bool(item.get("liquidity_pool_confirmed"))), reverse=True)
    qualified = [row for row in rows if float(row.get("score", 0) or 0) >= float(min_score)]
    selected = qualified[:max(0, int(top_n))]
    stats.update({"low_score": len(rows) - len(qualified), "score_qualified": len(qualified),
                  "selected": len(selected), "deferred_by_top_n": max(0, len(qualified) - len(selected)),
                  "outcome_counts": {"data_error": stats["data_error"], "low_score": len(rows) - len(qualified),
                                     "selected": len(selected)}})
    return selected, stats


def ema50_ema100_proximity(frame: Any, symbol: str, timeframe_seconds: int = 900,
                           now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Closed-candle EMA50/EMA100 ranking context; never authorizes entry."""
    x = _valid_closed_frame(frame, timeframe_seconds, now_ms=now_ms)
    empty = {"state": "INSUFFICIENT_DATA", "direction": "NEUTRAL", "score": 0.0,
             "ema50": None, "ema100": None, "gap_atr": None, "cross_event_id": None,
             "cross_timestamp": None, "latest_closed_timestamp": None,
             "role": "RANKING_ONLY_NOT_ENTRY_GATE"}
    if len(x) < MIN_CLOSED_CANDLES:
        return empty
    close = x.close.astype(float)
    fast = close.ewm(span=EMA_FAST, adjust=False, min_periods=EMA_FAST).mean()
    slow = close.ewm(span=EMA_SLOW, adjust=False, min_periods=EMA_SLOW).mean()
    atr = _atr_series(x).iloc[-1]
    if pd.isna(atr) or float(atr) <= 0:
        return {**empty, "state": "INVALID_ATR"}
    gap = float(fast.iloc[-1] - slow.iloc[-1])
    previous_gap = float(fast.iloc[-2] - slow.iloc[-2])
    gap_atr = abs(gap) / float(atr)
    direction = "BUY" if gap > 0 else "SELL" if gap < 0 else "NEUTRAL"
    cross = _cross_discovery(x, symbol, timeframe_seconds)
    recent_cross = bool(cross.get("candidate"))
    converging = abs(gap) < abs(previous_gap)
    if recent_cross and int(cross.get("cross_age_bars", 99)) == 0:
        state = "CROSS_CONFIRMED"
    elif recent_cross:
        state = "POST_CROSS_ALIGNED"
    elif direction != "NEUTRAL" and gap_atr <= 0.25 and converging:
        state = "NEAR_CROSS"
    elif direction != "NEUTRAL" and converging:
        state = "CONVERGING"
    elif direction != "NEUTRAL":
        state = "ALIGNED_NOT_CROSSING"
    else:
        state = "RANGE"
    proximity = max(0.0, 55.0 * (1.0 - min(gap_atr, 2.0) / 2.0))
    score = min(100.0, proximity + (20.0 if converging else 0.0) + (25.0 if recent_cross else 0.0))
    return {"state": state, "direction": direction, "score": round(score, 2),
            "ema50": float(fast.iloc[-1]), "ema100": float(slow.iloc[-1]),
            "gap": gap, "gap_atr": round(gap_atr, 4), "converging": converging,
            "cross_event_id": cross.get("cross_event_id") if recent_cross else None,
            "cross_timestamp": cross.get("cross_timestamp") if recent_cross else None,
            "cross_age_bars": cross.get("cross_age_bars") if recent_cross else None,
            "latest_closed_timestamp": int(x.timestamp.iloc[-1]),
            "role": "RANKING_ONLY_NOT_ENTRY_GATE"}
