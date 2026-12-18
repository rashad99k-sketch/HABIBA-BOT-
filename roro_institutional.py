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


# Structural stop padding is deliberately wider than a micro-noise allowance.
# It is deterministic protection, not a claim of statistically optimized values.
STRUCTURAL_STOP_ATR_BUFFER = 0.25
STRUCTURAL_STOP_MIN_PRICE_BUFFER_PCT = 0.0005


def _include_causal_zone_boundary(side: str, extreme: float,
                                  zone_bounds: Optional[Tuple[float, float]] = None) -> float:
    """Place the invalidation anchor beyond the full retested zone when available."""
    direction = str(side or "").upper()
    anchor = float(extreme)
    if zone_bounds is None:
        return anchor
    try:
        low, high = float(zone_bounds[0]), float(zone_bounds[1])
    except (TypeError, ValueError, IndexError, OverflowError):
        return anchor
    if not (math.isfinite(low) and math.isfinite(high) and 0 < low < high):
        return anchor
    if direction == "BUY":
        return min(anchor, low)
    if direction == "SELL":
        return max(anchor, high)
    return anchor


class StructuralStopLossEngine:
    @staticmethod
    def calculate(side: str, setup_type: str, entry: float, extreme: float, atr: float,
                  tick_size: Optional[float] = None,
                  zone_bounds: Optional[Tuple[float, float]] = None) -> Tuple[Optional[float], str]:
        side = str(side or "").upper()
        try:
            entry_value, extreme_value, atr_value = float(entry), float(extreme), float(atr)
        except (TypeError, ValueError, OverflowError):
            return None, "invalid_stop_inputs"
        if (side not in {"BUY", "SELL"}
                or not all(math.isfinite(v) for v in (entry_value, extreme_value, atr_value))
                or entry_value <= 0 or extreme_value <= 0 or atr_value <= 0):
            return None, "invalid_stop_inputs"
        try:
            tick = float(tick_size) if tick_size is not None else 0.0
        except (TypeError, ValueError, OverflowError):
            return None, "invalid_stop_constraints"
        if not math.isfinite(tick) or tick < 0:
            return None, "invalid_tick_size"

        # Include the far boundary of the actual retested causal zone where available.
        # This prevents a stop from sitting inside the OB/FVG/SR zone that justified entry.
        extreme_value = _include_causal_zone_boundary(side, extreme_value, zone_bounds)
        # ATR padding scales with volatility; the price floor avoids a near-zero buffer.
        # Stop placement is purely structural. Position sizing is independent:
        # it computes the 50%/60% margin allocation and reports loss at this stop.
        buffer = max(
            atr_value * STRUCTURAL_STOP_ATR_BUFFER,
            entry_value * STRUCTURAL_STOP_MIN_PRICE_BUFFER_PCT,
        )
        stop = extreme_value - buffer if side == "BUY" else extreme_value + buffer
        if tick > 0:
            stop = (math.floor(stop / tick) * tick if side == "BUY"
                    else math.ceil(stop / tick) * tick)
        if not math.isfinite(stop) or stop <= 0:
            return None, "invalid_calculated_stop"
        if (side == "BUY" and stop >= entry_value) or (side == "SELL" and stop <= entry_value):
            return None, "stop_wrong_side"
        risk_pct = abs(entry_value - stop) / entry_value * 100.0
        return stop, (
            f"structural_stop:{setup_type}:risk_pct={risk_pct:.4f}:"
            f"buffer_atr={STRUCTURAL_STOP_ATR_BUFFER:.2f}"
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


def _reversal_zone_quality_score(
    frame: pd.DataFrame,
    side: str,
    bos_idx: int,
    retest_idx: int,
    zone_low: float,
    zone_high: float,
    zone_kind: str,
    zone_metadata: Optional[Dict[str, Any]],
    zone_available_ts: Optional[int],
    liquidity_kind: str,
) -> Tuple[float, Dict[str, float]]:
    """Score a completed reversal retest using causal, closed-candle evidence only.

    Weights total 100: MSS 15, displacement 15, liquidity 15, zone quality 20,
    freshness 10, retest rejection 20, and retest volume 5.
    """
    direction = str(side or "").upper()
    if (direction not in {"BUY", "SELL"} or not isinstance(frame, pd.DataFrame)
            or not (0 <= int(bos_idx) < len(frame))
            or not (0 <= int(retest_idx) < len(frame))
            or not (0 < float(zone_low) < float(zone_high))):
        return 0.0, {}

    atr = _atr(frame)
    if not math.isfinite(atr) or atr <= 0:
        return 0.0, {}

    bos = frame.iloc[int(bos_idx)]
    retest = frame.iloc[int(retest_idx)]
    candle_range = max(float(retest.high) - float(retest.low), 1e-12)
    directional_body = (
        float(bos.close) - float(bos.open)
        if direction == "BUY"
        else float(bos.open) - float(bos.close)
    )
    body_atr = max(0.0, directional_body) / atr
    displacement = min(15.0, max(0.0, body_atr * 15.0))

    liquidity_name = str(liquidity_kind or "").upper()
    liquidity = 15.0 if liquidity_name in {"SWEEP", "GRAB"} else 12.0 if liquidity_name == "FAILED_AUCTION" else 0.0

    metadata = zone_metadata if isinstance(zone_metadata, dict) else {}
    kind = str(zone_kind or "").upper()
    expected_zone_direction = "BULLISH" if direction == "BUY" else "BEARISH"
    # A nearby zone from the opposite side cannot score as an institutional entry zone.
    if kind == "FVG":
        raw_direction = str(metadata.get("direction") or "").upper()
        status = str(metadata.get("status") or "").upper()
        try:
            raw_quality = float(metadata.get("quality_score", 0.0) or 0.0)
            zone_quality = (min(20.0, max(0.0, raw_quality * 0.2))
                            if raw_direction == expected_zone_direction
                            and status in {"UNFILLED", "PARTIALLY_FILLED"} else 0.0)
        except (TypeError, ValueError, OverflowError):
            zone_quality = 0.0
    elif kind in {"ORDER_BLOCK", "SUPPORT", "RESISTANCE"}:
        raw_direction = str(metadata.get("direction") or "").upper()
        zone_type = str(metadata.get("type") or "").upper()
        try:
            strength = float(metadata.get("strength", 0.0) or 0.0)
        except (TypeError, ValueError, OverflowError):
            strength = 0.0
        direction_valid = (
            raw_direction == expected_zone_direction
            or (kind == "SUPPORT" and direction == "BUY" and zone_type == "SUPPORT")
            or (kind == "RESISTANCE" and direction == "SELL" and zone_type == "RESISTANCE")
        )
        # Existing zone source accepts >=5/10; the entry gate demands >=7/10 for strong zones.
        zone_quality = min(20.0, max(0.0, (strength - 7.0) * (20.0 / 3.0))) if direction_valid and strength >= 7.0 else 0.0
    else:
        zone_quality = 0.0

    freshness = 0.0
    if zone_available_ts is not None:
        try:
            age_bars = max(0.0, (int(frame.timestamp.iloc[-1]) - int(zone_available_ts)) / 900_000.0)
            freshness = 10.0 if age_bars <= 8 else 8.0 if age_bars <= 16 else 6.0 if age_bars <= 32 else 4.0 if age_bars <= 48 else 0.0
        except (TypeError, ValueError, OverflowError):
            freshness = 0.0

    close_location = ((float(retest.close) - float(retest.low)) / candle_range
                      if direction == "BUY"
                      else (float(retest.high) - float(retest.close)) / candle_range)
    rejection_wick = ((min(float(retest.open), float(retest.close)) - float(retest.low)) / candle_range
                      if direction == "BUY"
                      else (float(retest.high) - max(float(retest.open), float(retest.close))) / candle_range)
    retest_quality = min(10.0, max(0.0, (close_location - 0.5) * 20.0))
    retest_quality += min(10.0, max(0.0, rejection_wick * 20.0))

    prior_volume = pd.to_numeric(frame.volume.iloc[max(0, int(retest_idx) - 20):int(retest_idx)], errors="coerce").dropna()
    volume_ratio = float(retest.volume) / float(prior_volume.mean()) if len(prior_volume) and float(prior_volume.mean()) > 0 else 0.0
    volume_score = 5.0 if volume_ratio >= 1.2 else 3.0 if volume_ratio >= 0.8 else 0.0

    parts = {
        "mss": 15.0, "displacement": displacement, "liquidity": liquidity,
        "zone_quality": zone_quality, "freshness": freshness,
        "retest": min(20.0, retest_quality), "volume": volume_score,
    }
    return round(min(100.0, sum(parts.values())), 2), parts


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
        retest_idx = None; retest_zone = ""; retest_zone_ts = None; retest_zone_bounds = None
        # Re-evaluate the newest valid post-MSS retest on every closed candle.
        # Choosing the oldest touch would pin the event to an expired retest forever.
        for r in range(len(x) - 2, bos_idx, -1):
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
                    retest_zone_bounds = (float(zlow), float(zhigh))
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
        last = x.iloc[-1]; retest = x.iloc[retest_idx]
        # A retest is actionable only while it is fresh. Do not reuse an old touch
        # after several unrelated candles; wait for a new retest instead.
        if len(x) - 1 - retest_idx > 3:
            return InstitutionalDecision(
                DecisionState.WAITING_FOR_RETEST.value, setup_name, side,
                "retest_confirmation_window_expired",
                ("sweep_or_failed_auction", "closed_mss", f"retest:{retest_zone}"),
                ("fresh_retest_required",),
                _event_id(symbol, side, setup_name, int(x.timestamp.iloc[sweep_idx])),
                int(x.timestamp.iloc[sweep_idx]), level, None, 65.0,
            )
        # If any completed candle after the retest accepts beyond the far edge of
        # the zone, that zone has failed. A later bounce must not resurrect it.
        post_retest = x.iloc[retest_idx + 1:]
        zone_broken = (
            bool((post_retest.close < retest_zone_bounds[0]).any())
            if side == "BUY"
            else bool((post_retest.close > retest_zone_bounds[1]).any())
        )
        if zone_broken:
            return InstitutionalDecision(
                DecisionState.INVALIDATED.value, setup_name, side,
                "retest_zone_invalidated_before_trigger",
                ("sweep_or_failed_auction", "closed_mss", f"retest:{retest_zone}"),
                ("retest_zone_close_through",),
                _event_id(symbol, side, setup_name, int(x.timestamp.iloc[sweep_idx])),
                int(x.timestamp.iloc[sweep_idx]), level, None, 0.0,
            )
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
        stop, stop_reason = StructuralStopLossEngine.calculate(
            side, setup_name, float(last.close), extreme, atr,
            zone_bounds=retest_zone_bounds,
        )
        if stop is None:
            return InstitutionalDecision(DecisionState.REJECTED.value, setup_name, side,
                                         stop_reason, rejection_reasons=(stop_reason,))
        if failed_auction:
            evidence = ("failed_auction", "outside_acceptance_failed", "reclaim", "closed_mss", f"post_mss_retest:{retest_zone}", "directional_trigger")
        else:
            evidence = ("prior_liquidity_pool", "sweep", "reclaim", "closed_mss", f"post_mss_retest:{retest_zone}", "directional_trigger")
        ts = int(x.timestamp.iloc[sweep_idx])
        zone_metadata = (
            context.get("order_block") if retest_zone == "ORDER_BLOCK" else
            context.get("fvg") if retest_zone == "FVG" else None
        )
        if zone_metadata is None and retest_zone in {"SUPPORT", "RESISTANCE"}:
            zone_list = (context.get("support_resistance") or {}).get(
                "supports" if retest_zone == "SUPPORT" else "resistances", []
            )
            zone_metadata = next((z for z in zone_list if isinstance(z, dict)
                                  and float(z.get("low", 0) or 0) == retest_zone_bounds[0]
                                  and float(z.get("high", 0) or 0) == retest_zone_bounds[1]), None)
        score, score_parts = _reversal_zone_quality_score(
            x, side, bos_idx, retest_idx, retest_zone_bounds[0], retest_zone_bounds[1],
            retest_zone, zone_metadata, retest_zone_ts, liq_event,
        )
        if score < 75.0 or score_parts.get("zone_quality", 0.0) < 12.0 or score_parts.get("retest", 0.0) < 10.0:
            rejection = (
                "reversal_zone_strength_below_minimum" if score_parts.get("zone_quality", 0.0) < 12.0
                else "retest_rejection_quality_below_minimum" if score_parts.get("retest", 0.0) < 10.0
                else "reversal_zone_quality_below_entry_threshold"
            )
            return InstitutionalDecision(
                DecisionState.WAITING_FOR_CONFIRMATION.value, setup_name, side,
                rejection,
                evidence + (f"zone_quality_score:{score:.2f}/100",),
                (rejection,),
                _event_id(symbol, side, setup_name, ts), ts, level, None, score,
            )
        evidence = evidence + (
            f"zone_quality:{score_parts.get('zone_quality', 0.0):.2f}/20",
            f"zone_quality_score:{score:.2f}/100",
        )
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
        if side not in {"BUY", "SELL"} or len(x) < 55:
            return InstitutionalDecision(DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", side, "insufficient_closed_data", rejection_reasons=("insufficient_closed_data",))
        context = context or {}
        atr = _atr(x)
        if not math.isfinite(atr):
            return InstitutionalDecision(DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", side, "atr_unavailable", rejection_reasons=("atr_unavailable",))
        last = x.iloc[-1]
        e20 = x.close.ewm(span=20, adjust=False).mean()
        e50 = x.close.ewm(span=50, adjust=False).mean()
        bullish = side == "BUY"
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
        retest_idx = None; pullback_type = None; retest_zone = None; retest_zone_ts = None; retest_zone_bounds = None
        for r in range(bos_idx + 1, len(x) - 1):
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
                    retest_zone_bounds = (float(zlow), float(zhigh))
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
        stop, stop_reason = StructuralStopLossEngine.calculate(
            side, "TREND_CONTINUATION_RETEST", float(last.close), extreme, atr,
            zone_bounds=retest_zone_bounds,
        )
        if stop is None:
            return InstitutionalDecision(DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", side,
                                         stop_reason, rejection_reasons=(stop_reason,))
        evidence = (bos_name, "displacement", f"{pullback_type}:{retest_zone}", "post_retest_trigger", "trend_ema20_ema50_alignment", f"bos_volume_ratio:{volume_ratio:.2f}")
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

    def decide(self, reversal: InstitutionalDecision, continuation: InstitutionalDecision, risk_ok: bool = True) -> InstitutionalDecision:
        candidates = [d for d in (reversal, continuation) if d.state == DecisionState.ENTRY_READY.value]
        if not risk_ok:
            base = candidates[0] if candidates else reversal
            return InstitutionalDecision(DecisionState.REJECTED.value, base.setup_type, base.side, "risk_gate_failed", base.evidence, ("risk_gate_failed",), base.event_id, base.origin_timestamp, base.invalidation_level, base.structural_stop, base.score)
        if not candidates:
            # Shadow-only exhaustion/acceptance paths are intentionally not executable.
            waiting = [d for d in (reversal, continuation) if d.state in {DecisionState.WAITING_FOR_CONFIRMATION.value, DecisionState.WAITING_FOR_RETEST.value}]
            return waiting[0] if waiting else InstitutionalDecision(DecisionState.REJECTED.value, "UNKNOWN", reversal.side, "no_structural_setup", rejection_reasons=("no_structural_setup",))
        candidate = max(candidates, key=lambda d: d.score)
        if not candidate.event_id or candidate.event_id in self._consumed:
            return InstitutionalDecision(DecisionState.REJECTED.value, candidate.setup_type, candidate.side, "duplicate_event", candidate.evidence, ("duplicate_event",), candidate.event_id, candidate.origin_timestamp, candidate.invalidation_level, candidate.structural_stop, candidate.score)
        # Decision evaluation is side-effect free. Consumption occurs only after
        # the existing execution engine confirms an accepted entry and persists it.
        return candidate

    def consume(self, event_id: str) -> bool:
        if not event_id or event_id in self._consumed:
            return False
        self._consumed.add(event_id)
        return True
