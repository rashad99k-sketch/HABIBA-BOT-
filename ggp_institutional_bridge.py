"""GGP integration bridge for RORO institutional market analysis.

This layer is deliberately execution-free. It consumes GGP discovery sources,
performs closed-candle institutional analysis, and returns evidence to GGP's
existing single order-entry function.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, List, Tuple
import math
import time

import numpy as np
import pandas as pd

from roro_institutional import (
    ReversalEngine, ContinuationEngine, UnifiedEntryAuthority, DecisionState,
    StructuralStopLossEngine,
)
from roro_opportunity_pipeline import validate_closed_frame, classify_regime, confirmed_swings
from roro_confluence import (classify_liquidity, find_causal_order_block, LiquidityEvent,
                             compute_session_vwap)
from ggp_market_intelligence import (build_intelligence_decision, classify_price_pattern,
                                     build_support_resistance_zones, validate_order_block_zone)


REVERSAL = ReversalEngine()
CONTINUATION = ContinuationEngine()
AUTHORITY = UnifiedEntryAuthority()

TIMEFRAME_SECONDS = 900
# M15 cross events remain active for six hours (24 closed candles), giving the
# market time to form a controlled retest without chasing a stale signal.
CROSS_EVENT_MAX_AGE_BARS = 24

MACD_FAST = 9
MACD_SLOW = 26
MACD_SIGNAL = 12
MACD_CROSS_MAX_SEPARATION_BARS = 2
CROSS_ENTRY_MAX_AGE_BARS = CROSS_EVENT_MAX_AGE_BARS  # retain and revalidate a confirmed cross for 24 closed M15 candles


def _macd_confirmation_snapshot(closed: pd.DataFrame, side: str) -> Dict[str, Any]:
    """Describe MACD signal-cross location at/before the EMA9/VWAP event and current momentum.

    MACD is deliberately a soft quality input. A crossover after the EMA9/VWAP event is
    never used to rewrite the event's historical context (no look-ahead).
    """
    direction = str(side or "").upper()
    unavailable = {
        "status": "UNAVAILABLE", "entry_confirmed": True,
        "entry_gate": "SOFT_UNAVAILABLE_NO_MACD_BONUS",
        "reason": "macd_insufficient_or_invalid_closed_data",
        "role": "SOFT_LOCATION_MOMENTUM_AND_COUNTER_PRESSURE_GUARD",
        "direction": direction, "fast": MACD_FAST, "slow": MACD_SLOW, "signal": MACD_SIGNAL,
        "macd_cross_direction": None, "macd_cross_timestamp": None,
        "cross_zero_line_location": "UNKNOWN", "cross_location_fit": "NO_RECENT_CROSS",
        "cross_depth_atr": None, "cross_depth_vs_rolling_median": None,
        "cross_separation_bars": None, "macd_score": 0.0,
        "current_alignment": "UNKNOWN", "momentum_state": "UNAVAILABLE",
        "histogram_expanding_with_trade": False, "histogram_expanding_against_trade": False,
        "strong_counter_pressure": False,
    }
    if direction not in {"BUY", "SELL", "NEUTRAL"} or not isinstance(closed, pd.DataFrame) or len(closed) < 40:
        return unavailable
    required = {"timestamp", "high", "low", "close"}
    if not required.issubset(closed.columns):
        return unavailable
    try:
        close = pd.to_numeric(closed["close"], errors="coerce")
        high = pd.to_numeric(closed["high"], errors="coerce")
        low = pd.to_numeric(closed["low"], errors="coerce")
        if not (np.isfinite(close.to_numpy(dtype=float)).all()
                and np.isfinite(high.to_numpy(dtype=float)).all()
                and np.isfinite(low.to_numpy(dtype=float)).all()):
            return unavailable

        fast = close.ewm(span=MACD_FAST, adjust=False, min_periods=MACD_FAST).mean()
        slow = close.ewm(span=MACD_SLOW, adjust=False, min_periods=MACD_SLOW).mean()
        line = fast - slow
        signal_line = line.ewm(span=MACD_SIGNAL, adjust=False, min_periods=MACD_SIGNAL).mean()
        hist = line - signal_line
        valid = line.notna() & signal_line.notna() & hist.notna()
        valid_indices = np.flatnonzero(valid.to_numpy())
        if len(valid_indices) < 3:
            return unavailable

        latest = int(valid_indices[-1])
        prior = int(valid_indices[-2])
        prior2 = int(valid_indices[-3])
        line_now = float(line.iloc[latest])
        signal_now = float(signal_line.iloc[latest])
        hist_now = float(hist.iloc[latest])
        hist_prev = float(hist.iloc[prior])
        hist_prev2 = float(hist.iloc[prior2])
        if not all(np.isfinite(v) for v in (line_now, signal_now, hist_now, hist_prev, hist_prev2)):
            return unavailable

        expected_cross = "BULLISH" if direction == "BUY" else "BEARISH" if direction == "SELL" else None
        ema_cross_idx = None
        ema9_vwap_cross_timestamp = None
        ema9_vwap_cross_age = None
        if expected_cross:
            ema9_series = close.ewm(span=9, adjust=False, min_periods=9).mean()
            vwap_series = compute_session_vwap(closed, timeframe_seconds=TIMEFRAME_SECONDS)
            if vwap_series is not None and len(vwap_series) == len(closed):
                gap = ema9_series - pd.to_numeric(vwap_series, errors="coerce")
                first_cross = max(1, latest - CROSS_EVENT_MAX_AGE_BARS)
                for idx in range(latest, first_cross - 1, -1):
                    before, after = gap.iloc[idx - 1], gap.iloc[idx]
                    if not (np.isfinite(before) and np.isfinite(after)):
                        continue
                    candidate = "BULLISH" if before < 0 < after else "BEARISH" if before > 0 > after else None
                    if candidate != expected_cross:
                        continue
                    still_aligned = (gap.iloc[-1] >= 0) if candidate == "BULLISH" else (gap.iloc[-1] <= 0)
                    if still_aligned:
                        ema_cross_idx = idx
                        ema9_vwap_cross_timestamp = int(float(closed["timestamp"].iloc[idx]))
                        ema9_vwap_cross_age = latest - idx
                        break

        # Anchor the MACD question to the EMA9/VWAP cross candle. A later MACD
        # crossover cannot be used to claim that MACD was already aligned at entry.
        reference_idx = ema_cross_idx if ema_cross_idx is not None else latest
        first_macd_cross = max(1, reference_idx - CROSS_EVENT_MAX_AGE_BARS)
        macd_cross_idx = None
        macd_cross_direction = None
        for idx in range(reference_idx, first_macd_cross - 1, -1):
            before_value = line.iloc[idx - 1] - signal_line.iloc[idx - 1]
            after_value = line.iloc[idx] - signal_line.iloc[idx]
            if not (np.isfinite(before_value) and np.isfinite(after_value)):
                continue
            candidate = "BULLISH" if before_value <= 0 < after_value else "BEARISH" if before_value >= 0 > after_value else None
            if candidate:
                macd_cross_idx = idx
                macd_cross_direction = candidate
                break

        # ATR-normalize MACD depth so readings are comparable across symbols/prices.
        previous_close = close.shift(1)
        true_range = pd.concat([
            (high - low).rename("hl"),
            (high - previous_close).abs().rename("hc"),
            (low - previous_close).abs().rename("lc"),
        ], axis=1).max(axis=1)
        atr_series = true_range.rolling(14, min_periods=14).mean()
        depth_series = (line.abs() / atr_series.replace(0, np.nan)).replace([np.inf, -np.inf], np.nan)

        cross_line = float(line.iloc[macd_cross_idx]) if macd_cross_idx is not None else None
        cross_signal = float(signal_line.iloc[macd_cross_idx]) if macd_cross_idx is not None else None
        cross_hist = float(hist.iloc[macd_cross_idx]) if macd_cross_idx is not None else None
        cross_ts = int(float(closed["timestamp"].iloc[macd_cross_idx])) if macd_cross_idx is not None else None
        cross_age = reference_idx - macd_cross_idx if macd_cross_idx is not None else None
        cross_separation = cross_age if ema_cross_idx is not None else None
        cross_depth = None
        depth_multiple = None
        cross_zero_location = "UNKNOWN"
        cross_location_fit = "NO_RECENT_CROSS"
        if macd_cross_idx is not None and cross_line is not None:
            cross_zero_location = "BELOW_ZERO" if cross_line < 0 else "ABOVE_ZERO" if cross_line > 0 else "AT_ZERO"
            atr_at_cross = float(atr_series.iloc[macd_cross_idx]) if np.isfinite(atr_series.iloc[macd_cross_idx]) else None
            if atr_at_cross is not None and atr_at_cross > 0:
                cross_depth = abs(cross_line) / atr_at_cross
            history_start = max(0, macd_cross_idx - 48)
            prior_depths = depth_series.iloc[history_start:macd_cross_idx].dropna()
            if prior_depths.empty:
                prior_depths = depth_series.iloc[max(0, reference_idx - 48):reference_idx + 1].dropna()
            median_depth = float(prior_depths.median()) if not prior_depths.empty else None
            if cross_depth is not None and median_depth is not None and median_depth > 0:
                depth_multiple = cross_depth / median_depth
            if macd_cross_direction != expected_cross:
                cross_location_fit = "OPPOSITE_CROSS"
            elif direction == "BUY" and cross_zero_location == "BELOW_ZERO":
                cross_location_fit = "FAVORABLE_EARLY_CROSS"
            elif direction == "SELL" and cross_zero_location == "ABOVE_ZERO":
                cross_location_fit = "FAVORABLE_EARLY_CROSS"
            elif cross_zero_location == "AT_ZERO":
                cross_location_fit = "NEAR_ZERO_CROSS"
            else:
                cross_location_fit = "LATE_CROSS"

        if direction == "BUY":
            aligned = line_now > signal_now
            improving = hist_now > hist_prev
            expanding_with = hist_now > hist_prev > hist_prev2
            expanding_against = hist_now < hist_prev < hist_prev2
        elif direction == "SELL":
            aligned = line_now < signal_now
            improving = hist_now < hist_prev
            expanding_with = hist_now < hist_prev < hist_prev2
            expanding_against = hist_now > hist_prev > hist_prev2
        else:
            aligned = False
            improving = False
            expanding_with = False
            expanding_against = False

        if direction == "NEUTRAL":
            current_alignment = "UNKNOWN"
        elif abs(line_now - signal_now) <= 1e-12:
            current_alignment = "NEUTRAL"
        else:
            current_alignment = "WITH_TRADE" if aligned else "AGAINST_TRADE"

        if current_alignment == "AGAINST_TRADE" and expanding_against:
            momentum_state = "OPPOSING_EXPANDING"
        elif current_alignment == "AGAINST_TRADE":
            momentum_state = "OPPOSING_MOMENTUM"
        elif current_alignment == "WITH_TRADE" and expanding_with:
            momentum_state = "EXPANDING_WITH_TRADE"
        elif current_alignment == "WITH_TRADE" and improving:
            momentum_state = "RECOVERING_WITH_TRADE"
        elif current_alignment == "WITH_TRADE":
            momentum_state = "ALIGNED_BUT_FADING"
        else:
            momentum_state = "MIXED_OR_NEUTRAL"

        location_points = (
            35.0 if cross_location_fit == "FAVORABLE_EARLY_CROSS" else
            18.0 if cross_location_fit == "NEAR_ZERO_CROSS" else
            4.0 if cross_location_fit == "LATE_CROSS" else 0.0
        )
        depth_points = (
            20.0 * min(1.0, max(0.0, float(depth_multiple or 0.0)) / 2.0)
            if cross_location_fit == "FAVORABLE_EARLY_CROSS" else 0.0
        )
        recency_points = (
            15.0 * max(0.0, 1.0 - float(cross_age) / float(CROSS_EVENT_MAX_AGE_BARS))
            if cross_age is not None and macd_cross_direction == expected_cross else 0.0
        )
        alignment_points = 20.0 if current_alignment == "WITH_TRADE" else 0.0
        histogram_points = 10.0 if expanding_with else 5.0 if improving else 0.0
        macd_score = round(min(100.0, location_points + depth_points + recency_points
                               + alignment_points + histogram_points), 2)

        if current_alignment == "AGAINST_TRADE":
            status = "COUNTER"
        elif cross_location_fit == "FAVORABLE_EARLY_CROSS" and expanding_with:
            status = "FAVORABLE_EARLY_CROSS"
        elif current_alignment == "WITH_TRADE" and expanding_with:
            status = "ALIGNED_EXPANDING"
        elif current_alignment == "WITH_TRADE":
            status = "ALIGNED_SOFTENING"
        elif macd_cross_direction == expected_cross:
            status = "CROSS_WITHOUT_CURRENT_MOMENTUM"
        else:
            status = "MIXED"

        current_zero = "ABOVE_ZERO" if line_now > 0 else "BELOW_ZERO" if line_now < 0 else "AT_ZERO"
        histogram_delta = hist_now - hist_prev
        histogram_acceleration = (hist_now - hist_prev) - (hist_prev - hist_prev2)
        return {
            "status": status, "entry_confirmed": True,
            "entry_gate": "SOFT_CONFIRMED",
            "reason": "macd_signal_cross_location_and_closed_candle_momentum_assessed",
            "direction": direction, "macd_cross_direction": macd_cross_direction,
            "macd_cross_timestamp": cross_ts, "macd_cross_age_bars": cross_age,
            "ema9_vwap_cross_timestamp": ema9_vwap_cross_timestamp,
            "ema9_vwap_cross_age_bars": ema9_vwap_cross_age,
            "cross_separation_bars": cross_separation,
            "macd_line_at_cross": cross_line, "signal_line_at_cross": cross_signal,
            "histogram_at_cross": cross_hist, "cross_zero_line_location": cross_zero_location,
            "cross_location_fit": cross_location_fit,
            "cross_depth_atr": round(float(cross_depth), 6) if cross_depth is not None else None,
            "cross_depth_vs_rolling_median": round(float(depth_multiple), 4) if depth_multiple is not None else None,
            "macd_line": line_now, "signal_line": signal_now, "histogram": hist_now,
            "previous_histogram": hist_prev, "histogram_delta": histogram_delta,
            "histogram_acceleration": histogram_acceleration,
            "histogram_improving": bool(improving),
            "histogram_expanding_with_trade": bool(expanding_with),
            "histogram_expanding_against_trade": bool(expanding_against),
            "zero_line": current_zero, "current_zero_line_location": current_zero,
            "current_alignment": current_alignment, "momentum_state": momentum_state,
            "macd_score": macd_score, "score_role": "CANDIDATE_QUALITY_WEIGHT_NOT_WIN_PROBABILITY",
            "role": "SOFT_LOCATION_MOMENTUM_AND_COUNTER_PRESSURE_GUARD",
            "fast": MACD_FAST, "slow": MACD_SLOW, "signal": MACD_SIGNAL,
            "strong_counter_pressure": False,
        }
    except (TypeError, ValueError, IndexError, OverflowError, ZeroDivisionError, KeyError):
        return unavailable


def _apply_macd_entry_policy(macd: Dict[str, Any], side: str, dmi: Dict[str, Any]) -> Dict[str, Any]:
    """Make MACD a soft score; block only confirmed MACD + DI adverse expansion."""
    snapshot = dict(macd) if isinstance(macd, dict) else {}
    direction = str(side or "").upper()

    def finite(value: Any) -> Optional[float]:
        try:
            number = float(value)
            return number if np.isfinite(number) else None
        except (TypeError, ValueError, OverflowError):
            return None

    plus = finite((dmi or {}).get("di_plus"))
    minus = finite((dmi or {}).get("di_minus"))
    adx = finite((dmi or {}).get("adx"))
    adx_slope = finite((dmi or {}).get("adx_slope"))
    di_spread = abs(plus - minus) if plus is not None and minus is not None else None
    di_opposed = (
        (direction == "BUY" and minus is not None and plus is not None and minus > plus)
        or (direction == "SELL" and plus is not None and minus is not None and plus > minus)
    )
    strong_counter = bool(
        snapshot.get("current_alignment") == "AGAINST_TRADE"
        and snapshot.get("histogram_expanding_against_trade") is True
        and di_opposed and di_spread is not None and di_spread >= 3.0
        and adx is not None and adx >= 18.0
        and adx_slope is not None and adx_slope > 0.0
    )
    unavailable = str(snapshot.get("status") or "").upper() == "UNAVAILABLE"
    expected_cross = "BULLISH" if direction == "BUY" else "BEARISH"
    expected_zero_location = "BELOW_ZERO" if direction == "BUY" else "ABOVE_ZERO"
    # Direction and zero-line location are mandatory, not merely a score bonus:
    # BUY requires a bullish MACD/Signal cross below zero; SELL requires a
    # bearish MACD/Signal cross above zero. No recent/usable cross fails closed.
    early_cross_qualified = bool(
        not unavailable
        and snapshot.get("macd_cross_direction") == expected_cross
        and snapshot.get("cross_zero_line_location") == expected_zero_location
        and snapshot.get("cross_location_fit") == "FAVORABLE_EARLY_CROSS"
    )
    late_cross = bool(
        not unavailable
        and snapshot.get("macd_cross_direction") == expected_cross
        and snapshot.get("cross_location_fit") == "LATE_CROSS"
    )
    macd_location_blocked = not early_cross_qualified
    entry_blocked = bool(strong_counter or macd_location_blocked)
    snapshot.update({
        "strong_counter_pressure": strong_counter,
        "early_cross_qualified": early_cross_qualified,
        "macd_location_blocked": macd_location_blocked,
        "late_macd_cross": late_cross,
        "entry_blocked": entry_blocked,
        "di_alignment": "AGAINST_TRADE" if di_opposed else
                        "WITH_TRADE" if plus is not None and minus is not None and
                        ((plus > minus) if direction == "BUY" else (minus > plus)) else "UNKNOWN",
        "di_spread": round(float(di_spread), 4) if di_spread is not None else None,
        "adx_at_assessment": adx, "adx_slope_at_assessment": adx_slope,
        "entry_confirmed": not entry_blocked,
        "entry_gate": "BLOCKED_MACD_DI_CONFIRMED_OPPOSITION" if strong_counter else
                      "BLOCKED_MACD_LOCATION_UNAVAILABLE" if unavailable else
                      "BLOCKED_MACD_LATE_CROSS" if late_cross else
                      "BLOCKED_MACD_EARLY_CROSS_REQUIRED" if macd_location_blocked else
                      "SOFT_PASS_EARLY_CROSS_CONFIRMED",
        "entry_gate_reason": "macd_and_di_confirmed_strong_opposing_momentum" if strong_counter else
                             "macd_cross_data_unavailable_entry_blocked" if unavailable else
                             "buy_requires_bullish_macd_signal_cross_below_zero" if direction == "BUY" and macd_location_blocked else
                             "sell_requires_bearish_macd_signal_cross_above_zero" if direction == "SELL" and macd_location_blocked else
                             "directional_macd_signal_cross_at_favorable_zero_line_location_confirmed",
        "role": "MANDATORY_EARLY_MACD_CROSS_LOCATION_PLUS_PULLBACK_MOMENTUM_EVIDENCE",
    })
    if strong_counter:
        snapshot["status"] = "STRONG_COUNTER"
    elif unavailable:
        snapshot["status"] = "MACD_UNAVAILABLE_BLOCKED"
    elif late_cross:
        snapshot["status"] = "LATE_CROSS_BLOCKED"
    elif macd_location_blocked:
        snapshot["status"] = "MACD_EARLY_CROSS_REQUIRED"
    elif snapshot.get("status") == "COUNTER":
        snapshot["status"] = "COUNTER_SOFT"
    return snapshot



def canonical_symbol(symbol: Any) -> str:
    """Return a stable base-quote key; keep the exchange symbol separately."""
    s = str(symbol or "").strip().upper().replace(" ", "")
    if not s:
        return ""
    s = s.split(":", 1)[0].replace("-PERP", "").replace("_PERP", "")
    s = s.replace("/", "").replace("-", "")
    if s.endswith("USDT"):
        s = s[:-4]
    return s


def exchange_symbol(symbol: Any) -> str:
    """Normalize a USDT perpetual to CCXT's unified `BASE/USDT:USDT` format."""
    raw = str(symbol or "").strip().upper().replace(" ", "")
    if not raw:
        return ""
    if "/" in raw:
        base, quote_part = raw.split("/", 1)
        quote = quote_part.split(":", 1)[0]
        suffix = quote_part.split(":", 1)[1] if ":" in quote_part else None
        if suffix:
            return f"{base}/{quote}:{suffix}"
        return f"{base}/{quote}:USDT" if quote == "USDT" else f"{base}/{quote}"
    raw = raw.replace("-PERP", "").replace("_PERP", "")
    if raw.endswith(":USDT"):
        raw = raw[:-5]
    if raw.endswith("USDT"):
        base = raw[:-4]
    else:
        base = raw
    return f"{base}/USDT:USDT" if base else ""


def cross_event_id(symbol: Any, direction: Any, candle_timestamp: Any) -> Optional[str]:
    """Return a stable identity for one EMA9/VWAP cross candle."""
    key = canonical_symbol(symbol)
    cross_direction = str(direction or "").upper()
    try:
        timestamp = int(candle_timestamp)
    except (TypeError, ValueError, OverflowError):
        timestamp = 0
    if not key or cross_direction not in {"BULLISH", "BEARISH"} or timestamp <= 0:
        return None
    return f"EMA9VWAP:{key}:{cross_direction}:{timestamp}"


def _frame(df: Any) -> pd.DataFrame:
    if not isinstance(df, pd.DataFrame):
        return pd.DataFrame()
    x = df.copy()
    if "timestamp" not in x.columns:
        return pd.DataFrame()
    required = ["timestamp", "open", "high", "low", "close", "volume"]
    if not all(c in x.columns for c in required):
        return pd.DataFrame()
    for col in required:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    return x[required].dropna().sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)


def _indicator_snapshot(closed: pd.DataFrame, *, now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Closed-candle EMA9/Session-VWAP event snapshot; never reads an open bar."""
    if closed is None or len(closed) < 55:
        return {"quality": "DATA_UNAVAILABLE", "source": "CLOSED_CANDLE_FRAME",
                "missing": ["insufficient_closed_candles"]}
    close = pd.to_numeric(closed["close"], errors="coerce")
    ema9 = close.ewm(span=9, adjust=False, min_periods=9).mean()
    ema50 = close.ewm(span=50, adjust=False, min_periods=50).mean()
    vwap = compute_session_vwap(closed, timeframe_seconds=TIMEFRAME_SECONDS, now_ms=now_ms)
    if vwap is None or len(vwap) != len(closed):
        return {"quality": "DATA_UNAVAILABLE", "source": "CANONICAL_SESSION_VWAP",
                "missing": ["invalid_or_truncated_session_vwap"]}
    delta = close.diff()
    gains = delta.clip(lower=0).rolling(14, min_periods=14).mean()
    losses = (-delta.clip(upper=0)).rolling(14, min_periods=14).mean()
    rsi = 100.0 - (100.0 / (1.0 + gains / losses.replace(0, np.nan)))
    atr_value = _atr(closed)
    price = float(close.iloc[-1])
    ema_value = float(ema9.iloc[-1]) if np.isfinite(ema9.iloc[-1]) else None
    ema50_value = float(ema50.iloc[-1]) if np.isfinite(ema50.iloc[-1]) else None
    vwap_value = float(vwap.iloc[-1]) if np.isfinite(vwap.iloc[-1]) else None
    rsi_value = float(rsi.iloc[-1]) if np.isfinite(rsi.iloc[-1]) else None
    slope = None
    if len(ema9) >= 3 and np.isfinite(atr_value) and atr_value > 0:
        slope = float((ema9.iloc[-1] - ema9.iloc[-3]) / atr_value)
    volume_base = float(closed["volume"].iloc[-21:-1].mean()) if len(closed) >= 21 else None
    volume_ratio = float(closed["volume"].iloc[-1] / volume_base) if volume_base and volume_base > 0 else None
    latest_ts = int(float(closed["timestamp"].iloc[-1]))
    now_value = int(now_ms if now_ms is not None else time.time() * 1000)
    age_seconds = max(0.0, (now_value - latest_ts) / 1000.0)
    quality = "FRESH" if age_seconds <= 2 * TIMEFRAME_SECONDS else "STALE_DATA"
    gaps = (ema9 - vwap).astype(float)
    cross_direction = None
    cross_index = None
    # The cross is a lifecycle event, not a one- or two-candle pulse. Retain the
    # newest closed-candle crossover for 24 M15 bars while its direction remains
    # intact. A later opposite crossover supersedes it and becomes a new event.
    first_cross_idx = max(1, len(closed) - CROSS_EVENT_MAX_AGE_BARS)
    for idx in range(len(closed) - 1, first_cross_idx - 1, -1):
        before, after = gaps.iloc[idx - 1], gaps.iloc[idx]
        if not (np.isfinite(before) and np.isfinite(after)):
            continue
        candidate = "BULLISH" if before < 0 < after else "BEARISH" if before > 0 > after else None
        if candidate is None:
            continue
        latest_gap = gaps.iloc[-1]
        still_aligned = (latest_gap >= 0) if candidate == "BULLISH" else (latest_gap <= 0)
        if still_aligned:
            cross_direction, cross_index = candidate, idx
            break
    current_gap = float(gaps.iloc[-1]) if np.isfinite(gaps.iloc[-1]) else None
    previous_gap = float(gaps.iloc[-2]) if len(gaps) >= 2 and np.isfinite(gaps.iloc[-2]) else None
    approaching = bool(
        current_gap is not None and previous_gap is not None and np.isfinite(atr_value) and atr_value > 0
        and abs(current_gap) < 0.25 * atr_value and abs(current_gap) < abs(previous_gap)
    )
    dmi = _dmi_components(closed)
    cross_ts = int(float(closed["timestamp"].iloc[cross_index])) if cross_index is not None else None
    macd_side = "BUY" if cross_direction == "BULLISH" else "SELL" if cross_direction == "BEARISH" else "BUY"
    macd_snapshot = _apply_macd_entry_policy(
        _macd_confirmation_snapshot(closed, macd_side), macd_side, dmi
    )
    cross_age_bars = (len(closed) - 1 - cross_index) if cross_index is not None else None
    cross_age_seconds = (cross_age_bars or 0) * TIMEFRAME_SECONDS if cross_index is not None else None
    return {
        "ema9": ema_value, "ema50": ema50_value, "vwap": vwap_value, "rsi": rsi_value,
        "atr": float(atr_value) if np.isfinite(atr_value) else None,
        "ema9_slope_atr": slope,
        "vwap_position": ("ABOVE" if price > vwap_value else "BELOW" if price < vwap_value else "AT_VWAP") if vwap_value is not None else "UNKNOWN",
        "price_vwap_distance_atr": (abs(price - vwap_value) / atr_value) if vwap_value is not None and np.isfinite(atr_value) and atr_value > 0 else None,
        "volume_ratio": volume_ratio, "latest_closed_timestamp": latest_ts,
        "data_age_seconds": round(age_seconds, 3), "quality": quality,
        "source": "CLOSED_CANDLE_FRAME", "vwap_source": "roro_confluence.compute_session_vwap",
        "timeframe_seconds": TIMEFRAME_SECONDS,
        "cross_status": "CONFIRMED" if cross_direction else "APPROACHING" if approaching else "NONE",
        "cross_direction": cross_direction,
        "cross_candle_timestamp": cross_ts,
        "cross_age_bars": cross_age_bars,
        "cross_age_seconds": cross_age_seconds,
        "cross_max_age_bars": CROSS_EVENT_MAX_AGE_BARS,
        "macd": macd_snapshot,
        "cross_entry_max_age_bars": CROSS_ENTRY_MAX_AGE_BARS,
        "cross_distance": abs(current_gap) if current_gap is not None else None,
        "adx": dmi.get("adx"), "di_plus": dmi.get("di_plus"), "di_minus": dmi.get("di_minus"),
        "adx_slope": dmi.get("adx_slope"),
    }


def evaluate_cross_retest(
    frame: pd.DataFrame,
    side: str,
    cross_candle_timestamp: Any,
    *,
    context: Optional[Dict[str, Any]] = None,
    now_ms: Optional[int] = None,
    max_age_bars: int = CROSS_EVENT_MAX_AGE_BARS,
) -> Dict[str, Any]:
    """Find a post-cross retest/pullback and require a later closed-candle trigger.

    Retest candidates include EMA9, canonical Session VWAP, EMA20, and validated
    directional OB/FVG/confirmed-SR zones which existed before the retest candle.
    The cross candle itself can never count as its own retest.
    """
    direction = str(side or "").upper()
    result = {
        "status": "NOT_FOUND", "decision_state": "WAITING_FOR_RETEST",
        "reason": "post_cross_retest_not_seen", "retest_type": None,
        "retest_timestamp": None, "retest_level": None,
        "retest_distance_atr": None, "retest_quality_score": 0.0,
        "confirmation_timestamp": None, "structural_extreme": None,
        "retest_zone_low": None, "retest_zone_high": None,
        "age_bars": None, "confirmation_body_ratio": None,
    }
    if direction not in {"BUY", "SELL"}:
        result.update({"status": "INVALID", "reason": "invalid_side"})
        return result
    try:
        cross_ts = int(cross_candle_timestamp)
    except (TypeError, ValueError, OverflowError):
        cross_ts = 0
    if cross_ts <= 0:
        result.update({"status": "INVALID", "reason": "cross_timestamp_missing"})
        return result

    effective_now = int(now_ms if now_ms is not None else time.time() * 1000)
    x = validate_closed_frame(_frame(frame), now_ms=effective_now, timeframe_s=TIMEFRAME_SECONDS)
    if len(x) < 55:
        result.update({"status": "WAITING_DATA", "decision_state": "WAITING_FOR_CONFIRMATION",
                       "reason": "insufficient_closed_candles_for_retest"})
        return result
    matches = np.flatnonzero(pd.to_numeric(x["timestamp"], errors="coerce").to_numpy(dtype=np.int64) == cross_ts)
    if len(matches) == 0:
        result.update({"status": "EXPIRED", "decision_state": "EXPIRED",
                       "reason": "cross_candle_not_in_authoritative_frame"})
        return result
    cross_idx = int(matches[-1])
    age_bars = len(x) - 1 - cross_idx
    result["age_bars"] = age_bars
    if age_bars > max(1, int(max_age_bars)):
        result.update({"status": "EXPIRED", "decision_state": "EXPIRED",
                       "reason": "cross_event_expired_after_maximum_closed_bars"})
        return result
    if age_bars < 2:
        result.update({"status": "WAITING_FOR_RETEST", "reason": "waiting_for_post_cross_candles"})
        return result

    close = pd.to_numeric(x["close"], errors="coerce")
    ema9 = close.ewm(span=9, adjust=False, min_periods=9).mean()
    ema20 = close.ewm(span=20, adjust=False, min_periods=20).mean()
    vwap = compute_session_vwap(x, timeframe_seconds=TIMEFRAME_SECONDS, now_ms=effective_now)
    if vwap is None or len(vwap) != len(x) or not np.isfinite(pd.to_numeric(vwap, errors="coerce").to_numpy(dtype=float)).all():
        result.update({"status": "WAITING_DATA", "decision_state": "WAITING_FOR_CONFIRMATION",
                       "reason": "canonical_session_vwap_unavailable_for_retest"})
        return result

    previous = x.close.shift(1)
    true_range = pd.concat([
        (x.high - x.low).rename("hl"),
        (x.high - previous).abs().rename("hc"),
        (x.low - previous).abs().rename("lc"),
    ], axis=1).max(axis=1)
    atr_series = true_range.rolling(14, min_periods=14).mean()
    # The retest must return to the original EMA9/VWAP cross-price zone.
    # This prevents a technically valid but materially delayed/far-away pullback.
    cross_atr = float(atr_series.iloc[cross_idx]) if np.isfinite(atr_series.iloc[cross_idx]) else float("nan")
    cross_ema9 = float(ema9.iloc[cross_idx]) if np.isfinite(ema9.iloc[cross_idx]) else float("nan")
    cross_vwap = float(vwap.iloc[cross_idx]) if np.isfinite(vwap.iloc[cross_idx]) else float("nan")
    if not all(np.isfinite(v) and v > 0 for v in (cross_atr, cross_ema9, cross_vwap)):
        result.update({"status": "WAITING_DATA", "decision_state": "WAITING_FOR_CONFIRMATION",
                       "reason": "cross_zone_anchor_unavailable"})
        return result
    cross_zone_low = min(cross_ema9, cross_vwap) - 0.25 * cross_atr
    cross_zone_high = max(cross_ema9, cross_vwap) + 0.25 * cross_atr
    result.update({"cross_zone_low": cross_zone_low, "cross_zone_high": cross_zone_high,
                   "cross_zone_mid": (cross_zone_low + cross_zone_high) / 2.0})
    ctx = context if isinstance(context, dict) else {}
    ob = ctx.get("order_block") if isinstance(ctx.get("order_block"), dict) else None
    fvg = ctx.get("fvg") if isinstance(ctx.get("fvg"), dict) else None
    sr = ctx.get("support_resistance") if isinstance(ctx.get("support_resistance"), dict) else {}
    zone_candidates: List[Dict[str, Any]] = []

    if ob and ob.get("valid") is True and str(ob.get("status") or "").upper() not in {"MITIGATED", "INVALIDATED", "CANCELLED"}:
        try:
            available = int(ob.get("impulse_timestamp") or ob.get("timestamp") or 0)
            low, high = float(ob.get("low")), float(ob.get("high"))
            if available > 0 and 0 < low < high:
                zone_candidates.append({"type": "ORDER_BLOCK", "low": low, "high": high,
                                        "available_timestamp": available, "base_score": 96.0})
        except (TypeError, ValueError, OverflowError):
            pass
    expected_fvg = "BULLISH" if direction == "BUY" else "BEARISH"
    if (fvg and str(fvg.get("direction") or "").upper() == expected_fvg
            and str(fvg.get("status") or "").upper() in {"UNFILLED", "PARTIALLY_FILLED"}):
        try:
            available = int(fvg.get("timestamp") or 0)
            low, high = float(fvg.get("lower")), float(fvg.get("upper"))
            if available > 0 and 0 < low < high:
                zone_candidates.append({"type": "FVG", "low": low, "high": high,
                                        "available_timestamp": available, "base_score": 94.0})
        except (TypeError, ValueError, OverflowError):
            pass
    sr_key = "supports" if direction == "BUY" else "resistances"
    for zone in sr.get(sr_key, []) if isinstance(sr.get(sr_key), list) else []:
        if not isinstance(zone, dict) or str(zone.get("status") or "").upper() != "CONFIRMED":
            continue
        try:
            available = int(zone.get("confirmed_at_timestamp") or 0)
            low, high = float(zone.get("low")), float(zone.get("high"))
            if available > 0 and 0 < low < high:
                zone_candidates.append({"type": "CONFIRMED_SUPPORT" if direction == "BUY" else "CONFIRMED_RESISTANCE",
                                        "low": low, "high": high, "available_timestamp": available,
                                        "base_score": 90.0})
        except (TypeError, ValueError, OverflowError):
            continue

    retests: List[Dict[str, Any]] = []
    # Exclude the final candle: it is reserved as a distinct post-retest trigger.
    for idx in range(cross_idx + 1, len(x) - 1):
        atr_value = float(atr_series.iloc[idx]) if np.isfinite(atr_series.iloc[idx]) else float("nan")
        if not np.isfinite(atr_value) or atr_value <= 0:
            continue
        candle = x.iloc[idx]
        candle_low, candle_high = float(candle.low), float(candle.high)
        # Allow a small ATR buffer around the original cross zone, not a remote EMA20/OB touch.
        if candle_high < cross_zone_low - 0.15 * atr_value or candle_low > cross_zone_high + 0.15 * atr_value:
            continue
        candle_open, candle_close = float(candle.open), float(candle.close)
        candle_range = max(candle_high - candle_low, 1e-12)
        lower_wick = max(0.0, min(candle_open, candle_close) - candle_low)
        upper_wick = max(0.0, candle_high - max(candle_open, candle_close))
        wick_ratio = (lower_wick if direction == "BUY" else upper_wick) / candle_range
        bullish_rejection = direction == "BUY" and candle_close > candle_open
        bearish_rejection = direction == "SELL" and candle_close < candle_open
        directional_rejection = bullish_rejection or bearish_rejection or wick_ratio >= 0.22
        levels: List[Dict[str, Any]] = []
        for name, series, base_score in (
            ("EMA9_RETEST", ema9, 88.0),
            ("SESSION_VWAP_RETEST", vwap, 92.0),
            ("EMA20_PULLBACK", ema20, 78.0),
        ):
            try:
                level = float(series.iloc[idx])
            except (TypeError, ValueError, IndexError):
                continue
            if np.isfinite(level) and level > 0:
                levels.append({"type": name, "low": level, "high": level,
                               "level": level, "base_score": base_score,
                               "available_timestamp": 0})
        candle_ts = int(candle.timestamp)
        for zone in zone_candidates:
            # A zone discovered after this candle is look-ahead and cannot validate its retest.
            if zone["available_timestamp"] < candle_ts:
                levels.append({**zone, "level": (zone["low"] + zone["high"]) / 2.0})

        for level_data in levels:
            low_level = float(level_data["low"])
            high_level = float(level_data["high"])
            level_mid = float(level_data["level"])
            if direction == "BUY":
                touched = candle_low <= high_level + 0.18 * atr_value and candle_high >= low_level - 0.12 * atr_value
                recovered = candle_close >= level_mid - 0.05 * atr_value
                distance = max(low_level - candle_low, 0.0, candle_low - high_level) / atr_value
                not_broken = candle_close >= low_level - 0.30 * atr_value
            else:
                touched = candle_high >= low_level - 0.18 * atr_value and candle_low <= high_level + 0.12 * atr_value
                recovered = candle_close <= level_mid + 0.05 * atr_value
                distance = max(low_level - candle_high, 0.0, candle_high - high_level) / atr_value
                not_broken = candle_close <= high_level + 0.30 * atr_value
            if not (touched and recovered and not_broken and directional_rejection):
                continue
            base_score = float(level_data["base_score"])
            proximity_score = max(0.0, 1.0 - min(1.0, distance / 0.75)) * 6.0
            wick_score = min(1.0, wick_ratio / 0.45) * 8.0
            volume_base = float(x.volume.iloc[max(0, idx - 20):idx].mean()) if idx > 0 else 0.0
            volume_ratio = float(candle.volume) / volume_base if volume_base > 0 else 0.0
            volume_score = min(1.0, max(0.0, volume_ratio) / 1.5) * 4.0
            quality_score = round(min(100.0, base_score + proximity_score + wick_score + volume_score), 2)
            structural_extreme = candle_low if direction == "BUY" else candle_high
            if direction == "BUY" and level_data.get("type") in {"ORDER_BLOCK", "FVG", "CONFIRMED_SUPPORT"}:
                structural_extreme = min(structural_extreme, float(level_data["low"]))
            elif direction == "SELL" and level_data.get("type") in {"ORDER_BLOCK", "FVG", "CONFIRMED_RESISTANCE"}:
                structural_extreme = max(structural_extreme, float(level_data["high"]))
            retests.append({
                "type": level_data["type"], "timestamp": candle_ts, "index": idx,
                "level": level_mid, "zone_low": low_level, "zone_high": high_level,
                "distance_atr": round(float(distance), 4), "wick_ratio": round(float(wick_ratio), 4),
                "volume_ratio": round(float(volume_ratio), 3), "quality_score": quality_score,
                "candle_high": candle_high, "candle_low": candle_low,
                "structural_extreme": structural_extreme,
            })

    if not retests:
        result.update({"status": "NOT_FOUND", "decision_state": "WAITING_FOR_RETEST",
                       "reason": "waiting_for_ema9_vwap_or_institutional_zone_retest"})
        return result
    # Prefer the latest valid retest; quality breaks ties when multiple zones were touched
    # by the same candle. This prevents an old pullback from authorizing a late chase.
    retests.sort(key=lambda row: (int(row["index"]), float(row["quality_score"])), reverse=True)
    retest = retests[0]
    latest = x.iloc[-1]
    trigger_range = max(float(latest.high) - float(latest.low), 1e-12)
    trigger_body_ratio = abs(float(latest.close) - float(latest.open)) / trigger_range
    if direction == "BUY":
        trigger = (
            float(latest.close) > float(latest.open)
            and float(latest.close) > float(retest["candle_high"])
            and float(latest.close) > float(ema9.iloc[-1])
            and float(latest.close) > float(vwap.iloc[-1])
        )
    else:
        trigger = (
            float(latest.close) < float(latest.open)
            and float(latest.close) < float(retest["candle_low"])
            and float(latest.close) < float(ema9.iloc[-1])
            and float(latest.close) < float(vwap.iloc[-1])
        )
    age_since_retest = len(x) - 1 - int(retest["index"])
    result.update({
        "retest_type": retest["type"], "retest_timestamp": retest["timestamp"],
        "retest_level": retest["level"], "retest_zone_low": retest["zone_low"],
        "retest_zone_high": retest["zone_high"],
        "retest_distance_atr": retest["distance_atr"], "retest_wick_ratio": retest["wick_ratio"],
        "retest_volume_ratio": retest["volume_ratio"],
        "retest_quality_score": retest["quality_score"],
        "structural_extreme": retest["structural_extreme"],
        "confirmation_timestamp": int(latest.timestamp) if trigger else None,
        "confirmation_body_ratio": round(float(trigger_body_ratio), 4),
        "bars_since_retest": age_since_retest,
    })
    if trigger:
        result.update({"status": "CONFIRMED", "decision_state": "ENTRY_READY",
                       "reason": "post_cross_retest_and_later_directional_close_confirmed"})
    else:
        result.update({"status": "PENDING_TRIGGER", "decision_state": "WAITING_FOR_CONFIRMATION",
                       "reason": "retest_seen_waiting_for_later_directional_close"})
    return result


def validate_cross_retest_event(
    symbol: str,
    side: str,
    frame: pd.DataFrame,
    context: Dict[str, Any],
    *,
    now_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Final execution-boundary validation for a persisted cross/retest event.

    It confirms the original cross identity is still the newest directional event,
    then replays the retest plus a later closed-candle trigger from the same frame.
    It does not place orders or replace the separate position/risk/protection gates.
    """
    ctx = context if isinstance(context, dict) else {}
    direction = str(side or "").upper()
    expected_event_id = str(ctx.get("cross_event_id") or ctx.get("event_id") or "").strip()
    result: Dict[str, Any] = {
        "ready": False, "reason": "cross_retest_context_missing",
        "durable_event_id": expected_event_id,
        "cross_event_id": expected_event_id,
        "frame_source": "CLOSED_CANDLE_FRAME",
    }
    if direction not in {"BUY", "SELL"} or not expected_event_id:
        result["reason"] = "cross_retest_identity_or_side_missing"
        return result
    effective_now = int(now_ms if now_ms is not None else time.time() * 1000)
    closed = validate_closed_frame(_frame(frame), now_ms=effective_now, timeframe_s=TIMEFRAME_SECONDS)
    if len(closed) < 55:
        result["reason"] = "cross_retest_insufficient_closed_candles"
        return result
    snapshot = _indicator_snapshot(closed, now_ms=effective_now)
    if str(snapshot.get("quality") or "").upper() != "FRESH":
        result.update({"reason": "cross_retest_market_data_stale", "indicator_snapshot": snapshot})
        return result
    expected_direction = "BULLISH" if direction == "BUY" else "BEARISH"
    actual_direction = str(snapshot.get("cross_direction") or "").upper()
    actual_ts = snapshot.get("cross_candle_timestamp")
    actual_event_id = (
        cross_event_id(symbol, actual_direction, actual_ts)
        if str(snapshot.get("cross_status") or "").upper() == "CONFIRMED" else None
    )
    if actual_direction != expected_direction or actual_event_id != expected_event_id:
        result.update({
            "reason": "persisted_cross_was_superseded_or_expired",
            "current_cross_event_id": actual_event_id,
            "cross_direction": actual_direction,
            "cross_candle_timestamp": actual_ts,
            "indicator_snapshot": snapshot,
        })
        return result
    if int(snapshot.get("cross_age_bars") or 0) > CROSS_ENTRY_MAX_AGE_BARS:
        result.update({"reason": "entry_window_expired_after_four_closed_candles",
                       "indicator_snapshot": snapshot})
        return result

    dmi = _dmi_components(closed)
    adx_value = dmi.get("adx")
    macd = _apply_macd_entry_policy(
        _macd_confirmation_snapshot(closed, direction), direction, dmi
    )
    retest = evaluate_cross_retest(
        closed, direction, actual_ts, context=ctx, now_ms=effective_now,
        max_age_bars=CROSS_ENTRY_MAX_AGE_BARS,
    )
    result.update({
        "cross_event_id": actual_event_id, "durable_event_id": actual_event_id,
        "cross_status": "CONFIRMED", "cross_direction": actual_direction,
        # The execution boundary consumes ema9_cross as its canonical directional
        # token. Keep this alias sourced from the same validated closed-candle event.
        "ema9_cross": actual_direction,
        "cross_candle_timestamp": actual_ts,
        # Compatibility alias consumed by ggpbot.execute_entry final authorization.
        # Keep it sourced from the same authoritative closed-candle event timestamp.
        "ema9_cross_timestamp": actual_ts,
        "cross_age_bars": snapshot.get("cross_age_bars"),
        "cross_age_seconds": snapshot.get("cross_age_seconds"),
        "ema9": snapshot.get("ema9"), "ema50": snapshot.get("ema50"),
        "vwap": snapshot.get("vwap"), "latest_closed_timestamp": snapshot.get("latest_closed_timestamp"),
        "adx": adx_value, "di_plus": dmi.get("di_plus"), "di_minus": dmi.get("di_minus"),
        "macd": macd, "macd_score": macd.get("macd_score"),
        "retest_status": retest.get("status"),
        "retest_type": retest.get("retest_type"),
        "retest_timestamp": retest.get("retest_timestamp"),
        "retest_level": retest.get("retest_level"),
        "retest_quality_score": retest.get("retest_quality_score"),
        "confirmation_timestamp": retest.get("confirmation_timestamp"),
        "indicator_snapshot": snapshot, "macd": macd,
    })
    if adx_value is None or float(adx_value) < 18.0:
        result["reason"] = f"BASE_ADX_BELOW_18:{adx_value if adx_value is not None else 'UNKNOWN'}"
        return result
    if not macd.get("entry_confirmed", False):
        result["reason"] = (
            "MACD_DI_CONFIRMED_STRONG_OPPOSING_MOMENTUM" if macd.get("strong_counter_pressure") else
            "MACD_LATE_CROSS_LOCATION" if macd.get("late_macd_cross") else
            "MACD_EARLY_CROSS_LOCATION_REQUIRED"
        )
        return result
    if (retest.get("status") != "CONFIRMED"
            or not retest.get("retest_timestamp")
            or not retest.get("confirmation_timestamp")
            or int(retest["retest_timestamp"]) <= int(actual_ts)
            or int(retest["confirmation_timestamp"]) <= int(retest["retest_timestamp"])):
        result["reason"] = str(retest.get("reason") or "post_cross_retest_and_confirmation_not_valid")
        return result
    result.update({
        "ready": True,
        "reason": "persisted_cross_identity_retest_and_later_closed_trigger_verified",
        "signal_candle_id": f"{expected_direction}:{int(actual_ts)}",
    })
    return result


def _atr(df: pd.DataFrame, period: int = 14) -> float:
    if len(df) < period + 1:
        return float("nan")
    prev = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - prev).abs(), (df.low - prev).abs()], axis=1).max(axis=1)
    value = tr.rolling(period, min_periods=period).mean().iloc[-1]
    return float(value) if pd.notna(value) and np.isfinite(value) and value > 0 else float("nan")


def _dmi_components(df: pd.DataFrame, period: int = 14) -> Dict[str, Optional[float]]:
    """Return GGP-canonical Wilder/RMA ADX and DI values from closed candles.

    This deliberately mirrors ``ggpbot.compute_adx`` and ``get_di_components``
    so the discovery ADX>=18 gate and the final execution ADX>=18 gate cannot
    disagree because they seeded the same indicator differently.
    """
    empty = {"adx": None, "di_plus": None, "di_minus": None, "adx_slope": None}
    if (not isinstance(df, pd.DataFrame) or not isinstance(period, int) or period < 2
            or len(df) < period * 2 or not {"high", "low", "close"}.issubset(df.columns)):
        return empty
    try:
        high = pd.to_numeric(df["high"], errors="coerce")
        low = pd.to_numeric(df["low"], errors="coerce")
        close = pd.to_numeric(df["close"], errors="coerce")
        if not (np.isfinite(high.to_numpy()).all() and np.isfinite(low.to_numpy()).all()
                and np.isfinite(close.to_numpy()).all()):
            return empty
        if bool((high < low).any() or (close > high).any() or (close < low).any()):
            return empty
        tr = pd.concat([
            (high - low).rename("hl"),
            (high - close.shift(1)).abs().rename("hc"),
            (low - close.shift(1)).abs().rename("lc"),
        ], axis=1).max(axis=1)
        rma = lambda values: values.ewm(alpha=1.0 / period, adjust=False).mean()
        atr = rma(tr) + 1e-9
        up_move = high.diff()
        down_move = -low.diff()
        plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=df.index)
        minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=df.index)
        plus_di = 100.0 * rma(plus_dm) / (atr + 1e-9)
        minus_di = 100.0 * rma(minus_dm) / (atr + 1e-9)
        dx = (abs(plus_di - minus_di) / (plus_di + minus_di + 1e-9)) * 100.0
        adx_series = rma(dx).bfill().ffill().fillna(0.0).clip(0.0, 100.0)
        adx_current = float(adx_series.iloc[-1])
        adx_previous = float(adx_series.iloc[-2]) if len(adx_series) > 1 else adx_current
        return {
            "adx": adx_current,
            "di_plus": float(plus_di.iloc[-1]),
            "di_minus": float(minus_di.iloc[-1]),
            "adx_slope": adx_current - adx_previous,
        }
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        return empty


def _adx(df: pd.DataFrame, period: int = 14) -> float:
    """Compatibility wrapper retained for existing callers and tests."""
    value = _dmi_components(df, period).get("adx")
    return float(value) if value is not None else float("nan")


def build_liquidity_pools(df: pd.DataFrame) -> Dict[str, List[float]]:
    """Build prior-known swing and clustered equal-high/low liquidity pools."""
    if not isinstance(df, pd.DataFrame) or len(df) < 12:
        return {"high_pools": [], "low_pools": []}
    highs, lows = confirmed_swings(df, left_right=2)
    atr = _atr(df)
    tolerance = max(atr * 0.12, float(df.close.iloc[-1]) * 0.00015) if np.isfinite(atr) else float(df.close.iloc[-1]) * 0.0003

    def cluster(values: List[float]) -> List[float]:
        if not values:
            return []
        groups: List[List[float]] = []
        for value in sorted(float(v) for _, v in values):
            placed = False
            for group in groups:
                if abs(value - float(np.mean(group))) <= tolerance:
                    group.append(value); placed = True; break
            if not placed:
                groups.append([value])
        # Keep both equal-level pools (2+ touches) and the most recent confirmed swings.
        clustered = [float(np.mean(g)) for g in groups if len(g) >= 2]
        recent = [float(v) for _, v in values[-4:]]
        out = []
        for v in clustered + recent:
            if not any(abs(v - old) <= tolerance * 0.5 for old in out):
                out.append(v)
        return out[-8:]

    return {"high_pools": cluster(highs), "low_pools": cluster(lows)}


def detect_fvg(df: pd.DataFrame, side: Optional[str] = None, atr: Optional[float] = None) -> Optional[Dict[str, Any]]:
    # Classic three-candle FVG; calculate deepest cumulative fill after formation.
    if not isinstance(df, pd.DataFrame) or len(df) < 3:
        return None
    a = float(atr) if atr is not None and np.isfinite(atr) and float(atr) > 0 else _atr(df)
    requested = str(side).upper() if side else None
    found = []
    for i in range(2, len(df)):
        first, middle, third = df.iloc[i-2], df.iloc[i-1], df.iloc[i]
        mid_body = abs(float(middle.close) - float(middle.open))
        if float(first.high) < float(third.low) and float(middle.close) > float(middle.open):
            lower, upper, direction = float(first.high), float(third.low), "BULLISH"
        elif float(first.low) > float(third.high) and float(middle.close) < float(middle.open):
            lower, upper, direction = float(third.high), float(first.low), "BEARISH"
        else:
            continue
        if requested in ("BUY", "SELL") and direction != ("BULLISH" if requested == "BUY" else "BEARISH"):
            continue
        size = upper - lower
        size_atr = size / a if np.isfinite(a) and a > 0 else None
        if size <= 0 or (size_atr is not None and size_atr < 0.08):
            continue
        after = df.iloc[i+1:]
        if direction == "BULLISH":
            deepest = float(after.low.min()) if not after.empty else upper
            penetration = max(0.0, min(size, upper - deepest))
            invalid = bool(not after.empty and (after.close < lower).any())
            touched_mask = after.low < upper if not after.empty else pd.Series(dtype=bool)
        else:
            deepest = float(after.high.max()) if not after.empty else lower
            penetration = max(0.0, min(size, deepest - lower))
            invalid = bool(not after.empty and (after.close > upper).any())
            touched_mask = after.high > lower if not after.empty else pd.Series(dtype=bool)
        fill_pct = max(0.0, min(100.0, penetration / size * 100.0))
        status = "INVALIDATED" if invalid else "FULLY_FILLED" if fill_pct >= 99.9 else "PARTIALLY_FILLED" if fill_pct > 0 else "UNFILLED"
        last_touch_ts = None
        if not after.empty and bool(touched_mask.any()):
            last_touch_ts = int(after.loc[touched_mask].timestamp.iloc[-1])
        quality = min(100.0, max(0.0, (float(size_atr or 0) * 35.0) + (mid_body / a * 20.0 if np.isfinite(a) and a > 0 else 0.0)))
        found.append({
            "direction": direction, "lower": lower, "upper": upper,
            "midpoint": (lower + upper) / 2.0, "size": size,
            "size_atr": round(float(size_atr), 3) if size_atr is not None else None,
            "timestamp": int(third.timestamp), "fill_pct": round(fill_pct, 1),
            "status": status, "mid_body": mid_body,
            "last_touch_timestamp": last_touch_ts,
            "quality_score": round(quality, 1),
            "bars_since_formation": int(len(df) - 1 - i),
        })
    valid = [z for z in found if z["status"] != "INVALIDATED"]
    return valid[-1] if valid else (found[-1] if found else None)


def detect_structure(df: pd.DataFrame) -> Dict[str, Any]:
    highs, lows = confirmed_swings(df, left_right=2)
    result = {
        "direction": "UNKNOWN", "pattern": "UNKNOWN", "bos": None,
        "choch": None, "mss": None, "swing_high": None, "swing_low": None,
        "confirmed": False,
    }
    if len(highs) < 2 or len(lows) < 2:
        return result
    h1, h2 = highs[-2][1], highs[-1][1]
    l1, l2 = lows[-2][1], lows[-1][1]
    bull = h2 > h1 and l2 > l1
    bear = h2 < h1 and l2 < l1
    pattern = "HH_HL" if bull else "LH_LL" if bear else "MIXED_SWINGS"
    close = float(df.close.iloc[-1])
    prior_high = float(highs[-1][1])
    prior_low = float(lows[-1][1])
    bos = "BULLISH_BOS" if close > prior_high else "BEARISH_BOS" if close < prior_low else None
    direction = "BULLISH" if bull else "BEARISH" if bear else "TRANSITION"
    # CHoCH is the close through the protected opposite swing against the prior swing sequence.
    choch = "BULLISH_CHOCH" if bear and close > prior_high else "BEARISH_CHOCH" if bull and close < prior_low else None
    result.update({"direction": direction, "pattern": pattern, "bos": bos, "choch": choch,
                   "mss": choch, "swing_high": prior_high, "swing_low": prior_low,
                   "confirmed": True})
    return result


def _decision_priority(result: Dict[str, Any]) -> Tuple[int, float, float]:
    state = str(result.get("decision_state", "UNKNOWN"))
    priority = {
        DecisionState.ENTRY_READY.value: 7,
        DecisionState.WAITING_FOR_CONFIRMATION.value: 6,
        DecisionState.WAITING_FOR_RETEST.value: 5,
        DecisionState.NO_CHASE.value: 4,
        DecisionState.SHADOW_ONLY.value: 3,
        DecisionState.REJECTED.value: 2,
        DecisionState.INVALIDATED.value: 1,
        DecisionState.EXPIRED.value: 0,
    }.get(state, 0)
    try:
        score = float(result.get("score", 0) or 0)
    except (TypeError, ValueError):
        score = 0.0
    try:
        zone_score = float((result.get("golden_zone") or {}).get("score", 0) or 0)
    except (TypeError, ValueError):
        zone_score = 0.0
    return priority, score, zone_score

def _normalize_text_items(value: Any) -> List[str]:
    """Flatten tuple/list evidence and coerce every leaf to text at the API boundary."""
    normalized: List[str] = []
    pending = list(value) if isinstance(value, (list, tuple, set)) else ([] if value is None else [value])
    while pending:
        item = pending.pop(0)
        if isinstance(item, (list, tuple, set)):
            pending[0:0] = list(item)
        elif item is not None:
            text = str(item).strip()
            if text:
                normalized.append(text)
    return normalized


def _decision_result(decision) -> Dict[str, Any]:
    data = decision.to_dict()
    # Evidence originates as immutable tuples in the strategy engines. Flatten nested
    # containers so downstream dashboard/log/entry consumers only receive strings.
    data["evidence"] = _normalize_text_items(data.get("evidence"))
    data["rejection_reasons"] = _normalize_text_items(data.get("rejection_reasons"))
    return data


def merge_candidates(memory: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Merge all candidate feeds without losing valid CCXT symbols or direction."""
    merged: Dict[str, Dict[str, Any]] = {}
    universe = memory.get("market_universe", {}) if isinstance(memory.get("market_universe"), dict) else {}
    universe_symbols = universe.get("symbols", []) if isinstance(universe, dict) else []
    universe_items = [{"symbol": symbol, "source": "validated_market_universe"} for symbol in universe_symbols]
    sources = (
        ("validated_market_universe", universe_items, None),
        ("professional_scan_candidates", memory.get("professional_scan_candidates", []), None),
        ("rf_watchlist", memory.get("rf_watchlist", []), None),
        ("scanner_v2_buy", memory.get("scanner_v2_buy", []), "BUY"),
        ("scanner_v2_sell", memory.get("scanner_v2_sell", []), "SELL"),
        ("radar_watchlist", memory.get("radar_watchlist", []), None),
        ("radar_top5", memory.get("radar_top5", []), None),
        ("top_candidates", memory.get("top_candidates", []), None),
        ("candidates", memory.get("candidates", []), None),
        ("roro_watchlist", memory.get("roro_watchlist", {}), None),
        # Preserve every proximity-scanner candidate for the authoritative
        # closed-candle EMA9/Session-VWAP analyzer. Proximity is discovery only;
        # it never supplies cross identity or authorizes an entry.
        ("ema9_vwap_proximity_scanner", memory.get("ema9_vwap_proximity_scanner", []), None),
    )
    for source, values, implied_side in sources:
        values = list(values.values()) if isinstance(values, dict) else list(values or [])
        for item in values:
            if not isinstance(item, dict) or not item.get("symbol"):
                continue
            original = str(item["symbol"]).strip()
            key = canonical_symbol(original)
            exchange = exchange_symbol(original)
            if not key or not exchange:
                continue
            entry = merged.setdefault(key, {
                "symbol": key, "exchange_symbol": exchange,
                "sources": [], "sides": set(), "score": 0.0,
            })
            if source not in entry["sources"]:
                entry["sources"].append(source)
            side = str(item.get("side") or item.get("rf_signal") or "").upper()
            if side not in {"BUY", "SELL"}:
                side = str(item.get("side_hint") or implied_side or "").upper()
            if side in {"BUY", "SELL"}:
                entry["sides"].add(side)
            try:
                entry["score"] = max(float(entry["score"]), float(item.get("score", 0) or 0))
            except (TypeError, ValueError):
                pass
            # Prefer a slash-qualified exchange symbol over a stripped or ambiguous form.
            if "/" in original:
                entry["exchange_symbol"] = exchange
            for k, v in item.items():
                if k in {"symbol", "side", "rf_signal", "score"}:
                    continue
                if k not in entry or entry[k] in (None, "", "UNKNOWN"):
                    entry[k] = v
    for entry in merged.values():
        entry["sides"] = sorted(entry["sides"])
        entry["source"] = ",".join(entry["sources"])
    return merged


def _include_active_cross_event_candidates(memory: Dict[str, Any],
                                           candidates: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Re-feed live cross events into the rotating analyzer even after scanner rows disappear.

    The event queue is authoritative for lifecycle retention; proximity rows are
    diagnostics/discovery only. Terminal events are deliberately not reactivated.
    """
    queue = memory.get("cross_event_watchlist", {})
    if not isinstance(queue, dict):
        return candidates
    terminal = {"CONSUMED", "EXPIRED", "INVALIDATED", "REJECTED"}
    active_decisions = {
        "ENTRY_READY", "WAITING_FOR_RETEST", "WAITING_FOR_CONFIRMATION",
        "WAITING_FOR_LOCATION",
    }
    for event_id, event in queue.items():
        if not isinstance(event, dict):
            continue
        lifecycle = str(event.get("event_lifecycle_state") or "").upper()
        decision = str(event.get("decision_state") or "").upper()
        if lifecycle in terminal or decision not in active_decisions:
            continue
        raw_symbol = event.get("exchange_symbol") or event.get("symbol")
        key = canonical_symbol(raw_symbol)
        exchange = exchange_symbol(raw_symbol)
        if not key or not exchange:
            continue
        candidate = candidates.setdefault(key, {
            "symbol": key, "exchange_symbol": exchange,
            "sources": [], "sides": [], "score": 0.0,
        })
        if "active_cross_event" not in candidate.setdefault("sources", []):
            candidate["sources"].append("active_cross_event")
        side = str(event.get("side") or "").upper()
        if side in {"BUY", "SELL"}:
            sides = set(candidate.get("sides") or [])
            sides.add(side)
            candidate["sides"] = sorted(sides)
        candidate.setdefault("active_cross_event_ids", []).append(str(event_id))
        candidate["score"] = max(
            float(candidate.get("score", 0.0) or 0.0),
            float(event.get("candidate_quality_score", 0.0) or 0.0),
        )
    for candidate in candidates.values():
        candidate["source"] = ",".join(candidate.get("sources", []))
    return candidates


def _sniper_evidence_matches_side(side: str, liquidity_event: str,
                                    liquidity_direction: str, market_structure_shift: Any,
                                    causal_zone_valid: bool) -> bool:
    """Require the sweep and reversal MSS to agree with the proposed trade side."""
    direction = str(side or "").upper()
    expected = "BULLISH" if direction == "BUY" else "BEARISH" if direction == "SELL" else ""
    expected_mss = f"{expected}_CHOCH" if expected else ""
    return bool(
        expected
        and str(liquidity_event or "").upper() in {"SWEEP", "GRAB"}
        and str(liquidity_direction or "").upper() == expected
        and str(market_structure_shift or "").upper() == expected_mss
        and causal_zone_valid
    )


def _build_context(df: pd.DataFrame, side: str, *, now_ms: Optional[int] = None) -> Dict[str, Any]:
    atr = _atr(df)
    price = float(df.close.iloc[-1])
    regime = classify_regime(df, atr=atr if np.isfinite(atr) else None)
    structure = detect_structure(df)
    try:
        liquidity = classify_liquidity(df, atr, build_liquidity_pools) if np.isfinite(atr) else LiquidityEvent()
    except Exception as exc:
        liquidity = LiquidityEvent(reasons=[f"liquidity_analysis_error:{type(exc).__name__}"])
    try:
        ob = find_causal_order_block(df, side, price, atr) if np.isfinite(atr) else None
    except Exception:
        ob = None
    if isinstance(ob, dict):
        ob_validation = validate_order_block_zone(
            side=side, zone=ob, candles=df.to_dict("records"), atr=atr,
            min_strength=5.0, max_distance_atr=1.5,
        )
        ob["validation"] = ob_validation
        ob["status"] = ob_validation.get("status", "UNKNOWN")
        ob["fill_pct"] = ob_validation.get("fill_pct", 0.0)
        ob["valid"] = bool(ob_validation.get("valid"))
        if not ob["valid"]:
            ob = None
    try:
        support_resistance = build_support_resistance_zones(
            df.to_dict("records"), price=price, atr=atr, lookback=120,
            pivot_span=2, cluster_atr=0.22, min_touches=2, max_zones=6,
        ) if np.isfinite(atr) else {"status": "UNKNOWN", "supports": [], "resistances": []}
    except Exception as exc:
        support_resistance = {"status": "UNKNOWN", "supports": [], "resistances": [],
                              "reason": f"zone_analysis_error:{type(exc).__name__}"}
    fvg = detect_fvg(df, side=side, atr=atr if np.isfinite(atr) else None)
    volume_base = float(df.volume.iloc[-21:-1].mean()) if len(df) >= 21 else 0.0
    volume_ratio = float(df.volume.iloc[-1]) / volume_base if volume_base > 0 else None
    value_zone = "UNKNOWN"
    try:
        from roro_opportunity_pipeline import classify_golden_zone as _classify_value_zone
        value_zone = _classify_value_zone(df, atr).name
    except Exception:
        pass
    expected = "BULLISH" if side == "BUY" else "BEARISH"
    ob_valid = False
    if isinstance(ob, dict):
        try:
            ob_strength = float(ob.get("strength", 0) if ob.get("strength") is not None else 0)
            ob_distance = float(ob.get("distance_atr", 999) if ob.get("distance_atr") is not None else 999)
            ob_valid = (np.isfinite(ob_strength) and np.isfinite(ob_distance)
                        and ob_strength >= 5 and ob_distance <= 1.5)
        except (TypeError, ValueError):
            ob_valid = False
    fvg_valid = bool(isinstance(fvg, dict) and fvg.get("direction") == expected
                     and fvg.get("status") in ("UNFILLED", "PARTIALLY_FILLED"))
    ob_fvg_overlap = False
    if ob_valid and fvg_valid:
        ob_fvg_overlap = max(float(ob["low"]), float(fvg["lower"])) <= min(float(ob["high"]), float(fvg["upper"])) + 0.15 * atr
    sr = support_resistance if isinstance(support_resistance, dict) else {}
    sr_candidates = sr.get("supports" if side == "BUY" else "resistances", [])
    sr_aligned_zone = next((z for z in sr_candidates
                            if isinstance(z, dict) and z.get("status") == "CONFIRMED"
                            and float(z.get("distance_atr", 999) if z.get("distance_atr") is not None else 999) <= 1.5
                            and float(z.get("strength", 0) or 0) >= 5.0), None)
    sr_aligned = sr_aligned_zone is not None
    liq_event, liq_direction, liq_level = getattr(liquidity, "event", "UNKNOWN"), getattr(liquidity, "direction", "UNKNOWN"), getattr(liquidity, "level", None)
    liq_near = bool(liq_direction == expected and liq_event in ("SWEEP", "GRAB", "RUN") and liq_level is not None
                     and np.isfinite(atr) and atr > 0 and abs(price - float(liq_level)) <= 1.5 * atr)
    value_aligned = (side == "BUY" and value_zone == "DISCOUNT") or (side == "SELL" and value_zone == "PREMIUM")
    ref_count = int(ob_valid) + int(fvg_valid) + int(liq_near) + int(value_aligned) + int(sr_aligned)
    golden_score = min(100, int(ob_valid) * 25 + int(fvg_valid) * 20 + int(ob_fvg_overlap) * 15 + int(liq_near) * 15 + int(value_aligned) * 10 + int(sr_aligned) * 15)
    if ob_fvg_overlap or (ref_count >= 3 and (ob_valid or fvg_valid)):
        golden_state = "GOLDEN_CONFLUENCE"
    elif (ob_valid or fvg_valid) and value_aligned:
        golden_state = "VALUE_ZONE_CONFLUENCE"
    elif ob_valid or fvg_valid:
        golden_state = "SINGLE_INSTITUTIONAL_ZONE"
    elif value_aligned:
        golden_state = "DISCOUNT" if side == "BUY" else "PREMIUM"
    else:
        golden_state = "NO_GOLDEN_ZONE"
    golden = {
        "state": golden_state, "direction": expected, "value_zone": value_zone,
        "ob_valid": ob_valid, "fvg_valid": fvg_valid, "ob_fvg_overlap": ob_fvg_overlap,
        "support_resistance_aligned": sr_aligned, "aligned_sr_zone": sr_aligned_zone,
        "liquidity_aligned_near": liq_near, "aligned_reference_count": ref_count,
        "score": golden_score,
        "source_definition": "OB/FVG/value/liquidity confluence; not a Fibonacci 61.8% claim",
    }
    indicators = _indicator_snapshot(df, now_ms=now_ms)
    return {
        "atr": atr, "price": price, "regime": regime, "structure": structure,
        "liquidity": liquidity, "order_block": ob, "fvg": fvg,
        "support_resistance": support_resistance, "support_resistance_aligned": sr_aligned,
        "volume_ratio": volume_ratio,
        "volume_confirmed": bool(volume_ratio is not None and volume_ratio >= 1.1),
        "golden_zone": golden,
        # Strict entry policy: engines must retest a fresh, nearby institutional zone.
        # This metadata stays internal and does not alter Telegram/dashboard/API schemas.
        "location_first_required": True,
        "reference_price": price,
        "latest_timestamp": int(df.timestamp.iloc[-1]),
        "timeframe_ms": int(TIMEFRAME_SECONDS * 1000),
        "max_location_distance_atr": 1.5,
        "indicator_snapshot": indicators,
    }


def _fvg_matches_side(fvg: Any, side: str) -> bool:
    """Fail-closed FVG direction gate used by the institutional analyzer."""
    direction = str(side or "").upper()
    expected_direction = "BULLISH" if direction == "BUY" else "BEARISH" if direction == "SELL" else ""
    return bool(
        expected_direction
        and isinstance(fvg, dict)
        and str(fvg.get("direction") or "").upper() == expected_direction
        and str(fvg.get("status") or "").upper() in {"UNFILLED", "PARTIALLY_FILLED"}
    )


def _zone_distance_atr(zone: Dict[str, Any], price: float, atr: float) -> Optional[float]:
    try:
        low = float(zone.get("low", zone.get("lower")))
        high = float(zone.get("high", zone.get("upper")))
        if not (np.isfinite(low) and np.isfinite(high) and 0 < low < high and atr > 0):
            return None
        return max(low - price, 0.0, price - high) / atr
    except (TypeError, ValueError, OverflowError):
        return None


def _evaluate_cross_location(df: pd.DataFrame, side: str, context: Dict[str, Any]) -> Dict[str, Any]:
    """Score location quality only; sweep/MSS/retest are evidence, never universal gates."""
    price = float(context.get("price") or 0.0)
    atr = float(context.get("atr") or 0.0)
    if price <= 0 or atr <= 0 or not np.isfinite(price) or not np.isfinite(atr):
        return {"status": "WAITING", "distance_atr": None, "reason": "location_inputs_unavailable",
                "evidence": ["location_inputs_unavailable"], "structural_stop": None,
                "zone_low": None, "zone_high": None}

    expected = "BULLISH" if side == "BUY" else "BEARISH"
    evidence: List[str] = []
    candidate_distances: List[float] = []
    stop_extremes: List[float] = []
    chosen_zone: Optional[Dict[str, Any]] = None
    factor_count = 0
    has_primary = False
    ob = context.get("order_block") if isinstance(context.get("order_block"), dict) else None
    fvg = context.get("fvg") if isinstance(context.get("fvg"), dict) else None
    sr = context.get("support_resistance") if isinstance(context.get("support_resistance"), dict) else {}

    if ob and ob.get("valid") is True and str(ob.get("status") or "").upper() not in {"MITIGATED", "INVALIDATED", "CANCELLED"}:
        dist = _zone_distance_atr(ob, price, atr)
        if dist is None:
            try: dist = float(ob.get("distance_atr"))
            except (TypeError, ValueError): dist = None
        if dist is not None and np.isfinite(dist) and 0 <= dist <= 1.5:
            factor_count += 1; has_primary = True; candidate_distances.append(float(dist))
            evidence.append(f"OB_{str(ob.get('status') or 'FRESH').upper()}_ALIGNED_DISTANCE_{dist:.2f}ATR")
            try:
                stop_extremes.append(float(ob.get("low") if side == "BUY" else ob.get("high")))
            except (TypeError, ValueError):
                pass
            chosen_zone = ob

    if fvg and str(fvg.get("direction") or "").upper() == expected and str(fvg.get("status") or "").upper() in {"UNFILLED", "PARTIALLY_FILLED"}:
        dist = _zone_distance_atr(fvg, price, atr)
        if dist is not None and 0 <= dist <= 1.5:
            factor_count += 1; has_primary = True; candidate_distances.append(float(dist))
            evidence.append(f"FVG_{str(fvg.get('status')).upper()}_ALIGNED_DISTANCE_{dist:.2f}ATR")
            try:
                stop_extremes.append(float(fvg.get("lower") if side == "BUY" else fvg.get("upper")))
            except (TypeError, ValueError):
                pass
            chosen_zone = chosen_zone or fvg

    sr_key = "supports" if side == "BUY" else "resistances"
    aligned_sr = []
    for zone in sr.get(sr_key, []) if isinstance(sr.get(sr_key), list) else []:
        if not isinstance(zone, dict) or str(zone.get("status") or "").upper() != "CONFIRMED":
            continue
        dist = _zone_distance_atr(zone, price, atr)
        if dist is None:
            try: dist = float(zone.get("distance_atr"))
            except (TypeError, ValueError): dist = None
        if dist is not None and np.isfinite(dist) and 0 <= dist <= 1.5:
            aligned_sr.append((float(dist), zone))
    if aligned_sr:
        dist, zone = min(aligned_sr, key=lambda x: x[0])
        factor_count += 1; candidate_distances.append(dist)
        evidence.append(f"CONFIRMED_{'SUPPORT' if side == 'BUY' else 'RESISTANCE'}_DISTANCE_{dist:.2f}ATR")
        try: stop_extremes.append(float(zone.get("low") if side == "BUY" else zone.get("high")))
        except (TypeError, ValueError): pass
        chosen_zone = chosen_zone or zone

    golden = context.get("golden_zone") if isinstance(context.get("golden_zone"), dict) else {}
    indicators = context.get("indicator_snapshot") if isinstance(context.get("indicator_snapshot"), dict) else {}
    value_zone = str(golden.get("value_zone") or "UNKNOWN").upper()
    vwap_distance = indicators.get("price_vwap_distance_atr")
    value_aligned = (side == "BUY" and value_zone == "DISCOUNT") or (side == "SELL" and value_zone == "PREMIUM")
    if value_aligned and vwap_distance is not None and np.isfinite(float(vwap_distance)) and float(vwap_distance) <= 1.5:
        factor_count += 1; candidate_distances.append(float(vwap_distance))
        evidence.append(f"{value_zone}_VALUE_LOCATION_WITHIN_{float(vwap_distance):.2f}ATR_OF_SESSION_VWAP")

    liquidity = context.get("liquidity")
    liquidity_direction = str(getattr(liquidity, "direction", "UNKNOWN") or "UNKNOWN").upper()
    liquidity_event = str(getattr(liquidity, "event", "UNKNOWN") or "UNKNOWN").upper()
    liquidity_level = getattr(liquidity, "level", None)
    liquidity_aligned = False
    try:
        liquidity_aligned = (liquidity_direction == expected and liquidity_event in {"SWEEP", "GRAB", "RUN"}
                             and liquidity_level is not None and abs(price - float(liquidity_level)) / atr <= 1.5)
    except (TypeError, ValueError, ZeroDivisionError):
        liquidity_aligned = False
    if liquidity_aligned:
        factor_count += 1; candidate_distances.append(abs(price - float(liquidity_level)) / atr)
        evidence.append(f"OPTIONAL_LIQUIDITY_EVIDENCE_{liquidity_event}_ALIGNED")

    min_distance = min(candidate_distances) if candidate_distances else None
    if chosen_zone and factor_count >= 3:
        status = "EXCELLENT"
    elif has_primary and factor_count >= 2:
        status = "GOOD"
    elif has_primary and min_distance is not None and min_distance <= 0.75:
        status = "GOOD"
    elif factor_count >= 1:
        status = "MODERATE"
    else:
        status = "WAITING"
        evidence.append("NO_ACTIONABLE_DIRECTIONAL_LOCATION_WITHIN_1_5_ATR")

    # Stop placement is anchored beyond the nearest valid directional zone or
    # last confirmed swing. An ATR fallback is allowed only after location passed.
    candidates = [v for v in stop_extremes if np.isfinite(v) and ((v < price) if side == "BUY" else (v > price))]
    try:
        highs, lows = confirmed_swings(df, left_right=2)
        swing_values = [float(v) for _, v in (lows[-8:] if side == "BUY" else highs[-8:])]
        candidates.extend(v for v in swing_values if np.isfinite(v) and ((v < price) if side == "BUY" else (v > price)))
    except Exception:
        pass
    if candidates:
        extreme = max(candidates) if side == "BUY" else min(candidates)
    else:
        extreme = price - (1.2 * atr) if side == "BUY" else price + (1.2 * atr)
    structural_stop, stop_reason = StructuralStopLossEngine.calculate(
        side, "EMA9_VWAP_CROSS_LOCATION", price, float(extreme), atr
    )
    if structural_stop is not None:
        evidence.append(stop_reason)
    else:
        evidence.append(f"STOP_INVALID:{stop_reason}")

    zone_low = zone_high = None
    if chosen_zone:
        try:
            zone_low = float(chosen_zone.get("low", chosen_zone.get("lower")))
            zone_high = float(chosen_zone.get("high", chosen_zone.get("upper")))
        except (TypeError, ValueError):
            zone_low = zone_high = None
    return {
        "status": status, "distance_atr": round(float(min_distance), 4) if min_distance is not None else None,
        "factor_count": factor_count, "reason": ";".join(evidence), "evidence": evidence,
        "structural_stop": structural_stop, "stop_reason": stop_reason,
        "zone_low": zone_low, "zone_high": zone_high,
        "liquidity_is_optional_evidence": True,
        "universal_sweep_mss_retest_gate": False,
    }


def _classify_cross_trade_mode(side: str, regime: Any, indicators: Dict[str, Any], volume_ratio: Any) -> Tuple[str, str, List[str]]:
    """TREND requires directional regime/ADX/DI confirmation; otherwise use SCALP."""
    adx = indicators.get("adx")
    plus = indicators.get("di_plus")
    minus = indicators.get("di_minus")
    slope = indicators.get("ema9_slope_atr")
    reg_direction = str(getattr(regime, "direction", "UNKNOWN") or "UNKNOWN").upper()
    expected = "BULLISH" if side == "BUY" else "BEARISH"
    di_aligned = (plus is not None and minus is not None and
                  ((plus > minus) if side == "BUY" else (minus > plus)))
    slope_aligned = (slope is not None and ((slope > 0.05) if side == "BUY" else (slope < -0.05)))
    volume_ok = volume_ratio is not None and float(volume_ratio) >= 0.90
    reg_state = str(getattr(regime, "state", "UNKNOWN") or "UNKNOWN").upper()
    range_states = {"RANGE_OR_UNCLEAR", "RANGE", "RANGE_CHOP", "CHOP", "CHOPPY", "COMPRESSION"}
    strong = (reg_state not in range_states and adx is not None and float(adx) >= 25.0
              and reg_direction == expected and di_aligned and slope_aligned and volume_ok)
    evidence = [f"ADX={float(adx):.2f}" if adx is not None else "ADX_UNKNOWN",
                f"REGIME={reg_direction}", f"DI_ALIGNED={di_aligned}",
                f"EMA9_SLOPE_ALIGNED={slope_aligned}", f"VOLUME_RATIO={volume_ratio}"]
    if strong:
        return "TREND", "strong_directional_regime_confirmed", evidence
    return "SCALP", "trend_strength_not_fully_confirmed_use_scalp_management", evidence


def _classify_cross_market_phase(
    side: str, regime: Any, indicators: Dict[str, Any], volume_ratio: Any
) -> Tuple[str, str, List[str]]:
    """Expose TREND / SCALP / RANGE as a market-phase label without changing execution mode."""
    state = str(getattr(regime, "state", "UNKNOWN") or "UNKNOWN").upper()
    reg_direction = str(getattr(regime, "direction", "UNKNOWN") or "UNKNOWN").upper()
    adx = indicators.get("adx")
    plus = indicators.get("di_plus")
    minus = indicators.get("di_minus")
    slope = indicators.get("ema9_slope_atr")
    expected = "BULLISH" if str(side or "").upper() == "BUY" else "BEARISH"
    di_spread = abs(float(plus) - float(minus)) if plus is not None and minus is not None else None
    di_aligned = (
        plus is not None and minus is not None
        and ((float(plus) > float(minus)) if side == "BUY" else (float(minus) > float(plus)))
    )
    slope_aligned = slope is not None and ((float(slope) > 0.05) if side == "BUY" else (float(slope) < -0.05))
    volume_ok = volume_ratio is not None and float(volume_ratio) >= 0.90
    strong_trend = (
        adx is not None and float(adx) >= 25.0 and reg_direction == expected
        and di_aligned and slope_aligned and volume_ok
        and state not in {"RANGE_OR_UNCLEAR", "RANGE", "RANGE_CHOP", "CHOP", "COMPRESSION"}
    )
    evidence = [
        f"REGIME_STATE={state}", f"REGIME_DIRECTION={reg_direction}",
        f"ADX={adx if adx is not None else 'UNKNOWN'}",
        f"DI_SPREAD={di_spread if di_spread is not None else 'UNKNOWN'}",
        f"EMA9_SLOPE_ATR={slope if slope is not None else 'UNKNOWN'}",
    ]
    if strong_trend:
        return "TREND", "directional_regime_adx_di_slope_and_volume_confirmed", evidence
    range_state = (
        state in {"RANGE_OR_UNCLEAR", "RANGE", "RANGE_CHOP", "CHOP", "CHOPPY", "COMPRESSION"}
        or reg_direction == "UNKNOWN"
        or (adx is not None and float(adx) < 25.0 and di_spread is not None and di_spread <= 3.0
            and (slope is None or abs(float(slope)) <= 0.05))
    )
    if range_state:
        return "RANGE", "range_or_unclear_regime_without_directional_expansion", evidence
    return "SCALP", "directional_opportunity_without_full_trend_confirmation", evidence


def analyze_symbol(symbol: str, side: str, df: pd.DataFrame,
                   now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Analyze an EMA9/Session-VWAP event; institutional logic grades location only."""
    x = _frame(df)
    effective_now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    closed = validate_closed_frame(x, now_ms=effective_now_ms, timeframe_s=TIMEFRAME_SECONDS)
    side = str(side or "").upper()
    base = {"symbol": canonical_symbol(symbol), "exchange_symbol": exchange_symbol(symbol), "side": side,
            "last_updated": time.time(), "last_update": time.time(), "source": "EMA9_VWAP_CROSS_LIFECYCLE"}
    if side not in {"BUY", "SELL"}:
        return {**base, "decision_state": "REJECTED", "decision_reason": "invalid_side",
                "rejection_reason": "invalid_side", "data_quality": "INVALID"}
    if len(closed) < 55:
        return {**base, "decision_state": DecisionState.REJECTED.value,
                "decision_reason": "insufficient_closed_data", "rejection_reason": "insufficient_closed_data",
                "rejection_reasons": ["insufficient_closed_data"], "data_quality": "INSUFFICIENT_CLOSED_CANDLES",
                "icons": {"status": "⚪"}}

    context = _build_context(closed, side, now_ms=effective_now_ms)
    reg, liq = context["regime"], context["liquidity"]
    indicators = context.get("indicator_snapshot") or {}
    dmi = _dmi_components(closed)
    adx_value = dmi.get("adx")
    # The indicator snapshot and the authorization snapshot use the same validated frame.
    indicators.update({"adx": adx_value, "di_plus": dmi.get("di_plus"), "di_minus": dmi.get("di_minus"),
                       "adx_slope": dmi.get("adx_slope")})
    macd = _apply_macd_entry_policy(_macd_confirmation_snapshot(closed, side), side, dmi)
    indicators["macd"] = macd
    cross_status = str(indicators.get("cross_status") or "NONE").upper()
    cross_direction = str(indicators.get("cross_direction") or "").upper()
    expected_direction = "BULLISH" if side == "BUY" else "BEARISH"
    cross_timestamp = indicators.get("cross_candle_timestamp")
    cross_id = cross_event_id(symbol, cross_direction, cross_timestamp) if cross_status == "CONFIRMED" else None
    side_matches = cross_status == "CONFIRMED" and cross_direction == expected_direction and bool(cross_id)

    location = _evaluate_cross_location(closed, side, context)
    retest = evaluate_cross_retest(
        closed, side, cross_timestamp, context=context, now_ms=effective_now_ms,
        max_age_bars=CROSS_ENTRY_MAX_AGE_BARS,
    ) if side_matches else {
        "status": "NOT_FOUND", "decision_state": "WAITING_FOR_RETEST",
        "reason": "waiting_for_directional_cross_event", "retest_type": None,
        "retest_timestamp": None, "retest_level": None, "retest_quality_score": 0.0,
        "confirmation_timestamp": None, "structural_extreme": None,
    }
    trade_mode, trade_mode_reason, trade_mode_evidence = _classify_cross_trade_mode(
        side, reg, indicators, context.get("volume_ratio")
    )
    market_phase, market_phase_reason, market_phase_evidence = _classify_cross_market_phase(
        side, reg, indicators, context.get("volume_ratio")
    )
    macd_blocked = bool(macd.get("entry_blocked") or macd.get("strong_counter_pressure"))
    macd_score = float(macd.get("macd_score") or 0.0)
    adx_pass = adx_value is not None and float(adx_value) >= 18.0
    data_fresh = str(indicators.get("quality") or "UNKNOWN").upper() == "FRESH"
    retest_stop = None
    retest_stop_reason = "retest_not_confirmed"
    if retest.get("status") == "CONFIRMED" and retest.get("structural_extreme") is not None:
        try:
            retest_stop, retest_stop_reason = StructuralStopLossEngine.calculate(
                side, "EMA9_VWAP_RETEST_PULLBACK", float(context["price"]),
                float(retest["structural_extreme"]), float(context["atr"]),
                max_stop_distance_pct=1.50, max_stop_atr_multiple=2.50,
            )
        except (TypeError, ValueError, OverflowError):
            retest_stop, retest_stop_reason = None, "invalid_retest_stop_inputs"

    if cross_status != "CONFIRMED":
        state, reason = "WAITING_FOR_CONFIRMATION", "ema9_session_vwap_cross_not_confirmed_on_closed_candle"
    elif not side_matches:
        state, reason = "WAITING_FOR_CONFIRMATION", "confirmed_cross_direction_does_not_match_side"
    elif not data_fresh:
        state, reason = "WAITING_FOR_CONFIRMATION", "cross_or_market_data_is_stale"
    elif int(indicators.get("cross_age_bars") or 0) > CROSS_ENTRY_MAX_AGE_BARS:
        state, reason = "EXPIRED", "entry_window_expired_after_four_closed_candles"
    elif not adx_pass:
        state, reason = "WAITING_FOR_CONFIRMATION", f"BASE_ADX_BELOW_18_WAITING:{adx_value if adx_value is not None else 'UNKNOWN'}"
    elif macd_blocked:
        state, reason = "WAITING_FOR_CONFIRMATION", (
            "MACD_DI_CONFIRMED_STRONG_OPPOSING_MOMENTUM" if macd.get("strong_counter_pressure") else
            "MACD_LATE_CROSS_LOCATION" if macd.get("late_macd_cross") else
            "MACD_EARLY_CROSS_LOCATION_REQUIRED"
        )
    elif location.get("status") not in {"EXCELLENT", "GOOD", "MODERATE"}:
        state, reason = "WAITING_FOR_LOCATION", "institutional_location_not_actionable_yet"
    elif location.get("structural_stop") is None:
        state, reason = "WAITING_FOR_LOCATION", "structural_stop_unavailable_or_invalid"
    elif retest.get("status") == "EXPIRED":
        state, reason = "EXPIRED", str(retest.get("reason") or "cross_event_expired")
    elif retest.get("status") in {"NOT_FOUND", "WAITING_FOR_RETEST"}:
        state, reason = "WAITING_FOR_RETEST", str(retest.get("reason") or "waiting_for_post_cross_retest")
    elif retest.get("status") == "PENDING_TRIGGER":
        state, reason = "WAITING_FOR_CONFIRMATION", str(retest.get("reason") or "retest_seen_waiting_for_confirmation")
    elif retest.get("status") != "CONFIRMED":
        state, reason = "WAITING_FOR_CONFIRMATION", str(retest.get("reason") or "retest_data_unavailable")
    elif retest_stop is None:
        state, reason = "WAITING_FOR_RETEST", f"retest_stop_not_acceptable_wait_for_better_pullback:{retest_stop_reason}"
    else:
        state, reason = "ENTRY_READY", "confirmed_cross_plus_post_cross_retest_and_later_trigger"

    location_score = {"EXCELLENT": 100.0, "GOOD": 82.0, "MODERATE": 66.0}.get(str(location.get("status") or "").upper(), 0.0)
    adx_score = min(100.0, max(0.0, 60.0 + ((float(adx_value) - 18.0) * 2.5))) if adx_value is not None else 0.0
    di_plus = indicators.get("di_plus")
    di_minus = indicators.get("di_minus")
    di_aligned = (di_plus is not None and di_minus is not None and
                  ((float(di_plus) > float(di_minus)) if side == "BUY" else (float(di_minus) > float(di_plus))))
    di_score = 100.0 if di_aligned else 45.0
    volume_score = min(100.0, max(0.0, float(context.get("volume_ratio") or 0.0) * 55.0))
    regime_score = 100.0 if str(reg.direction).upper() == expected_direction else 45.0
    retest_score = float(retest.get("retest_quality_score") or 0.0)
    candidate_quality_score = round(
        0.30 * retest_score + 0.22 * location_score + 0.15 * adx_score
        + 0.10 * di_score + 0.08 * volume_score + 0.05 * regime_score
        + 0.10 * macd_score, 2
    )
    lifecycle_state = {
        "ENTRY_READY": "ENTRY_READY",
        "WAITING_FOR_RETEST": "WAITING_FOR_RETEST",
        "WAITING_FOR_CONFIRMATION": "WAITING_FOR_CONFIRMATION",
        "WAITING_FOR_LOCATION": "WAITING_FOR_LOCATION",
        "EXPIRED": "EXPIRED",
        "REJECTED": "REJECTED",
    }.get(state, "DISCOVERED")

    evidence = [
        f"CLOSED_CANDLE_EMA9_SESSION_VWAP_CROSS={cross_status}",
        f"CROSS_DIRECTION={cross_direction or 'NONE'}",
        f"CROSS_AGE_BARS={indicators.get('cross_age_bars')};MAX={CROSS_EVENT_MAX_AGE_BARS}",
        f"BASE_ADX={adx_value if adx_value is not None else 'UNKNOWN'};REQUIRED>=18",
        f"MACD_LOCATION={macd.get('cross_location_fit')}:{macd.get('cross_zero_line_location')}:DEPTH_ATR={macd.get('cross_depth_atr')}:AGE={macd.get('cross_separation_bars')}",
        f"MACD_MOMENTUM={macd.get('momentum_state')}:HIST_DELTA={macd.get('histogram_delta')}:SCORE={macd_score:.2f}",
        f"MACD_ENTRY_GUARD={macd.get('entry_gate')}:{macd.get('entry_gate_reason')}",
        f"LOCATION_DECISION={location.get('status')}",
        *list(location.get("evidence") or []),
        f"RETEST_STATUS={retest.get('status')}:{retest.get('reason')}",
        f"RETEST_TYPE={retest.get('retest_type') or 'NONE'}",
        f"RETEST_QUALITY={retest_score:.2f}",
        f"TRADE_MODE={trade_mode}:{trade_mode_reason}",
        "OB_FVG_SR_VALUE_ZONE_ARE_LOCATION_AND_RETEST_EVIDENCE",
        "ENTRY_REQUIRES_POST_CROSS_RETEST_AND_A_LATER_CLOSED_CANDLE_TRIGGER",
        "SWEEP_MSS_ARE_OPTIONAL_CONFLUENCE_NOT_UNIVERSAL_GATES",
    ]
    golden = context.get("golden_zone") if isinstance(context.get("golden_zone"), dict) else {}
    ob = context.get("order_block") if isinstance(context.get("order_block"), dict) else None
    fvg = context.get("fvg") if isinstance(context.get("fvg"), dict) else None
    ob_state = str((ob or {}).get("status") or "UNKNOWN").upper()
    expected_regime = expected_direction
    _intelligence = build_intelligence_decision(
        regime=reg.state, adx=float(adx_value) if adx_value is not None else None,
        continuation_probability=None,
        liquidity_quality=("GOOD" if float(getattr(liq, "confidence", 0) or 0) >= 65 else "ADEQUATE" if float(getattr(liq, "confidence", 0) or 0) >= 50 else "UNKNOWN"),
        displacement_atr=None, setup_type="EMA9_VWAP_CROSS_LOCATION",
        sweep_confirmed=False,
        mss_confirmed=False,
        causal_zone_valid=location.get("status") in {"EXCELLENT", "GOOD", "MODERATE"},
        reference_low=location.get("zone_low"), reference_high=location.get("zone_high"),
        volatility_atr=(float(context["atr"]) / float(context["price"]) * 100.0 if float(context["price"] or 0) > 0 else None),
        zone_quality=golden.get("score"), order_block_fresh=ob_state == "FRESH",
        ema9_slope=indicators.get("ema9_slope_atr"), vwap_position=indicators.get("vwap_position", "UNKNOWN"),
        rsi=indicators.get("rsi"), momentum_strength=None,
        volume_ratio=context.get("volume_ratio"), liquidity_confidence=getattr(liq, "confidence", 0),
        data_quality="VALID_CLOSED_CANDLES",
    ).to_dict()
    _intelligence["price_pattern"] = classify_price_pattern(closed.to_dict("records"), atr=_atr(closed))
    return {
        **base,
        "price": context["price"], "market_regime": reg.state, "regime_direction": reg.direction,
        "market_structure": context["structure"],
        "setup_type": "EMA9_VWAP_CROSS_LOCATION", "decision_setup_type": "EMA9_VWAP_CROSS_LOCATION",
        "market_phase": market_phase,
        "decision_state": state, "entry_status": state, "entry_readiness": state,
        "decision_reason": reason, "rejection_reason": reason if state == "REJECTED" else "",
        "rejection_reasons": [reason] if state == "REJECTED" else [],
        "evidence": evidence, "event_id": cross_id if side_matches else None,
        "cross_event_id": cross_id, "cross_status": cross_status,
        "cross_direction": cross_direction or None, "cross_candle_timestamp": cross_timestamp,
        "cross_age_bars": indicators.get("cross_age_bars"), "cross_age_seconds": indicators.get("cross_age_seconds"),
        "cross_max_age_bars": CROSS_EVENT_MAX_AGE_BARS,
        "cross_distance": indicators.get("cross_distance"),
        "macd": macd, "macd_score": macd_score,
        "watchlist_stage": (
            "WAITING_FOR_MACD_EARLY_CROSS" if side_matches and macd.get("macd_location_blocked") and not macd.get("strong_counter_pressure") else
            "WAITING_FOR_MACD_DI_CONFLUENCE" if side_matches and macd.get("strong_counter_pressure") else
            "WAITING_FOR_RETEST" if side_matches and retest.get("status") in {"NOT_FOUND", "WAITING_FOR_RETEST"} else
            "WAITING_FOR_PULLBACK_CONFIRMATION" if side_matches and retest.get("status") == "PENDING_TRIGGER" else
            "ENTRY_READY" if state == "ENTRY_READY" else lifecycle_state
        ),
        "event_lifecycle_state": lifecycle_state,
        "institutional_analysis_status": "INSTITUTIONAL_APPROVED" if location.get("status") in {"EXCELLENT", "GOOD", "MODERATE"} else "INSTITUTIONAL_ANALYSIS_PENDING",
        "final_rejection_reason": reason if state in {"REJECTED", "EXPIRED"} else "",
        "origin_timestamp": cross_timestamp,
        "structural_stop": float(retest_stop) if retest_stop is not None else location.get("structural_stop"),
        "retest_status": retest.get("status"), "retest_reason": retest.get("reason"),
        "retest_type": retest.get("retest_type"), "pullback_type": retest.get("retest_type"),
        "retest_timestamp": retest.get("retest_timestamp"), "retest_level": retest.get("retest_level"),
        "retest_zone_low": retest.get("retest_zone_low"), "retest_zone_high": retest.get("retest_zone_high"),
        "retest_distance_atr": retest.get("retest_distance_atr"),
        "retest_wick_ratio": retest.get("retest_wick_ratio"),
        "retest_volume_ratio": retest.get("retest_volume_ratio"),
        "retest_quality_score": retest_score, "candidate_quality_score": candidate_quality_score,
        "confirmation_timestamp": retest.get("confirmation_timestamp"),
        "confirmation_body_ratio": retest.get("confirmation_body_ratio"),
        "retest_structural_extreme": retest.get("structural_extreme"),
        "retest_stop_reason": retest_stop_reason,
        "score": float(golden.get("score", 0) or 0),
        "last_updated": time.time(), "last_update": time.time(), "data_quality": "VALID_CLOSED_CANDLES",
        "liquidity": {"event": getattr(liq, "event", "UNKNOWN"), "direction": getattr(liq, "direction", "UNKNOWN"),
                      "level": getattr(liq, "level", None), "confidence": getattr(liq, "confidence", 0),
                      "reasons": list(getattr(liq, "reasons", []))},
        "order_block": ob, "order_block_state": ob_state, "fvg": fvg, "golden_zone": golden,
        "support_resistance": context.get("support_resistance", {"status": "UNKNOWN", "supports": [], "resistances": []}),
        "support_resistance_aligned": bool(context.get("support_resistance_aligned", False)),
        "volume_ratio": context.get("volume_ratio"), "volume_confirmed": bool(context.get("volume_confirmed")),
        "ema9": indicators.get("ema9"), "ema50": indicators.get("ema50"), "vwap": indicators.get("vwap"),
        "session_vwap": indicators.get("vwap"), "rsi": indicators.get("rsi"), "atr": indicators.get("atr"),
        "ema9_slope": indicators.get("ema9_slope_atr"), "vwap_position": indicators.get("vwap_position", "UNKNOWN"),
        "trend_direction": reg.direction, "zone_type": "DEMAND" if side == "BUY" else "SUPPLY",
        "zone_quality": golden.get("score"), "indicator_snapshot": indicators,
        "data_freshness": indicators.get("quality", "DATA_UNAVAILABLE"),
        "signal_direction": side, "market_intelligence": _intelligence,
        "trading_mode": trade_mode, "trade_mode": trade_mode,
        "market_phase": market_phase, "market_phase_reason": market_phase_reason,
        "market_phase_evidence": market_phase_evidence,
        "profit_mode": "RANGE_SCALP" if trade_mode == "SCALP" else "TREND_RIDE",
        "trade_mode_reason": trade_mode_reason, "trade_mode_evidence": trade_mode_evidence,
        "entry_behavior": "WAIT_FOR_CROSS_RETEST_PULLBACK", "entry_behavior_confidence": candidate_quality_score / 100.0,
        "entry_behavior_reasons": [reason, str(retest.get("reason") or "")], "entry_zone_low": location.get("zone_low"),
        "entry_zone_high": location.get("zone_high"), "adx": adx_value,
        "di_plus": indicators.get("di_plus"), "di_minus": indicators.get("di_minus"),
        "location_status": location.get("status"), "location_decision": location.get("status"),
        "location_distance_atr": location.get("distance_atr"), "location_reason": location.get("reason"),
        "location_evidence": location.get("evidence", []), "location_factor_count": location.get("factor_count", 0),
        "location_is_authority_not_strategy_replacement": True,
        "reversal": {"state": "DIAGNOSTIC_ONLY_NOT_USED_FOR_CROSS_ENTRY"},
        "continuation": {"state": "DIAGNOSTIC_ONLY_NOT_USED_FOR_CROSS_ENTRY"},
        "icons": {
            "regime": "📈" if reg.direction == "BULLISH" else "📉" if reg.direction == "BEARISH" else "⚪",
            "structure": "🧭" if context["structure"].get("confirmed") else "⚪",
            "liquidity": "💧" if getattr(liq, "event", "UNKNOWN") not in ("UNKNOWN", "NONE") else "⚪",
            "sweep": "🧲" if getattr(liq, "event", "UNKNOWN") in ("SWEEP", "GRAB") else "⚪",
            "ob": "🧱" if ob else "⚪", "fvg": "🟪" if fvg else "⚪",
            "golden_zone": "🌟" if golden.get("state") == "GOLDEN_CONFLUENCE" else "🟨" if golden.get("score", 0) >= 35 else "⚪",
            "volume": "📊" if context.get("volume_confirmed") else "⚪",
            "setup": "🎯" if state == "ENTRY_READY" else "🔄" if state in {"WAITING_FOR_RETEST", "WAITING_FOR_CONFIRMATION"} else "👁",
            "stop": "🛑" if location.get("structural_stop") else "⚪",
            "pullback": "✅" if retest.get("status") == "CONFIRMED" else "🟡" if retest.get("status") == "PENDING_TRIGGER" else "⚪",
            "status": "✅" if state == "ENTRY_READY" else "🟡" if state.startswith("WAITING") else "⛔" if state in {"REJECTED", "EXPIRED"} else "⚪",
        },
    }


def analyze_symbol_both(symbol: str, frame: pd.DataFrame, now_ms: Optional[int] = None,
                        side_hints: Optional[List[str]] = None) -> Dict[str, Any]:
    # Always test both hypotheses. RF/Scanner direction is a ranking hint only.
    hints = {str(v).upper() for v in (side_hints or []) if str(v).upper() in {"BUY", "SELL"}}
    results = [analyze_symbol(symbol, side, frame, now_ms=now_ms) for side in ("BUY", "SELL")]
    ready = [row for row in results if row.get("decision_state") == DecisionState.ENTRY_READY.value]
    if len(ready) > 1:
        selected = dict(max(ready, key=lambda row: (float(row.get("score", 0) or 0), float((row.get("golden_zone") or {}).get("score", 0) or 0))))
        selected.update({"decision_state": DecisionState.REJECTED.value, "entry_status": DecisionState.REJECTED.value,
                         "decision_reason": "conflicting_opposing_setups_require_resolution",
                         "rejection_reason": "conflicting_opposing_setups_require_resolution",
                         "rejection_reasons": ["both_buy_and_sell_hypotheses_entry_ready"],
                         "conflicting_directions": [row.get("side") for row in ready],
                         "structural_stop": None, "event_id": None,
                         "icons": {**(selected.get("icons") or {}), "status": "⛔", "setup": "⚠️", "stop": "⚪"}})
    else:
        selected = dict(max(results, key=lambda row: (
            bool(row.get("cross_status") == "CONFIRMED" and row.get("cross_direction") == ("BULLISH" if row.get("side") == "BUY" else "BEARISH")),
            _decision_priority(row), row.get("side") in hints
        )))
    selected["side_hints"] = sorted(hints)
    selected["side_hint_used_as_gate"] = False
    selected["side_analyses"] = {
        row.get("side"): {"state": row.get("decision_state"), "setup": row.get("decision_setup_type"),
                          "score": row.get("score"), "reason": row.get("decision_reason"),
                          "event_id": row.get("event_id"), "structural_stop": row.get("structural_stop")}
        for row in results
    }
    return selected

def update_unified_watchlist(memory: Dict[str, Any], fetch_frame,
                             max_items: int = 150, batch_size: int = 24, enrich=None) -> Dict[str, Dict[str, Any]]:
    """Rotate all discovery sources in bounded batches and analyze both BUY/SELL."""
    out = memory.setdefault("watchlist", {})
    items = _include_active_cross_event_candidates(memory, merge_candidates(memory))
    def candidate_rank(pair):
        key, item = pair
        prior = out.get(key, {}) if isinstance(out.get(key), dict) else {}
        def rank_number(value, default=0.0):
            try:
                number = float(value)
                return number if np.isfinite(number) else default
            except (TypeError, ValueError, OverflowError):
                return default
        state_bonus = {"ENTRY_READY": 4.0, "WAITING_FOR_CONFIRMATION": 2.8,
                       "WAITING_FOR_RETEST": 2.6, "WAITING_FOR_LOCATION": 2.2,
                       "REJECTED": 0.4, "EXPIRED": 0.0}.get(str(prior.get("decision_state", "")), 0.0)
        if str(prior.get("cross_status") or "").upper() == "CONFIRMED":
            state_bonus += 2.0
        location_bonus = {"EXCELLENT": 1.0, "GOOD": 0.7, "MODERATE": 0.4, "WAITING": 0.0}.get(
            str(prior.get("location_status") or "WAITING").upper(), 0.0)
        golden = prior.get("golden_zone") if isinstance(prior.get("golden_zone"), dict) else {}
        golden_score = max(0.0, min(100.0, rank_number(golden.get("score")))) / 100.0
        ob = prior.get("order_block") if isinstance(prior.get("order_block"), dict) else {}
        ob_distance = rank_number(ob.get("distance_atr"), 999.0)
        ob_near = max(0.0, 1.0 - min(1.5, max(0.0, ob_distance)) / 1.5)
        liq = prior.get("liquidity") if isinstance(prior.get("liquidity"), dict) else {}
        liquidity_quality = max(0.0, min(1.0, rank_number(liq.get("confidence")) / 100.0))
        analysis_priority = max(0.0, min(100.0, rank_number(prior.get("analysis_priority_score")))) / 100.0
        proximity = prior.get("ema9_vwap_proximity") if isinstance(prior.get("ema9_vwap_proximity"), dict) else {}
        proximity = dict(proximity)
        proximity_observed_at = rank_number(proximity.get("updated_at"), 0.0)
        proximity_observation_age = max(0.0, time.time() - proximity_observed_at) if proximity_observed_at else float("inf")
        proximity["observation_age_seconds"] = proximity_observation_age
        cross_direction = str(proximity.get("cross_any") or "").upper()
        selected_side = str(prior.get("side") or "").upper()
        expected_cross = "BULLISH" if selected_side == "BUY" else "BEARISH" if selected_side == "SELL" else ""
        # A previously observed cross remains rankable through its six-hour
        # lifecycle. The event queue, not the ephemeral proximity row, owns it.
        cross_age = rank_number(proximity.get("cross_age_seconds"), float("inf"))
        timeframe_seconds = rank_number(proximity.get("timeframe_seconds"), 900.0)
        cross_max_age = max(1.0, timeframe_seconds * CROSS_EVENT_MAX_AGE_BARS)
        cross_fresh = (
            0.0 <= cross_age <= cross_max_age
            and bool(proximity.get("cross_fresh", True))
        )
        # A confirmed EMA9/Session-VWAP event is now the primary lifecycle trigger.
        vwap_cross_priority = (
            0.65 if cross_fresh and cross_direction and cross_direction == expected_cross
            else -0.35 if cross_fresh and cross_direction and expected_cross and cross_direction != expected_cross
            else 0.0
        )
        if bool(proximity.get("cross_conflict")) and cross_fresh:
            vwap_cross_priority = -0.50
        elif (0.0 <= rank_number(proximity.get("observation_age_seconds"), float("inf")) <= 1800.0
              and str(proximity.get("state") or "").upper() in {"NEAR_CROSS", "CONVERGING"}):
            vwap_cross_priority = max(vwap_cross_priority, 0.12)
        discovery_score = max(0.0, min(100.0, rank_number(item.get("score")))) / 100.0
        updated = rank_number(prior.get("last_update", prior.get("last_updated", 0)))
        freshness = max(0.0, 1.0 - max(0.0, time.time() - updated) / 1800.0) if updated else 0.0
        # Re-rank using actual structural confluence/proximity from the previous analysis,
        # while rotating all symbols to prevent low-ranked candidates starving forever.
        priority = (state_bonus + location_bonus + 0.9 * golden_score + 0.55 * ob_near
                    + 0.20 * liquidity_quality + 0.20 * analysis_priority
                    + 0.20 * discovery_score + 0.20 * freshness
                    + vwap_cross_priority)
        return (priority, state_bonus, golden_score, float(item.get("score", 0) or 0), key)
    ordered = sorted(items.items(), key=candidate_rank, reverse=True)
    if not ordered:
        memory["unified_watchlist_last_update"] = time.time()
        return out
    limit = min(max(1, int(max_items)), len(ordered))
    candidates = ordered[:limit]
    cursor = int(memory.get("unified_watchlist_cursor", 0)) % len(candidates)
    count = min(max(1, int(batch_size)), len(candidates))
    selected = [candidates[(cursor + i) % len(candidates)] for i in range(count)]
    memory["unified_watchlist_cursor"] = (cursor + count) % len(candidates)
    for key, candidate in selected:
        try:
            frame = fetch_frame(candidate["exchange_symbol"])
        except Exception as exc:
            frame = None
            fetch_error = f"data_fetch_error:{type(exc).__name__}"
        else:
            fetch_error = "missing_or_invalid_market_data" if frame is None else None
        if frame is None:
            best = {"symbol": key, "exchange_symbol": candidate["exchange_symbol"], "side": "UNKNOWN",
                    "decision_state": "UNKNOWN", "entry_status": "UNKNOWN",
                    "decision_reason": fetch_error or "market_data_unavailable",
                    "rejection_reasons": [fetch_error or "market_data_unavailable"],
                    "data_quality": "DATA_UNAVAILABLE", "last_update": time.time(), "icons": {"status": "⚪"}}
        else:
            results = [analyze_symbol(candidate["exchange_symbol"], side, frame) for side in ("BUY", "SELL")]
            for result in results:
                if enrich is not None:
                    try:
                        enriched = enrich(frame, result.get("side"), result)
                        if isinstance(enriched, dict): result.update(enriched)
                    except Exception as exc:
                        result["gpp_engine_diagnostics"] = {"status": "PARTIAL", "reason": f"{type(exc).__name__}:{str(exc)[:100]}"}
                result["source"] = candidate.get("source", "discovery")
                result["sources"] = list(candidate.get("sources", []))
                result["discovery_score"] = candidate.get("score", 0)
                result["side_hints"] = list(candidate.get("sides", []))
            ready = [row for row in results if row.get("decision_state") == DecisionState.ENTRY_READY.value]
            confirmed_crosses = [
                row for row in results
                if str(row.get("cross_status") or "").upper() == "CONFIRMED"
                and str(row.get("cross_direction") or "").upper() == ("BULLISH" if row.get("side") == "BUY" else "BEARISH")
                and bool(row.get("event_id"))
            ]
            # Cross identity outranks generic side ranking even when its ADX or
            # location result is a rejection/wait. That rejected event must still
            # be written to the independent queue for audit and UI visibility.
            if len(confirmed_crosses) == 1:
                best = dict(confirmed_crosses[0])
                best["side_hint_used_as_gate"] = False
                best["side_selection_reason"] = "confirmed_cross_event_is_authoritative_even_when_not_ready"
            elif len(ready) > 1:
                best = dict(max(ready, key=lambda row: (float(row.get("score", 0) or 0), float((row.get("golden_zone") or {}).get("score", 0) or 0))))
                best.update({"decision_state": DecisionState.REJECTED.value, "entry_status": DecisionState.REJECTED.value,
                             "decision_reason": "conflicting_opposing_setups_require_resolution",
                             "rejection_reasons": ["both_buy_and_sell_hypotheses_entry_ready"],
                             "conflicting_directions": [row.get("side") for row in ready],
                             "structural_stop": None, "event_id": None,
                             "icons": {**(best.get("icons") or {}), "status": "⛔", "setup": "⚠️", "stop": "⚪"}})
            else:
                hints = set(candidate.get("sides", []))
                best = dict(max(results, key=lambda row: (_decision_priority(row), row.get("side") in hints)))
                best["side_hint_used_as_gate"] = False
                best["side_selection_reason"] = "both_directions_analyzed; discovery_side_is_soft_hint"
            best["side_analyses"] = {
                row.get("side"): {"state": row.get("decision_state"), "setup": row.get("decision_setup_type"),
                                  "score": row.get("score"), "reason": row.get("decision_reason"),
                                  "event_id": row.get("event_id"), "structural_stop": row.get("structural_stop"),
                                  "trend_support": (row.get("institutional_trend") or {}).get("supporting_check")}
                for row in results
            }
        previous = out.get(key, {})
        best["first_seen"] = previous.get("first_seen", time.time())
        best["discovery_sources"] = list(candidate.get("sources", []))
        best["discovery_score"] = float(candidate.get("score", 0) or 0)
        best["analysis_priority_score"] = round(_decision_priority(best)[0] * 10
            + float(best.get("score", 0) or 0) * 0.25
            + float((best.get("golden_zone") or {}).get("score", 0) or 0) * 0.15, 2)
        out[key] = {**previous, **best}
        # Cross Event is an independent lifecycle object; a later neutral scan
        # must not overwrite or erase the active cross/retest state on the symbol row.
        event_id = str(best.get("event_id") or "")
        event_queue = memory.setdefault("cross_event_watchlist", {})
        if best.get("cross_status") == "CONFIRMED" and event_id and best.get("side") in {"BUY", "SELL"}:
            prior_event = event_queue.get(event_id, {}) if isinstance(event_queue.get(event_id), dict) else {}
            same_symbol_events = [
                (old_id, old_event) for old_id, old_event in event_queue.items()
                if old_id != event_id and isinstance(old_event, dict)
                and canonical_symbol(old_event.get("symbol") or old_event.get("exchange_symbol")) == canonical_symbol(best.get("symbol"))
                and str(old_event.get("event_lifecycle_state") or "").upper()
                    not in {"CONSUMED", "EXPIRED", "INVALIDATED", "REJECTED"}
            ]
            for old_id, old_event in same_symbol_events:
                old_event.update({
                    "decision_state": "INVALIDATED", "entry_status": "INVALIDATED",
                    "event_lifecycle_state": "INVALIDATED",
                    "decision_reason": "superseded_by_newer_ema9_vwap_cross",
                    "final_rejection_reason": "superseded_by_newer_ema9_vwap_cross",
                })
            lifecycle_for_state = {
                "ENTRY_READY": "ENTRY_READY",
                "WAITING_FOR_RETEST": "WAITING_FOR_RETEST",
                "WAITING_FOR_CONFIRMATION": "WAITING_FOR_CONFIRMATION",
                "WAITING_FOR_LOCATION": "WAITING_FOR_LOCATION",
                "EXPIRED": "EXPIRED",
            }.get(str(best.get("decision_state") or "").upper(), "DISCOVERED")
            prior_lifecycle = str(prior_event.get("event_lifecycle_state") or "").upper()
            if prior_lifecycle == "CONSUMED":
                lifecycle_for_state = "CONSUMED"
            event_queue[event_id] = {
                **prior_event, **best,
                "event_id": event_id, "cross_event_id": event_id,
                "first_seen": prior_event.get("first_seen", time.time()),
                "event_lifecycle_state": lifecycle_for_state,
            }
        # The independent event queue is authoritative for the dashboard row.
        # This keeps the original cross identity visible when a later scanner
        # pass no longer sees a brand-new crossover on the latest candle.
        active_for_symbol = [
            event for event in event_queue.values()
            if isinstance(event, dict)
            and canonical_symbol(event.get("symbol") or event.get("exchange_symbol")) == canonical_symbol(key)
            and str(event.get("event_lifecycle_state") or "").upper()
                not in {"CONSUMED", "EXPIRED", "INVALIDATED", "REJECTED"}
        ]
        if active_for_symbol:
            active_for_symbol.sort(key=lambda event: (
                float(event.get("candidate_quality_score", 0) or 0),
                float(event.get("cross_candle_timestamp", 0) or 0),
            ), reverse=True)
            active_event = active_for_symbol[0]
            retained_fields = (
                "event_id", "cross_event_id", "cross_status", "cross_direction",
                "cross_candle_timestamp", "cross_age_bars", "cross_age_seconds",
                "cross_max_age_bars", "event_lifecycle_state", "retest_status",
                "retest_reason", "retest_type", "pullback_type", "retest_timestamp",
                "retest_level", "retest_zone_low", "retest_zone_high",
                "retest_distance_atr", "retest_quality_score", "candidate_quality_score",
                "confirmation_timestamp", "confirmation_body_ratio", "structural_stop",
                "decision_state", "decision_reason", "entry_status",
            )
            for field in retained_fields:
                if field in active_event:
                    out[key][field] = active_event[field]
    now = time.time()
    now_ms = int(now * 1000)
    event_queue = memory.setdefault("cross_event_watchlist", {})
    if isinstance(event_queue, dict):
        for event_id, event in list(event_queue.items()):
            if not isinstance(event, dict):
                event_queue.pop(event_id, None)
                continue
            if str(event.get("event_lifecycle_state") or "").upper() == "CONSUMED":
                continue
            try:
                cross_ts = int(event.get("cross_candle_timestamp") or 0)
                timeframe_ms = int(float(event.get("indicator_snapshot", {}).get("timeframe_seconds", TIMEFRAME_SECONDS)) * 1000)
                age_bars = max(0, int((now_ms - (cross_ts + timeframe_ms)) // timeframe_ms)) if cross_ts > 0 else CROSS_EVENT_MAX_AGE_BARS + 1
                stale = cross_ts <= 0 or age_bars > CROSS_EVENT_MAX_AGE_BARS
                event["cross_age_bars"] = age_bars
                event["cross_max_age_bars"] = CROSS_EVENT_MAX_AGE_BARS
            except (TypeError, ValueError, AttributeError):
                stale = True
                age_bars = CROSS_EVENT_MAX_AGE_BARS + 1
            if stale:
                event["decision_state"] = "EXPIRED"
                event["entry_status"] = "EXPIRED"
                event["event_lifecycle_state"] = "EXPIRED"
                event["decision_reason"] = "cross_event_expired_after_24_closed_candles"
        # The durable trade journal is the long-term idempotency authority. Keep
        # the in-memory event queue bounded: retain active events, but age out
        # terminal Demo/Live lifecycle records after one day and cap leftovers.
        terminal = []
        for event_id, event in event_queue.items():
            if not isinstance(event, dict):
                terminal.append((0.0, event_id))
                continue
            lifecycle = str(event.get("event_lifecycle_state") or "").upper()
            if lifecycle in {"CONSUMED", "EXPIRED", "INVALIDATED", "REJECTED"}:
                seen_at = float(event.get("last_update", event.get("first_seen", 0.0)) or 0.0)
                terminal.append((seen_at, event_id))
        retention_cutoff = now - 86_400.0
        for seen_at, event_id in terminal:
            if seen_at <= 0 or seen_at < retention_cutoff:
                event_queue.pop(event_id, None)
        if len(event_queue) > 2000:
            terminal = sorted(
                ((float(event.get("last_update", event.get("first_seen", 0.0)) or 0.0), event_id)
                 for event_id, event in event_queue.items()
                 if isinstance(event, dict)
                 and str(event.get("event_lifecycle_state") or "").upper() in {"CONSUMED", "EXPIRED", "INVALIDATED", "REJECTED"}),
                key=lambda item: item[0],
            )
            for _, event_id in terminal[:max(0, len(event_queue) - 2000)]:
                event_queue.pop(event_id, None)
    protected = {"ENTRY_READY", "WAITING_FOR_RETEST", "WAITING_FOR_CONFIRMATION", "WAITING_FOR_LOCATION", "NO_CHASE"}
    for key, value in list(out.items()):
        age = now - float(value.get("last_update", value.get("last_updated", now)) or now)
        if age > 1800 and value.get("decision_state") not in protected:
            out.pop(key, None)
    memory["unified_watchlist_last_update"] = now
    memory["unified_watchlist_last_batch_count"] = len(selected)
    memory["unified_watchlist_source_count"] = len(items)
    return out
