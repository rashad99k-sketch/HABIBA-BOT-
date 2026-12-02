"""Institutional, execution-free decision layer for RORO M15.

The module deliberately returns evidence-rich decisions and never submits orders.
All structural confirmations use completed candles only. The existing execution
engine remains the only order authority.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
import hashlib
import math
from typing import Any, Dict, Optional, Tuple

import pandas as pd

from location_authority import validate_location_zone


MAX_BOS_AGE_BARS = 12
MAX_RETEST_WAIT_BARS = 8
MAX_TRIGGER_WAIT_BARS = 3


class DecisionState(str, Enum):
    ENTRY_READY = "ENTRY_READY"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
    WAITING_FOR_RETEST = "WAITING_FOR_RETEST"
    NO_CHASE = "NO_CHASE"
    SHADOW_ONLY = "SHADOW_ONLY"
    INVALIDATED = "INVALIDATED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"


class SetupType(str, Enum):
    LIQUIDITY_SWEEP_REVERSAL = "LIQUIDITY_SWEEP_REVERSAL"
    FAILED_AUCTION_REVERSAL = "FAILED_AUCTION_REVERSAL"
    EXHAUSTION_REVERSAL = "EXHAUSTION_REVERSAL"
    TREND_CONTINUATION_RETEST = "TREND_CONTINUATION_RETEST"
    ACCEPTANCE_CONTINUATION = "ACCEPTANCE_CONTINUATION"


@dataclass(frozen=True)
class InstitutionalDecision:
    state: str
    setup_type: str
    side: str
    reason: str
    evidence: Tuple[str, ...] = ()
    rejection_reasons: Tuple[str, ...] = ()
    event_id: str = ""
    origin_timestamp: Optional[int] = None
    invalidation_level: Optional[float] = None
    structural_stop: Optional[float] = None
    score: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _valid_frame(df: pd.DataFrame) -> bool:
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    if not isinstance(df, pd.DataFrame) or len(df) < 8 or not required.issubset(df.columns):
        return False
    return df.loc[:, sorted(required)].notna().all().all() and df.timestamp.is_monotonic_increasing


def _atr(df: pd.DataFrame, period: int = 14) -> float:
    prev = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - prev).abs(), (df.low - prev).abs()], axis=1).max(axis=1)
    value = tr.rolling(period).mean().iloc[-1]
    return float(value) if pd.notna(value) and float(value) > 0 else float("nan")

def _trend_confirmation_context(df: pd.DataFrame) -> Dict[str, float]:
    """Closed-candle trend filters adapted from the standalone strategy."""
    close = df.close.astype(float)
    e50 = close.ewm(span=50, adjust=False, min_periods=50).mean()
    e200 = close.ewm(span=200, adjust=False, min_periods=200).mean()
    session_id = (df.timestamp.astype("int64") // 86_400_000)
    typical = (df.open + df.high + df.low + df.close) / 4.0
    volume = df.volume.astype(float)
    session_vwap = ((typical * volume).groupby(session_id).cumsum()
                    / volume.groupby(session_id).cumsum().replace(0, float("nan")))
    up = df.high.diff()
    down = -df.low.diff()
    plus_dm = pd.Series(0.0, index=df.index)
    minus_dm = pd.Series(0.0, index=df.index)
    plus_dm[(up > down) & (up > 0)] = up[(up > down) & (up > 0)]
    minus_dm[(down > up) & (down > 0)] = down[(down > up) & (down > 0)]
    tr = pd.concat([df.high - df.low, (df.high - df.close.shift(1)).abs(),
                    (df.low - df.close.shift(1)).abs()], axis=1).max(axis=1)
    smooth_tr = tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    plus_di = 100.0 * plus_dm.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean() / smooth_tr.replace(0, float("nan"))
    minus_di = 100.0 * minus_dm.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean() / smooth_tr.replace(0, float("nan"))
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, float("nan"))
    adx = dx.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    momentum = close.pct_change(5) * 100.0
    return {
        "ema50": float(e50.iloc[-1]) if pd.notna(e50.iloc[-1]) else float("nan"),
        "ema200": float(e200.iloc[-1]) if pd.notna(e200.iloc[-1]) else float("nan"),
        "vwap": float(session_vwap.iloc[-1]) if pd.notna(session_vwap.iloc[-1]) else float("nan"),
        "adx": float(adx.iloc[-1]) if pd.notna(adx.iloc[-1]) else float("nan"),
        "di_plus": float(plus_di.iloc[-1]) if pd.notna(plus_di.iloc[-1]) else float("nan"),
        "di_minus": float(minus_di.iloc[-1]) if pd.notna(minus_di.iloc[-1]) else float("nan"),
        "momentum_pct": float(momentum.iloc[-1]) if pd.notna(momentum.iloc[-1]) else float("nan"),
    }


def cross_precedes_retest(cross_timestamp: Any, retest_timestamp: Any) -> bool:
    """A closed EMA9/VWAP cross must occur before or on the structural retest candle."""
    try:
        cross_ts = int(cross_timestamp)
        retest_ts = int(retest_timestamp)
        return cross_ts > 0 and retest_ts > 0 and cross_ts <= retest_ts
    except (TypeError, ValueError, OverflowError):
        return False


def confirmed_ema9_session_vwap_cross(
    df: pd.DataFrame, side: str, max_age_bars: int = 12
) -> Dict[str, Any]:
    """Confirm a recent EMA9/UTC-session-VWAP cross on closed candles.

    VWAP uses OHLC4 and resets at 00:00 UTC for 24/7 crypto markets. EMA50 is
    returned as advisory context only; it never vetoes a confirmed cross.
    """
    direction = str(side or "").upper()
    if direction not in {"BUY", "SELL"}:
        return {"confirmed": False, "reason": "invalid_side"}
    if not _valid_frame(df) or len(df) < 20:
        return {"confirmed": False, "reason": "insufficient_closed_data"}
    try:
        age_limit = int(max_age_bars)
    except (TypeError, ValueError, OverflowError):
        return {"confirmed": False, "reason": "invalid_cross_age_limit"}
    if age_limit < 1:
        return {"confirmed": False, "reason": "invalid_cross_age_limit"}

    x = df.copy().sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    close = pd.to_numeric(x.close, errors="coerce").astype(float)
    volume = pd.to_numeric(x.volume, errors="coerce").astype(float)
    typical = (
        pd.to_numeric(x.open, errors="coerce").astype(float)
        + pd.to_numeric(x.high, errors="coerce").astype(float)
        + pd.to_numeric(x.low, errors="coerce").astype(float)
        + close
    ) / 4.0
    session_id = pd.to_numeric(x.timestamp, errors="coerce").astype("int64") // 86_400_000
    cumulative_volume = volume.groupby(session_id).cumsum()
    vwap = (typical * volume).groupby(session_id).cumsum() / cumulative_volume.replace(0, float("nan"))
    ema9 = close.ewm(span=9, adjust=False, min_periods=9).mean()
    spread = ema9 - vwap
    if not (math.isfinite(float(spread.iloc[-1])) and pd.notna(vwap.iloc[-1])):
        return {"confirmed": False, "reason": "ema9_or_vwap_unavailable"}
    current_aligned = float(spread.iloc[-1]) > 0 if direction == "BUY" else float(spread.iloc[-1]) < 0
    if not current_aligned:
        return {"confirmed": False, "reason": "ema9_vwap_not_directionally_aligned"}

    start = max(1, len(x) - age_limit)
    cross_idx = None
    for i in range(len(x) - 1, start - 1, -1):
        # A UTC session reset is an anchor change, not a tradable EMA/VWAP cross.
        if int(session_id.iloc[i]) != int(session_id.iloc[i - 1]):
            continue
        previous = float(spread.iloc[i - 1])
        current = float(spread.iloc[i])
        crossed = (previous <= 0 < current) if direction == "BUY" else (previous >= 0 > current)
        if crossed:
            cross_idx = i
            break
    if cross_idx is None:
        return {
            "confirmed": False, "reason": "no_recent_closed_ema9_session_vwap_cross",
            "ema9": float(ema9.iloc[-1]), "vwap": float(vwap.iloc[-1]),
        }

    ema50 = close.ewm(span=50, adjust=False, min_periods=50).mean()
    ema50_value = float(ema50.iloc[-1]) if pd.notna(ema50.iloc[-1]) else float("nan")
    ema50_context = (
        "ABOVE" if math.isfinite(ema50_value) and float(close.iloc[-1]) > ema50_value
        else "BELOW" if math.isfinite(ema50_value) and float(close.iloc[-1]) < ema50_value
        else "NEUTRAL" if math.isfinite(ema50_value) else "UNKNOWN"
    )
    return {
        "confirmed": True, "reason": "closed_ema9_session_vwap_cross_confirmed",
        "cross_timestamp": int(x.timestamp.iloc[cross_idx]),
        "cross_age_bars": int(len(x) - 1 - cross_idx),
        "ema9": float(ema9.iloc[-1]), "vwap": float(vwap.iloc[-1]),
        "spread": float(spread.iloc[-1]), "ema50": ema50_value,
        "ema50_context": ema50_context,
        "session_anchor": "UTC_00:00",
        "source": "OHLC4",
    }


def _event_id(symbol: str, side: str, setup: str, ts: Any) -> str:
    raw = f"{symbol}|{side}|{setup}|{int(ts)}".encode()
    return hashlib.sha256(raw).hexdigest()[:24]


def _location_event_id(symbol: str, side: str, zone_name: str,
                       zone_timestamp: Any, structure_timestamp: Any) -> str:
    """Deduplicate one structural event at one zone, but allow a genuinely new BOS/sweep."""
    raw = (
        f"{symbol}|{side}|LOCATION|{zone_name}|"
        f"{int(zone_timestamp)}|{int(structure_timestamp)}"
    ).encode()
    return hashlib.sha256(raw).hexdigest()[:24]


def _closed(df: pd.DataFrame, now_ms: Optional[int] = None, timeframe_ms: int = 900_000) -> pd.DataFrame:
    if not _valid_frame(df):
        return pd.DataFrame()
    x = df.copy().sort_values("timestamp").drop_duplicates("timestamp")
    if now_ms is not None:
        x = x[x.timestamp + timeframe_ms <= int(now_ms)]
    return x.reset_index(drop=True)


class StructuralStopLossEngine:
    @staticmethod
    def calculate(side: str, setup_type: str, entry: float, extreme: float, atr: float,
                  tick_size: Optional[float] = None, max_risk_pct: Optional[float] = None,
                  buffer_atr: float = 0.30, min_stop_distance_atr: float = 0.50) -> Tuple[Optional[float], str]:
        """Place the stop beyond the actual invalidation extreme, not inside its noise band.

        The buffer is volatility-scaled. If the resulting structural distance is too
        small, reject the setup rather than tightening the stop to force an entry.
        Risk sizing remains responsible for reducing quantity or rejecting a wide stop.
        """
        side = str(side).upper()
        try:
            values = (float(entry), float(extreme), float(atr), float(buffer_atr), float(min_stop_distance_atr))
            if side not in {"BUY", "SELL"} or not all(math.isfinite(v) for v in values):
                return None, "invalid_stop_inputs"
            entry, extreme, atr, buffer_atr, min_stop_distance_atr = values
            if entry <= 0 or atr <= 0 or buffer_atr <= 0 or min_stop_distance_atr < 0:
                return None, "invalid_stop_inputs"
            if tick_size is not None and (not math.isfinite(float(tick_size)) or float(tick_size) <= 0):
                return None, "invalid_stop_tick_size"
            if max_risk_pct is not None and (not math.isfinite(float(max_risk_pct)) or float(max_risk_pct) <= 0):
                return None, "invalid_stop_risk_limit"
        except (TypeError, ValueError, OverflowError):
            return None, "invalid_stop_inputs"

        # Match the source strategy's 0.30 ATR structural buffer and 0.05% price floor.
        # The independent spread gate remains active before order submission.
        buffer = max(atr * buffer_atr, abs(entry) * 0.0005)
        stop = extreme - buffer if side == "BUY" else extreme + buffer
        if tick_size is not None:
            tick = float(tick_size)
            stop = math.floor(stop / tick) * tick if side == "BUY" else math.ceil(stop / tick) * tick
        if (side == "BUY" and stop >= entry) or (side == "SELL" and stop <= entry):
            return None, "stop_wrong_side"

        distance_atr = abs(entry - stop) / atr
        if distance_atr < min_stop_distance_atr:
            return None, "stop_inside_atr_noise_band"
        risk_pct = abs(entry - stop) / entry * 100.0
        if max_risk_pct is not None and risk_pct > float(max_risk_pct):
            return None, "structural_risk_exceeds_limit"
        return stop, (
            f"structural_stop:{setup_type}:distance_atr={distance_atr:.3f}:"
            f"buffer_atr={buffer / atr:.3f}:risk_pct={risk_pct:.4f}"
        )


def _confirmed_pivots(df: pd.DataFrame, end: Optional[int] = None, left_right: int = 2):
    """Return pivot indices/values only when their right-side candles are present."""
    highs, lows = [], []
    stop = len(df) if end is None else min(len(df), int(end))
    n = max(1, int(left_right))
    for i in range(n, max(n, stop - n)):
        if i + n >= stop:
            break
        h = float(df.high.iloc[i]); lo = float(df.low.iloc[i])
        if h > float(df.high.iloc[i-n:i].max()) and h >= float(df.high.iloc[i+1:i+n+1].max()):
            highs.append((i, h))
        if lo < float(df.low.iloc[i-n:i].min()) and lo <= float(df.low.iloc[i+1:i+n+1].min()):
            lows.append((i, lo))
    return highs, lows


def _zone_retest_candidates(context: Dict[str, Any], fallback_level: float, atr: float, side: str):
    # Fourth value is the timestamp when the zone became knowable to the strategy.
    direction = str(side or "").upper()
    # Location-first mode forbids a naked BOS level from substituting for an institutional zone.
    location_first = bool(context.get("location_first_required"))
    levels = [] if location_first else [(float(fallback_level), float(fallback_level), "BOS_LEVEL", None)]
    ob = context.get("order_block")
    if isinstance(ob, dict):
        try:
            # An OB only becomes actionable after its confirming displacement.
            # Strict mode also verifies the OB's actual directional definition.
            available_ts = ob.get("impulse_timestamp", ob.get("timestamp"))
            if location_first:
                expected_definition = "BULLISH_LOW_TO_OPEN" if direction == "BUY" else "BEARISH_OPEN_TO_HIGH"
                zone_definition = str(ob.get("zone_definition") or "").upper()
                ob_direction = str(ob.get("direction") or "").upper()
                expected_direction = "BULLISH" if direction == "BUY" else "BEARISH"
                if zone_definition != expected_definition and ob_direction != expected_direction:
                    raise ValueError("order_block_direction_unconfirmed")
            levels.append((float(ob["low"]), float(ob["high"]), "ORDER_BLOCK",
                           int(available_ts) if available_ts is not None else None))
        except (KeyError, TypeError, ValueError):
            pass
    fvg = context.get("fvg")
    if isinstance(fvg, dict) and fvg.get("status") not in ("INVALIDATED", "FULLY_FILLED"):
        try:
            available_ts = fvg.get("timestamp")
            if location_first:
                expected_direction = "BULLISH" if direction == "BUY" else "BEARISH"
                if str(fvg.get("direction") or "").upper() != expected_direction:
                    raise ValueError("fvg_direction_mismatch")
            levels.append((float(fvg["lower"]), float(fvg["upper"]), "FVG",
                           int(available_ts) if available_ts is not None else None))
        except (KeyError, TypeError, ValueError):
            pass

    # Consume only the zone that is structurally aligned with the proposed side.
    # confirmed_at_timestamp prevents using a pivot before its right-side bars closed.
    sr = context.get("support_resistance")
    expected_type = "SUPPORT" if direction == "BUY" else "RESISTANCE" if direction == "SELL" else ""
    sr_key = "supports" if direction == "BUY" else "resistances" if direction == "SELL" else ""
    if expected_type and isinstance(sr, dict):
        zones = sr.get(sr_key, [])
        if isinstance(zones, list):
            for zone in zones:
                if not isinstance(zone, dict):
                    continue
                try:
                    zone_type = str(zone.get("type") or "").upper()
                    status = str(zone.get("status") or "").upper()
                    low, high = float(zone.get("low")), float(zone.get("high"))
                    strength = float(zone.get("strength", 0) or 0)
                    distance = float(zone.get("distance_atr", float("inf")))
                    available_ts = int(zone["confirmed_at_timestamp"])
                    if (zone_type != expected_type or status != "CONFIRMED"
                            or not (0 < low < high) or strength < 5.0
                            or not math.isfinite(distance) or distance > 1.5
                            or available_ts <= 0):
                        continue
                    levels.append((low, high, expected_type, available_ts))
                except (KeyError, TypeError, ValueError, OverflowError):
                    continue
    if location_first:
        # The central authority applies the same side/quality/freshness/no-chase
        # policy for every entry engine; this module remains execution-free.
        actionable = []
        latest_ts = int(context.get("latest_timestamp", 0) or 0)
        timeframe_ms = int(context.get("timeframe_ms", 900_000) or 900_000)
        reference_price = context.get("reference_price")
        max_distance_atr = float(context.get("max_location_distance_atr", 1.5) or 1.5)
        for low, high, name, available_ts in levels:
            if name == "ORDER_BLOCK":
                metadata = dict(ob or {})
            elif name == "FVG":
                metadata = dict(fvg or {})
            else:
                sr_zones = (sr or {}).get("supports" if name == "SUPPORT" else "resistances", [])
                metadata = {}
                for sr_zone in sr_zones:
                    if not isinstance(sr_zone, dict):
                        continue
                    try:
                        if (float(sr_zone.get("low", 0) or 0) == low
                                and float(sr_zone.get("high", 0) or 0) == high):
                            metadata = dict(sr_zone)
                            break
                    except (TypeError, ValueError):
                        continue
            metadata.update({
                "kind": name, "low": low, "high": high,
                "available_timestamp": available_ts,
            })
            validation = validate_location_zone(
                metadata, direction, reference_price, atr, latest_ts, timeframe_ms,
                max_age_bars=48, max_distance_atr=max_distance_atr,
            )
            if validation.get("valid"):
                actionable.append((low, high, name, available_ts))
        return actionable
    return levels


def _find_failed_auction(x: pd.DataFrame, side: str, atr: float, lookback: int = 12):
    """Find a recent failed acceptance outside a previously confirmed swing level.

    BUY: at least one closed candle accepts below prior sell-side reference, then
    price closes back above it within three bars. SELL is mirrored.
    """
    if len(x) < 30 or not math.isfinite(atr) or atr <= 0:
        return None
    start = max(20, len(x) - max(4, int(lookback)))
    for breach_idx in range(len(x) - 2, start - 1, -1):
        prior_highs, prior_lows = _confirmed_pivots(x, end=breach_idx, left_right=2)
        refs = prior_lows if side == "BUY" else prior_highs
        if not refs:
            continue
        breach = x.iloc[breach_idx]
        # Test recent confirmed levels from newest to oldest. Reject a reference
        # if price has moved too far beyond it; that is not a controlled failed auction.
        for ref_idx, level in reversed(refs):
            if breach_idx - ref_idx > 40:
                continue
            if side == "BUY":
                excursion = float(level) - float(breach.close)
                outside = excursion >= 0.05 * atr and excursion <= 2.0 * atr
            else:
                excursion = float(breach.close) - float(level)
                outside = excursion >= 0.05 * atr and excursion <= 2.0 * atr
            if not outside:
                continue
            reclaim_end = min(len(x) - 1, breach_idx + 3)
            for reclaim_idx in range(breach_idx + 1, reclaim_end + 1):
                window = x.iloc[breach_idx:reclaim_idx]
                closes_outside = sum(float(c.close) < float(level) if side == "BUY" else float(c.close) > float(level)
                                     for _, c in window.iterrows())
                if closes_outside > 2:
                    break
                reclaim_close = float(x.close.iloc[reclaim_idx])
                reclaimed = reclaim_close > float(level) if side == "BUY" else reclaim_close < float(level)
                if reclaimed:
                    candle = x.iloc[reclaim_idx]
                    directional = float(candle.close) > float(candle.open) if side == "BUY" else float(candle.close) < float(candle.open)
                    if not directional:
                        continue
                    extreme_slice = x.iloc[breach_idx:reclaim_idx + 1]
                    if side == "BUY":
                        extreme_idx = breach_idx + int(extreme_slice.low.to_numpy().argmin())
                    else:
                        extreme_idx = breach_idx + int(extreme_slice.high.to_numpy().argmax())
                    return {"level": float(level), "breach_idx": breach_idx,
                            "reclaim_idx": reclaim_idx, "extreme_idx": extreme_idx}
    return None


class ReversalEngine:
    """Sequence-based reversal engine: prior liquidity -> sweep/reclaim -> MSS -> later retest -> trigger.

    A single wick, green/red candle or previous-bar break cannot independently authorize an entry.
    """

    def analyze(self, symbol: str, side: str, frame: pd.DataFrame,
                liquidity_level: Optional[float] = None, now_ms: Optional[int] = None,
                context: Optional[Dict[str, Any]] = None) -> InstitutionalDecision:
        x = _closed(frame, now_ms)
        side = str(side).upper()
        if side not in {"BUY", "SELL"} or len(x) < 55:
            return InstitutionalDecision(DecisionState.REJECTED.value, "UNKNOWN", side, "insufficient_closed_data", rejection_reasons=("insufficient_closed_data",))
        context = context or {}
        setup_name = "LIQUIDITY_SWEEP_REVERSAL"
        atr = _atr(x)
        if not math.isfinite(atr):
            return InstitutionalDecision(DecisionState.REJECTED.value, "UNKNOWN", side, "atr_unavailable", rejection_reasons=("atr_unavailable",))
        liq = context.get("liquidity")
        liq_event = getattr(liq, "event", "UNKNOWN")
        liq_direction = getattr(liq, "direction", "NEUTRAL")
        liq_level = liquidity_level if liquidity_level is not None else getattr(liq, "level", None)
        expected_dir = "BULLISH" if side == "BUY" else "BEARISH"
        failed_auction = None
        if liq_event not in {"SWEEP", "GRAB"} or liq_direction != expected_dir or liq_level is None:
            failed_auction = _find_failed_auction(x, side, atr)
            if failed_auction is None:
                return InstitutionalDecision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup_name, side,
                                             "waiting_for_sweep_or_failed_auction", rejection_reasons=("valid_sweep_or_failed_auction_not_confirmed",))
            liq_event = "FAILED_AUCTION"
            liq_direction = expected_dir
            liq_level = failed_auction["level"]
            event_idx = int(failed_auction["reclaim_idx"])
            sweep_idx = int(failed_auction["extreme_idx"])
            setup_name = "FAILED_AUCTION_REVERSAL"
        else:
            level = float(liq_level)
            timestamps = pd.to_numeric(x.timestamp, errors="coerce").astype("int64").tolist()
            event_ts = getattr(liq, "candle_timestamp", None)
            event_idx = max((i for i, ts in enumerate(timestamps) if event_ts is not None and ts <= int(event_ts)), default=-1)
            if event_idx < 3 or event_idx >= len(x) - 2:
                return InstitutionalDecision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup_name, side,
                                             "waiting_for_post_sweep_structure", rejection_reasons=("post_sweep_window_not_ready",))
            # SWEEP timestamp points to the following confirmation candle; GRAB timestamp
            # points to the actual grab candle itself.
            sweep_idx = max(0, event_idx - 1) if liq_event == "SWEEP" else event_idx
            setup_name = "LIQUIDITY_SWEEP_REVERSAL"
        level = float(liq_level)
        if event_idx < 3 or event_idx >= len(x) - 2:
            return InstitutionalDecision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup_name, side,
                                         "waiting_for_post_liquidity_structure", rejection_reasons=("post_liquidity_window_not_ready",))
        sweep_extreme = (float(x.low.iloc[sweep_idx]) if side == "BUY" else float(x.high.iloc[sweep_idx]))
        # A close through the far side after the sweep invalidates the reversal premise.
        post = x.iloc[event_idx + 1:]
        invalidated = bool((post.close < sweep_extreme).any()) if side == "BUY" else bool((post.close > sweep_extreme).any())
        if invalidated:
            return InstitutionalDecision(DecisionState.INVALIDATED.value, setup_name, side,
                                         "sweep_extreme_invalidated", rejection_reasons=("sweep_extreme_invalidated",))
        structure_end = (int(failed_auction["breach_idx"]) + 1) if failed_auction else (event_idx + 1)
        prior_highs, prior_lows = _confirmed_pivots(x, end=structure_end, left_right=2)
        if side == "BUY":
            structural_level = next((v for i, v in reversed(prior_highs) if i < structure_end), None)
        else:
            structural_level = next((v for i, v in reversed(prior_lows) if i < structure_end), None)
        if structural_level is None:
            return InstitutionalDecision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup_name, side,
                                         "waiting_for_confirmed_swing_reference", rejection_reasons=("no_confirmed_pre_event_swing",))
        bos_idx = None
        for j in range(event_idx + 1, len(x)):
            close = float(x.close.iloc[j])
            if (side == "BUY" and close > structural_level) or (side == "SELL" and close < structural_level):
                bos_idx = j
                break
        if bos_idx is None:
            event_evidence = ("failed_auction", "outside_acceptance_failed", "reclaim") if failed_auction else ("sweep", "reclaim")
            return InstitutionalDecision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup_name, side,
                                         "waiting_for_closed_mss_after_liquidity_event", event_evidence, ("closed_mss_pending",),
                                         _event_id(symbol, side, setup_name, int(x.timestamp.iloc[sweep_idx])),
                                         int(x.timestamp.iloc[sweep_idx]), level, None, 35.0)
        if len(x) - 1 - bos_idx > MAX_BOS_AGE_BARS:
            return InstitutionalDecision(
                DecisionState.EXPIRED.value, setup_name, side, "mss_retest_window_expired",
                rejection_reasons=("mss_older_than_max_entry_window",),
                event_id=_event_id(symbol, side, setup_name, int(x.timestamp.iloc[sweep_idx])),
                origin_timestamp=int(x.timestamp.iloc[sweep_idx]), invalidation_level=level,
            )
        # A retest must occur on a candle AFTER the MSS candle, followed by a later trigger candle.
        zones = _zone_retest_candidates(context, float(structural_level), atr, side)
        if context.get("location_first_required") and not zones:
            return InstitutionalDecision(
                DecisionState.WAITING_FOR_RETEST.value, setup_name, side,
                "waiting_for_fresh_institutional_location",
                ("sweep_or_failed_auction", "closed_mss"),
                ("no_fresh_nearby_order_block_or_fvg",),
                _event_id(symbol, side, setup_name, int(x.timestamp.iloc[sweep_idx])),
                int(x.timestamp.iloc[sweep_idx]), level, None, 60.0,
            )
        retest_idx = None; retest_zone = ""; retest_zone_ts = None
        retest_zone_low = retest_zone_high = None
        for r in range(bos_idx + 1, min(len(x) - 1, bos_idx + MAX_RETEST_WAIT_BARS + 1)):
            candle = x.iloc[r]
            candle_ts = int(candle.timestamp)
            for zlow, zhigh, zname, available_ts in zones:
                if available_ts is not None and candle_ts <= int(available_ts):
                    continue  # prevent using a zone that formed after the alleged retest
                touched = float(candle.low) <= zhigh + 0.15 * atr and float(candle.high) >= zlow - 0.15 * atr
                held = float(candle.close) > zlow if side == "BUY" else float(candle.close) < zhigh
                if touched and held:
                    retest_idx, retest_zone = r, zname
                    retest_zone_ts = available_ts
                    retest_zone_low, retest_zone_high = float(zlow), float(zhigh)
                    break
            if retest_idx is not None:
                break
        if retest_idx is None:
            state = DecisionState.WAITING_FOR_RETEST.value
            missing = ("post_mss_retest_pending",)
            event_evidence = ("failed_auction", "outside_acceptance_failed", "reclaim", "closed_mss") if failed_auction else ("sweep", "reclaim", "closed_mss")
            return InstitutionalDecision(state, setup_name, side, "waiting_for_post_mss_retest",
                                         event_evidence, missing,
                                         _event_id(symbol, side, setup_name, int(x.timestamp.iloc[sweep_idx])),
                                         int(x.timestamp.iloc[sweep_idx]), level, None, 65.0)
        if len(x) - 1 - retest_idx > MAX_TRIGGER_WAIT_BARS:
            return InstitutionalDecision(
                DecisionState.EXPIRED.value, setup_name, side, "post_mss_retest_trigger_expired",
                rejection_reasons=("trigger_not_confirmed_within_retest_window",),
                event_id=_event_id(symbol, side, setup_name, int(x.timestamp.iloc[sweep_idx])),
                origin_timestamp=int(x.timestamp.iloc[sweep_idx]), invalidation_level=level,
            )
        last = x.iloc[-1]; retest = x.iloc[retest_idx]
        if side == "BUY":
            trigger = float(last.close) > float(retest.high) and float(last.close) > float(last.open)
            extreme = min(sweep_extreme, float(retest.low))
        else:
            trigger = float(last.close) < float(retest.low) and float(last.close) < float(last.open)
            extreme = max(sweep_extreme, float(retest.high))
        if not trigger:
            event_evidence = ("failed_auction", "outside_acceptance_failed", "reclaim", "closed_mss", f"retest:{retest_zone}") if failed_auction else ("sweep", "reclaim", "closed_mss", f"retest:{retest_zone}")
            return InstitutionalDecision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup_name, side,
                                         "waiting_for_retest_trigger_close", event_evidence,
                                         ("directional_trigger_pending",), _event_id(symbol, side, setup_name, int(x.timestamp.iloc[sweep_idx])),
                                         int(x.timestamp.iloc[sweep_idx]), level, None, 80.0)
        stop_anchor = extreme
        if retest_zone_low is not None and retest_zone_high is not None:
            stop_anchor = min(stop_anchor, retest_zone_low) if side == "BUY" else max(stop_anchor, retest_zone_high)
        stop, stop_reason = StructuralStopLossEngine.calculate(side, setup_name, float(last.close), stop_anchor, atr)
        if stop is None:
            return InstitutionalDecision(DecisionState.REJECTED.value, setup_name, side,
                                         stop_reason, rejection_reasons=(stop_reason,))
        if failed_auction:
            evidence = ("failed_auction", "outside_acceptance_failed", "reclaim", "closed_mss",
                        f"post_mss_retest:{retest_zone}", "directional_trigger",
                        f"retested_zone_bounds:{retest_zone_low:.12g}:{retest_zone_high:.12g}",
                        f"retest_timestamp:{int(x.timestamp.iloc[retest_idx])}")
        else:
            evidence = ("prior_liquidity_pool", "sweep", "reclaim", "closed_mss",
                        f"post_mss_retest:{retest_zone}", "directional_trigger",
                        f"retested_zone_bounds:{retest_zone_low:.12g}:{retest_zone_high:.12g}",
                        f"retest_timestamp:{int(x.timestamp.iloc[retest_idx])}")
        ts = int(x.timestamp.iloc[sweep_idx])
        score = 75.0 + (10.0 if context.get("volume_confirmed") else 0.0) + (5.0 if context.get("order_block") else 0.0)
        location_event_id = (
            _location_event_id(symbol, side, retest_zone, retest_zone_ts, ts)
            if context.get("location_first_required") and retest_zone_ts is not None
            else _event_id(symbol, side, setup_name, ts)
        )
        return InstitutionalDecision(DecisionState.ENTRY_READY.value, setup_name, side,
                                     "reversal_sequence_confirmed", evidence, (),
                                     location_event_id, ts, level, stop, min(100.0, score))


class ContinuationEngine:
    """Trend continuation engine with separate BOS, later pullback/retest and trigger candles."""

    def analyze(self, symbol: str, side: str, frame: pd.DataFrame,
                causal_level: Optional[float] = None, now_ms: Optional[int] = None,
                context: Optional[Dict[str, Any]] = None) -> InstitutionalDecision:
        x = _closed(frame, now_ms)
        side = str(side).upper()
        if side not in {"BUY", "SELL"} or len(x) < 200:
            return InstitutionalDecision(DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", side, "insufficient_closed_data_for_ema200", rejection_reasons=("insufficient_closed_data_for_ema200",))
        context = context or {}
        atr = _atr(x)
        if not math.isfinite(atr):
            return InstitutionalDecision(DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", side, "atr_unavailable", rejection_reasons=("atr_unavailable",))
        last = x.iloc[-1]
        trend_ctx = _trend_confirmation_context(x)
        bullish = side == "BUY"
        adx_value = trend_ctx["adx"]
        di_aligned = trend_ctx["di_plus"] > trend_ctx["di_minus"] if bullish else trend_ctx["di_minus"] > trend_ctx["di_plus"]
        trend_aligned = (
            trend_ctx["ema50"] > trend_ctx["ema200"]
            and float(last.close) > trend_ctx["ema50"]
            and float(last.close) > trend_ctx["vwap"]
            and trend_ctx["momentum_pct"] > 0
        ) if bullish else (
            trend_ctx["ema50"] < trend_ctx["ema200"]
            and float(last.close) < trend_ctx["ema50"]
            and float(last.close) < trend_ctx["vwap"]
            and trend_ctx["momentum_pct"] < 0
        )
        if (not math.isfinite(adx_value) or adx_value < 22.0 or not di_aligned
                or not all(math.isfinite(trend_ctx[k]) for k in ("ema50", "ema200", "vwap", "di_plus", "di_minus", "momentum_pct"))
                or not trend_aligned):
            return InstitutionalDecision(DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", side,
                                         "vwap_ema_adx_di_momentum_not_aligned",
                                         rejection_reasons=("adx_22_vwap_ema50_ema200_di_momentum_gate_failed",))
        e20 = x.close.ewm(span=20, adjust=False).mean()
        e50 = x.close.ewm(span=50, adjust=False).mean()
        aligned = (float(e20.iloc[-1]) > float(e50.iloc[-1]) and float(e20.iloc[-1]) > float(e20.iloc[-4]) and float(last.close) >= float(e20.iloc[-1])) if bullish else (float(e20.iloc[-1]) < float(e50.iloc[-1]) and float(e20.iloc[-1]) < float(e20.iloc[-4]) and float(last.close) <= float(e20.iloc[-1]))
        if not aligned:
            return InstitutionalDecision(DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", side,
                                         "trend_regime_not_aligned", rejection_reasons=("trend_regime_not_aligned",))
        start = max(55, len(x) - 12)
        bos_event = None
        for j in range(start, len(x) - 2):
            highs, lows = _confirmed_pivots(x.iloc[:j], left_right=2)
            if bullish and highs:
                level = float(highs[-1][1])
                body = float(x.close.iloc[j] - x.open.iloc[j])
                if float(x.close.iloc[j]) > level and body >= 0.55 * atr:
                    bos_event = (j, level, "BULLISH_BOS")
            elif not bullish and lows:
                level = float(lows[-1][1])
                body = float(x.open.iloc[j] - x.close.iloc[j])
                if float(x.close.iloc[j]) < level and body >= 0.55 * atr:
                    bos_event = (j, level, "BEARISH_BOS")
            # Keep the newest valid BOS in the scan window, not the oldest.
        if not bos_event:
            return InstitutionalDecision(DecisionState.WAITING_FOR_CONFIRMATION.value, "TREND_CONTINUATION_RETEST", side,
                                         "waiting_for_closed_bos_and_displacement", rejection_reasons=("closed_bos_pending",))
        bos_idx, broken_level, bos_name = bos_event
        if len(x) - 1 - bos_idx > MAX_BOS_AGE_BARS:
            return InstitutionalDecision(
                DecisionState.EXPIRED.value, "TREND_CONTINUATION_RETEST", side,
                "bos_retest_window_expired", rejection_reasons=("bos_older_than_max_entry_window",),
                event_id=_event_id(symbol, side, "TREND_CONTINUATION_RETEST", int(x.timestamp.iloc[bos_idx])),
                origin_timestamp=int(x.timestamp.iloc[bos_idx]), invalidation_level=broken_level,
            )
        volume_base = float(x.volume.iloc[max(0, bos_idx - 20):bos_idx].mean())
        volume_ratio = float(x.volume.iloc[bos_idx]) / volume_base if volume_base > 0 else 0.0
        if volume_ratio < 0.85:
            return InstitutionalDecision(DecisionState.WAITING_FOR_CONFIRMATION.value, "TREND_CONTINUATION_RETEST", side,
                                         "bos_volume_not_confirmed", (bos_name,), ("bos_volume_weak",),
                                         _event_id(symbol, side, "TREND_CONTINUATION_RETEST", int(x.timestamp.iloc[bos_idx])),
                                         int(x.timestamp.iloc[bos_idx]), broken_level, None, 45.0)
        zones = _zone_retest_candidates(context, broken_level, atr, side)
        if context.get("location_first_required") and not zones:
            return InstitutionalDecision(
                DecisionState.WAITING_FOR_RETEST.value, "TREND_CONTINUATION_RETEST", side,
                "waiting_for_fresh_institutional_location",
                (bos_name, "displacement"),
                ("no_fresh_nearby_order_block_or_fvg",),
                _event_id(symbol, side, "TREND_CONTINUATION_RETEST", int(x.timestamp.iloc[bos_idx])),
                int(x.timestamp.iloc[bos_idx]), broken_level, None, 55.0,
            )
        # Prefer a nearby causal zone, but keep a shallow pullback path for strong trends.
        if causal_level is not None and not context.get("location_first_required"):
            # Preserve the legacy external-level fallback only for legacy callers.
            # Strict location-first mode must retest an actual validated OB/FVG/SR zone.
            zones.insert(0, (float(causal_level), float(causal_level), "CAUSAL_LEVEL", int(x.timestamp.iloc[bos_idx])))
        retest_idx = None; pullback_type = None; retest_zone = None; retest_zone_ts = None
        retest_zone_low = retest_zone_high = None
        for r in range(bos_idx + 1, min(len(x) - 1, bos_idx + MAX_RETEST_WAIT_BARS + 1)):
            candle = x.iloc[r]
            candle_ts = int(candle.timestamp)
            for zlow, zhigh, zname, available_ts in zones:
                if available_ts is not None and candle_ts <= int(available_ts):
                    continue  # no look-ahead: OB/FVG must exist before price retests it
                touches = float(candle.low) <= zhigh + 0.20 * atr and float(candle.high) >= zlow - 0.20 * atr
                holds = float(candle.close) > zlow if bullish else float(candle.close) < zhigh
                if touches and holds:
                    retest_idx, pullback_type, retest_zone = r, "RETEST" if zname == "BOS_LEVEL" else "PULLBACK", zname
                    retest_zone_ts = available_ts
                    retest_zone_low, retest_zone_high = float(zlow), float(zhigh)
                    break
            if retest_idx is not None:
                break
        if retest_idx is None and not context.get("location_first_required"):
            # Legacy micro-pullback fallback remains available only outside strict location-first mode.
            begin = max(bos_idx + 1, len(x) - 4)
            segment = x.iloc[begin:-1]
            if len(segment) >= 1:
                counter = all((float(c.close) <= float(c.open) if bullish else float(c.close) >= float(c.open)) and abs(float(c.close)-float(c.open)) <= 0.45 * atr for _, c in segment.iterrows())
                protected = min(float(v) for v in x.low.iloc[begin:-1]) > float(x.low.iloc[bos_idx]) if bullish else max(float(v) for v in x.high.iloc[begin:-1]) < float(x.high.iloc[bos_idx])
                trigger = (float(last.close) > float(x.high.iloc[-2]) and float(last.close) > float(last.open)) if bullish else (float(last.close) < float(x.low.iloc[-2]) and float(last.close) < float(last.open))
                if counter and protected and trigger:
                    retest_idx, pullback_type, retest_zone = len(x) - 2, "MICRO_PULLBACK", "MICRO_STRUCTURE"
        if retest_idx is None:
            # Measure distance from the causal zone and the broken structure. A trend
            # setup remains alive, but the engine must not chase an extended move.
            distances = [abs(float(last.close) - broken_level) / atr]
            for causal in (context.get("order_block"), context.get("fvg")):
                if not isinstance(causal, dict):
                    continue
                try:
                    low = float(causal.get("low", causal.get("lower")))
                    high = float(causal.get("high", causal.get("upper")))
                    if low > 0 and high >= low:
                        distances.append(max(low - float(last.close), 0.0, float(last.close) - high) / atr)
                except (TypeError, ValueError):
                    continue
            if min(distances) > 1.5:
                return InstitutionalDecision(DecisionState.NO_CHASE.value, "TREND_CONTINUATION_RETEST", side,
                                             "price_overextended_from_causal_structure", (bos_name,), ("no_chase_wait_retest",),
                                             _event_id(symbol, side, "TREND_CONTINUATION_RETEST", int(x.timestamp.iloc[bos_idx])),
                                             int(x.timestamp.iloc[bos_idx]), broken_level, None, 50.0)
            return InstitutionalDecision(DecisionState.WAITING_FOR_RETEST.value, "TREND_CONTINUATION_RETEST", side,
                                         "waiting_for_pullback_or_retest", (bos_name, "displacement",), ("retest_pending",),
                                         _event_id(symbol, side, "TREND_CONTINUATION_RETEST", int(x.timestamp.iloc[bos_idx])),
                                         int(x.timestamp.iloc[bos_idx]), broken_level, None, 60.0)
        if len(x) - 1 - retest_idx > MAX_TRIGGER_WAIT_BARS:
            return InstitutionalDecision(
                DecisionState.EXPIRED.value, "TREND_CONTINUATION_RETEST", side,
                "post_bos_retest_trigger_expired",
                rejection_reasons=("trigger_not_confirmed_within_retest_window",),
                event_id=_event_id(symbol, side, "TREND_CONTINUATION_RETEST", int(x.timestamp.iloc[bos_idx])),
                origin_timestamp=int(x.timestamp.iloc[bos_idx]), invalidation_level=broken_level,
            )
        retest = x.iloc[retest_idx]
        if bullish:
            trigger = float(last.close) > float(retest.high) and float(last.close) > float(last.open)
            extreme = min(float(retest.low), float(x.low.iloc[bos_idx]))
        else:
            trigger = float(last.close) < float(retest.low) and float(last.close) < float(last.open)
            extreme = max(float(retest.high), float(x.high.iloc[bos_idx]))
        if not trigger:
            return InstitutionalDecision(DecisionState.WAITING_FOR_CONFIRMATION.value, "TREND_CONTINUATION_RETEST", side,
                                         "waiting_for_post_retest_trigger", (bos_name, f"{pullback_type}:{retest_zone}"),
                                         ("continuation_trigger_pending",), _event_id(symbol, side, "TREND_CONTINUATION_RETEST", int(x.timestamp.iloc[bos_idx])),
                                         int(x.timestamp.iloc[bos_idx]), broken_level, None, 70.0)
        stop_anchor = extreme
        if retest_zone_low is not None and retest_zone_high is not None:
            stop_anchor = min(stop_anchor, retest_zone_low) if bullish else max(stop_anchor, retest_zone_high)
        stop, stop_reason = StructuralStopLossEngine.calculate(
            side, "TREND_CONTINUATION_RETEST", float(last.close), stop_anchor, atr
        )
        if stop is None:
            return InstitutionalDecision(DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", side,
                                         stop_reason, rejection_reasons=(stop_reason,))
        evidence = (bos_name, "displacement", f"{pullback_type}:{retest_zone}", "post_retest_trigger",
                    "trend_ema20_ema50_alignment", "session_vwap_alignment", "ema50_ema200_alignment",
                    f"adx:{adx_value:.2f}", f"di_plus:{trend_ctx['di_plus']:.2f}",
                    f"di_minus:{trend_ctx['di_minus']:.2f}", f"momentum_pct:{trend_ctx['momentum_pct']:.4f}",
                    f"bos_volume_ratio:{volume_ratio:.2f}",
                    f"retested_zone_bounds:{retest_zone_low:.12g}:{retest_zone_high:.12g}",
                    f"retest_timestamp:{int(x.timestamp.iloc[retest_idx])}")
        ts = int(x.timestamp.iloc[bos_idx])
        score = 70.0 + (10.0 if context.get("volume_confirmed") else 0.0) + (5.0 if context.get("order_block") else 0.0)
        location_event_id = (
            _location_event_id(symbol, side, retest_zone, retest_zone_ts, ts)
            if context.get("location_first_required") and retest_zone_ts is not None
            else _event_id(symbol, side, "TREND_CONTINUATION_RETEST", ts)
        )
        return InstitutionalDecision(DecisionState.ENTRY_READY.value, "TREND_CONTINUATION_RETEST", side,
                                     "continuation_sequence_confirmed", evidence, (),
                                     location_event_id, ts, broken_level, stop, min(100.0, score))


class UnifiedEntryAuthority:
    """Single decision point; scores cannot override structural gates."""
    def __init__(self):
        self._consumed = set()

    def decide(self, reversal: InstitutionalDecision, continuation: InstitutionalDecision,
               risk_ok: bool = True, additional_candidates=()) -> InstitutionalDecision:
        # Keep the original two-engine API compatible while allowing additional
        # execution-free setup engines to compete under this same authority.
        decisions = [reversal, continuation]
        decisions.extend(d for d in (additional_candidates or ()) if isinstance(d, InstitutionalDecision))
        candidates = [d for d in decisions if d.state == DecisionState.ENTRY_READY.value]
        if not risk_ok:
            base = candidates[0] if candidates else reversal
            return InstitutionalDecision(DecisionState.REJECTED.value, base.setup_type, base.side, "risk_gate_failed", base.evidence, ("risk_gate_failed",), base.event_id, base.origin_timestamp, base.invalidation_level, base.structural_stop, base.score)
        if not candidates:
            waiting = [d for d in decisions if d.state in {DecisionState.WAITING_FOR_CONFIRMATION.value, DecisionState.WAITING_FOR_RETEST.value}]
            return waiting[0] if waiting else InstitutionalDecision(DecisionState.REJECTED.value, "UNKNOWN", reversal.side, "no_structural_setup", rejection_reasons=("no_structural_setup",))
        candidate = max(candidates, key=lambda d: d.score)
        if not candidate.event_id or candidate.event_id in self._consumed:
            return InstitutionalDecision(DecisionState.REJECTED.value, candidate.setup_type, candidate.side, "duplicate_event", candidate.evidence, ("duplicate_event",), candidate.event_id, candidate.origin_timestamp, candidate.invalidation_level, candidate.structural_stop, candidate.score)
        # Decision evaluation is side-effect free. Consumption occurs only after
        # the existing execution engine confirms an accepted entry and persists it.
        return candidate

    def is_consumed(self, event_id: str) -> bool:
        return bool(event_id and event_id in self._consumed)

    def consume(self, event_id: str) -> bool:
        if not event_id or event_id in self._consumed:
            return False
        self._consumed.add(event_id)
        return True
