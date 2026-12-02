"""Additional execution-free setups adapted from the standalone sniper bot.

All inputs must be validated, closed-candle OHLCV. This module never places orders.
The final entry decision and all execution/risk controls remain in HABIBA.
"""
from __future__ import annotations

import hashlib
import math
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from roro_institutional import (
    DecisionState,
    InstitutionalDecision,
    StructuralStopLossEngine,
    MAX_BOS_AGE_BARS,
    MAX_RETEST_WAIT_BARS,
    MAX_TRIGGER_WAIT_BARS,
    _atr,
)
from location_authority import validate_location_zone


def _event_id(symbol: str, side: str, setup: str, timestamp: int) -> str:
    raw = f"{symbol}|{side}|{setup}|{int(timestamp)}".encode()
    return hashlib.sha256(raw).hexdigest()[:24]


def _valid_frame(frame: pd.DataFrame) -> bool:
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    if not isinstance(frame, pd.DataFrame) or len(frame) < 60 or not required.issubset(frame.columns):
        return False
    values = frame.loc[:, sorted(required)].apply(pd.to_numeric, errors="coerce")
    if values.isna().any().any() or not np.isfinite(values.to_numpy(dtype=float)).all():
        return False
    timestamps = values["timestamp"].to_numpy(dtype=float)
    if len(timestamps) > 1 and not np.all(np.diff(timestamps) > 0):
        return False
    if (values.volume < 0).any() or (values[["open", "high", "low", "close"]] <= 0).any().any():
        return False
    if (values.high < values[["open", "close", "low"]].max(axis=1)).any():
        return False
    if (values.low > values[["open", "close", "high"]].min(axis=1)).any():
        return False
    return True


def _institutional_zones(context: Dict[str, Any], side: str, price: float,
                         atr: float, latest_timestamp: int):
    """Return only fresh, side-aligned OB/FVG/SR zones validated by HABIBA."""
    timeframe_ms = int((context or {}).get("timeframe_ms", 900_000) or 900_000)
    expected_sr = "SUPPORT" if side == "BUY" else "RESISTANCE"
    candidates = []
    ob = (context or {}).get("order_block")
    if isinstance(ob, dict):
        try:
            candidates.append({
                **ob, "kind": "ORDER_BLOCK", "low": float(ob["low"]),
                "high": float(ob["high"]),
                "available_timestamp": ob.get("impulse_timestamp", ob.get("timestamp")),
            })
        except (KeyError, TypeError, ValueError):
            pass
    fvg = (context or {}).get("fvg")
    if isinstance(fvg, dict):
        try:
            candidates.append({
                **fvg, "kind": "FVG", "low": float(fvg["lower"]),
                "high": float(fvg["upper"]),
                "available_timestamp": fvg.get("timestamp"),
            })
        except (KeyError, TypeError, ValueError):
            pass
    sr = (context or {}).get("support_resistance")
    if isinstance(sr, dict):
        for zone in sr.get("supports" if side == "BUY" else "resistances", []):
            if not isinstance(zone, dict):
                continue
            try:
                candidates.append({
                    **zone, "kind": expected_sr,
                    "low": float(zone["low"]), "high": float(zone["high"]),
                    "available_timestamp": zone.get("confirmed_at_timestamp"),
                })
            except (KeyError, TypeError, ValueError):
                continue

    valid = []
    for zone in candidates:
        result = validate_location_zone(
            zone, side, float(price), float(atr), int(latest_timestamp),
            timeframe_ms, max_age_bars=48, max_distance_atr=1.5,
        )
        if result.get("valid"):
            valid.append({
                "kind": result["kind"], "low": float(result["low"]),
                "high": float(result["high"]),
                "available_timestamp": int(result["available_timestamp"]),
            })
    return valid


def _row_touches_zone(row: Any, zone: Dict[str, Any], atr: float,
                      tolerance_atr: float = 0.20) -> bool:
    tolerance = float(atr) * float(tolerance_atr)
    return (
        float(row.low) <= float(zone["high"]) + tolerance
        and float(row.high) >= float(zone["low"]) - tolerance
    )


def _decision(state: str, setup: str, side: str, reason: str,
              evidence=(), rejection=(), event_id="", ts=None,
              invalidation=None, stop=None, score=0.0) -> InstitutionalDecision:
    return InstitutionalDecision(
        state, setup, side, reason, tuple(evidence), tuple(rejection),
        event_id, ts, invalidation, stop, float(score),
    )


class EarlyExpansionEngine:
    """Compression -> later volatility/volume expansion -> BOS -> retest -> trigger.

    Compression and expansion are deliberately evaluated in different historical
    windows; requiring both on the same candle is logically impossible.
    """

    def analyze(self, symbol: str, side: str, frame: pd.DataFrame,
                now_ms: Optional[int] = None,
                context: Optional[Dict[str, Any]] = None) -> InstitutionalDecision:
        side = str(side or "").upper()
        setup = "EARLY_EXPANSION_RETEST"
        if side not in {"BUY", "SELL"} or not _valid_frame(frame):
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "invalid_or_insufficient_closed_data", rejection=("invalid_or_insufficient_closed_data",))
        x = frame.copy().reset_index(drop=True)
        if now_ms is not None:
            duration_ms = int((context or {}).get("timeframe_ms", 900_000))
            x = x[x.timestamp.astype("int64") + duration_ms <= int(now_ms)].reset_index(drop=True)
        if len(x) < 60:
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "insufficient_closed_candles", rejection=("insufficient_closed_candles",))
        atr_series = (
            pd.concat([
                x.high - x.low,
                (x.high - x.close.shift(1)).abs(),
                (x.low - x.close.shift(1)).abs(),
            ], axis=1).max(axis=1).rolling(14, min_periods=14).mean()
        )
        atr = float(atr_series.iloc[-1])
        if not math.isfinite(atr) or atr <= 0:
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "atr_unavailable", rejection=("atr_unavailable",))
        atr_base = atr_series.rolling(20, min_periods=15).mean()
        atr_ratio = atr_series / atr_base.replace(0, np.nan)
        bb_mid = x.close.rolling(20, min_periods=20).mean()
        bb_width = (4.0 * x.close.rolling(20, min_periods=20).std()) / bb_mid.replace(0, np.nan)
        bb_base = bb_width.rolling(30, min_periods=20).mean()
        compression_mask = (atr_ratio <= 0.90) & (bb_width <= bb_base * 0.90)
        # Find a compression regime that completed before the expansion event.
        search_start = max(25, len(x) - 35)
        compression_indices = [
            i for i in range(search_start, len(x) - 4)
            if bool(compression_mask.iloc[max(0, i - 5):i + 1].fillna(False).all())
        ]
        if not compression_indices:
            return _decision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup, side,
                             "prior_compression_not_confirmed", rejection=("prior_compression_not_confirmed",))
        compression_end = compression_indices[-1]
        expansion_candidates = []
        for j in range(compression_end + 1, len(x) - 2):
            ratio = float(atr_ratio.iloc[j]) if pd.notna(atr_ratio.iloc[j]) else 0.0
            base_vol = float(x.volume.iloc[max(0, j - 20):j].mean())
            volume_ratio = float(x.volume.iloc[j]) / base_vol if base_vol > 0 else 0.0
            if ratio < 1.15 or volume_ratio < 1.30:
                continue
            prior = x.iloc[max(0, j - 10):j]
            if len(prior) < 5:
                continue
            if side == "BUY":
                level = float(prior.high.max())
                broke = float(x.close.iloc[j]) > level and float(x.close.iloc[j] - x.open.iloc[j]) >= 0.45 * atr
            else:
                level = float(prior.low.min())
                broke = float(x.close.iloc[j]) < level and float(x.open.iloc[j] - x.close.iloc[j]) >= 0.45 * atr
            if broke:
                expansion_candidates.append((j, level, ratio, volume_ratio))
        if not expansion_candidates:
            return _decision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup, side,
                             "expansion_breakout_not_confirmed", rejection=("expansion_breakout_not_confirmed",))
        breakout_idx, level, ratio, volume_ratio = expansion_candidates[-1]
        if len(x) - 1 - breakout_idx > MAX_BOS_AGE_BARS:
            return _decision(DecisionState.EXPIRED.value, setup, side,
                             "expansion_breakout_window_expired",
                             rejection=("breakout_older_than_max_entry_window",),
                             event_id=_event_id(symbol, side, setup, int(x.timestamp.iloc[breakout_idx])),
                             ts=int(x.timestamp.iloc[breakout_idx]), invalidation=level)
        # The breakout retest must occur at a fresh, side-aligned institutional
        # location (OB/FVG/confirmed S/R), not merely at an arbitrary price level.
        last = x.iloc[-1]
        zones = _institutional_zones(
            context or {}, side, float(last.close), atr, int(last.timestamp)
        )
        retest_idx, retest_zone = None, None
        for i in range(breakout_idx + 1, min(len(x) - 1, breakout_idx + MAX_RETEST_WAIT_BARS + 1)):
            row = x.iloc[i]
            touched_breakout = (
                float(row.low) <= level + 0.20 * atr
                and float(row.high) >= level - 0.20 * atr
            )
            held = float(row.close) > level if side == "BUY" else float(row.close) < level
            if not (touched_breakout and held):
                continue
            for zone in zones:
                if _row_touches_zone(row, zone, atr):
                    retest_idx, retest_zone = i, zone
                    break
            if retest_idx is not None:
                break
        if retest_idx is None:
            reason = "fresh_institutional_zone_unavailable" if not zones else "breakout_retest_not_at_institutional_zone"
            return _decision(DecisionState.WAITING_FOR_RETEST.value, setup, side,
                             reason,
                             evidence=("prior_compression", "atr_volume_expansion", "closed_breakout"),
                             rejection=("institutional_zone_retest_pending",),
                             event_id=_event_id(symbol, side, setup, int(x.timestamp.iloc[breakout_idx])),
                             ts=int(x.timestamp.iloc[breakout_idx]), invalidation=level, score=58.0)
        if len(x) - 1 - retest_idx > MAX_TRIGGER_WAIT_BARS:
            return _decision(DecisionState.EXPIRED.value, setup, side,
                             "post_breakout_retest_trigger_expired",
                             rejection=("trigger_not_confirmed_within_retest_window",),
                             event_id=_event_id(symbol, side, setup, int(x.timestamp.iloc[breakout_idx])),
                             ts=int(x.timestamp.iloc[breakout_idx]), invalidation=level)
        retest = x.iloc[retest_idx]
        if side == "BUY":
            trigger = float(last.close) > float(retest.high) and float(last.close) > float(last.open)
            extreme = min(float(retest.low), float(x.low.iloc[breakout_idx]))
        else:
            trigger = float(last.close) < float(retest.low) and float(last.close) < float(last.open)
            extreme = max(float(retest.high), float(x.high.iloc[breakout_idx]))
        event = _event_id(symbol, side, setup, int(x.timestamp.iloc[breakout_idx]))
        if not trigger:
            return _decision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup, side,
                             "post_retest_trigger_pending",
                             evidence=("prior_compression", "atr_volume_expansion", "closed_breakout", "retest"),
                             rejection=("directional_trigger_pending",), event_id=event,
                             ts=int(x.timestamp.iloc[breakout_idx]), invalidation=level, score=72.0)
        stop_anchor = min(extreme, float(retest_zone["low"])) if side == "BUY" else max(extreme, float(retest_zone["high"]))
        stop, stop_reason = StructuralStopLossEngine.calculate(side, setup, float(last.close), stop_anchor, atr)
        if stop is None:
            return _decision(DecisionState.REJECTED.value, setup, side, stop_reason, rejection=(stop_reason,))
        return _decision(
            DecisionState.ENTRY_READY.value, setup, side, "compression_expansion_retest_confirmed",
            evidence=("prior_compression", f"atr_expansion:{ratio:.2f}", f"volume_expansion:{volume_ratio:.2f}",
                      "closed_breakout", "post_breakout_retest", "post_retest_trigger",
                      f"institutional_zone_retest:{retest_zone['kind']}",
                      f"retested_zone_bounds:{float(retest_zone['low']):.12g}:{float(retest_zone['high']):.12g}",
                      f"retest_timestamp:{int(x.timestamp.iloc[retest_idx])}"),
            event_id=event, ts=int(x.timestamp.iloc[breakout_idx]), invalidation=level,
            stop=stop, score=82.0,
        )


class RangeLiquidityEngine:
    """Range-edge sweep and rejection; honours HABIBA's universal ADX >= 18 gate."""

    def analyze(self, symbol: str, side: str, frame: pd.DataFrame,
                now_ms: Optional[int] = None,
                context: Optional[Dict[str, Any]] = None) -> InstitutionalDecision:
        side = str(side or "").upper()
        setup = "RANGE_LIQUIDITY_REVERSAL"
        if side not in {"BUY", "SELL"} or not _valid_frame(frame):
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "invalid_or_insufficient_closed_data", rejection=("invalid_or_insufficient_closed_data",))
        x = frame.copy().reset_index(drop=True)
        if now_ms is not None:
            duration_ms = int((context or {}).get("timeframe_ms", 900_000))
            x = x[x.timestamp.astype("int64") + duration_ms <= int(now_ms)].reset_index(drop=True)
        if len(x) < 40:
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "insufficient_closed_candles", rejection=("insufficient_closed_candles",))
        atr = _atr(x)
        if not math.isfinite(atr) or atr <= 0:
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "atr_unavailable", rejection=("atr_unavailable",))
        # Wilder-style DI/ADX context; do not allow this setup to bypass HABIBA's
        # minimum ADX policy. The standalone bot's ADX < 18 rule is not imported.
        up = x.high.diff()
        down = -x.low.diff()
        plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=x.index)
        minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=x.index)
        tr = pd.concat([x.high - x.low, (x.high - x.close.shift(1)).abs(),
                        (x.low - x.close.shift(1)).abs()], axis=1).max(axis=1)
        smooth_tr = tr.ewm(alpha=1 / 14, adjust=False).mean()
        plus_di = 100 * plus_dm.ewm(alpha=1 / 14, adjust=False).mean() / smooth_tr.replace(0, np.nan)
        minus_di = 100 * minus_dm.ewm(alpha=1 / 14, adjust=False).mean() / smooth_tr.replace(0, np.nan)
        dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
        adx = dx.ewm(alpha=1 / 14, adjust=False).mean()
        adx_value = float(adx.iloc[-1]) if pd.notna(adx.iloc[-1]) else float("nan")
        if not math.isfinite(adx_value) or adx_value < 18.0:
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "universal_adx_minimum_not_met", rejection=("adx_below_18",))
        if adx_value >= 22.0:
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "range_regime_not_confirmed", rejection=("adx_not_in_range_regime",))
        prior = x.iloc[-21:-1]
        if len(prior) < 15:
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "range_history_insufficient", rejection=("range_history_insufficient",))
        last = x.iloc[-1]
        candle_range = float(last.high - last.low)
        if candle_range <= 0:
            return _decision(DecisionState.REJECTED.value, setup, side,
                             "invalid_rejection_candle", rejection=("invalid_rejection_candle",))
        body = abs(float(last.close - last.open))
        volume_base = float(prior.volume.mean())
        volume_ratio = float(last.volume) / volume_base if volume_base > 0 else 0.0
        if side == "BUY":
            boundary = float(prior.low.min())
            wick = min(float(last.open), float(last.close)) - float(last.low)
            sweep = float(last.low) < boundary and float(last.close) > boundary
            rejection = wick > 1.3 * max(body, 1e-12) and float(last.close) >= float(last.low) + 0.65 * candle_range
            extreme = float(last.low)
        else:
            boundary = float(prior.high.max())
            wick = float(last.high) - max(float(last.open), float(last.close))
            sweep = float(last.high) > boundary and float(last.close) < boundary
            rejection = wick > 1.3 * max(body, 1e-12) and float(last.close) <= float(last.low) + 0.35 * candle_range
            extreme = float(last.high)
        # A wick through a local 20-candle extreme is not enough by itself.
        # Require corroboration from a validated institutional zone or a matching
        # independent liquidity sweep classified by HABIBA's market context.
        latest_ts = int(last.timestamp)
        zones = _institutional_zones(
            context or {}, side, float(last.close), atr, latest_ts
        )
        zone_match = next((
            zone for zone in zones
            if (
                abs(float(zone["low"]) - boundary) <= 0.35 * atr
                or abs(float(zone["high"]) - boundary) <= 0.35 * atr
                or (float(zone["low"]) <= boundary <= float(zone["high"]))
            )
            # The sweep/rejection candle must actually trade into the institutional zone.
            and _row_touches_zone(last, zone, atr, tolerance_atr=0.0)
        ), None)
        liquidity = (context or {}).get("liquidity")
        liq_event = str(getattr(liquidity, "event", "") or "").upper()
        liq_direction = str(getattr(liquidity, "direction", "") or "").upper()
        liq_level = getattr(liquidity, "level", None)
        expected_direction = "BULLISH" if side == "BUY" else "BEARISH"
        liquidity_match = False
        try:
            liquidity_match = (
                liq_event in {"SWEEP", "GRAB"}
                and liq_direction == expected_direction
                and liq_level is not None
                and math.isfinite(float(liq_level))
                and abs(float(liq_level) - boundary) <= 0.35 * atr
            )
        except (TypeError, ValueError):
            liquidity_match = False
        if not sweep or not rejection or volume_ratio < 0.80:
            return _decision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup, side,
                             "range_sweep_rejection_not_confirmed",
                             evidence=(f"adx:{adx_value:.2f}",),
                             rejection=("sweep_rejection_or_volume_missing",),
                             event_id=_event_id(symbol, side, setup, int(last.timestamp)),
                             ts=int(last.timestamp), invalidation=boundary, score=48.0)
        if zone_match is None:
            return _decision(DecisionState.WAITING_FOR_CONFIRMATION.value, setup, side,
                             "institutional_zone_not_touched",
                             evidence=(f"adx:{adx_value:.2f}",),
                             rejection=("sweep_must_interact_with_aligned_ob_fvg_or_sr_zone",),
                             event_id=_event_id(symbol, side, setup, int(last.timestamp)),
                             ts=int(last.timestamp), invalidation=boundary, score=52.0)
        stop_anchor = extreme
        if zone_match is not None:
            stop_anchor = min(stop_anchor, float(zone_match["low"])) if side == "BUY" else max(stop_anchor, float(zone_match["high"]))
        stop, stop_reason = StructuralStopLossEngine.calculate(side, setup, float(last.close), stop_anchor, atr)
        if stop is None:
            return _decision(DecisionState.REJECTED.value, setup, side, stop_reason, rejection=(stop_reason,))
        return _decision(
            DecisionState.ENTRY_READY.value, setup, side, "range_edge_sweep_rejection_confirmed",
            evidence=("range_regime", f"adx:{adx_value:.2f}", "liquidity_sweep", "rejection_candle",
                      f"volume_ratio:{volume_ratio:.2f}",
                      f"institutional_location_confirmation:{zone_match['kind']}",
                      f"retested_zone_bounds:{float(zone_match['low']):.12g}:{float(zone_match['high']):.12g}",
                      *(("independent_liquidity_sweep_confirmation",) if liquidity_match else ()),
                      f"retest_timestamp:{latest_ts}"),
            event_id=_event_id(symbol, side, setup, int(last.timestamp)),
            ts=int(last.timestamp), invalidation=boundary, stop=stop, score=74.0,
        )
