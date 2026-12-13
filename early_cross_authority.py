"""Early institutional EMA9/session-VWAP cross authority.

Pure closed-candle analysis only. It never fetches market data or submits orders.
A fresh cross is eligible only when session VWAP, EMA9 alignment, ADX/+DI/-DI,
momentum, participation, and a nearby validated institutional zone agree.
"""
from __future__ import annotations

import math
import hashlib
from typing import Any, Dict, Iterable, Mapping

import numpy as np
import pandas as pd

from roro_confluence import compute_session_vwap


_REQUIRED = {"timestamp", "open", "high", "low", "close", "volume"}
MIN_BARS = 110
ADX_PERIOD = 14
MAX_CROSS_AGE_BARS = 2
MAX_EXTENSION_ATR = 0.75  # retained for diagnostics; final location is event-anchored
MAX_CROSS_ANCHOR_DISTANCE_ATR = 0.20
MAX_RELATED_ZONE_DISTANCE_ATR = 0.12
MAX_ZONE_DISTANCE_ATR = 1.25
RETEST_TOLERANCE_ATR = 0.15
MIN_ZONE_QUALITY_SCORE = 60.0


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _wilder(series: pd.Series, period: int = ADX_PERIOD) -> pd.Series:
    return series.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def _indicators(frame: pd.DataFrame) -> Dict[str, pd.Series]:
    high, low, close = frame.high, frame.low, frame.close
    previous_close = close.shift(1)
    tr = pd.concat([
        high - low, (high - previous_close).abs(), (low - previous_close).abs()
    ], axis=1).max(axis=1)
    up, down = high.diff(), -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    atr = _wilder(tr)
    plus_di = 100.0 * _wilder(plus_dm) / atr.replace(0.0, np.nan)
    minus_di = 100.0 * _wilder(minus_dm) / atr.replace(0.0, np.nan)
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    adx = _wilder(dx)
    ema9 = close.ewm(span=9, adjust=False).mean()
    ema10 = close.ewm(span=10, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    macd_signal = macd.ewm(span=9, adjust=False).mean()
    histogram = macd - macd_signal
    momentum = close.diff()
    tsi_num = momentum.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi_den = momentum.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100.0 * tsi_num / tsi_den.replace(0.0, np.nan)
    tsi_signal = tsi.ewm(span=13, adjust=False).mean()
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / 14, adjust=False, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / 14, adjust=False, min_periods=14).mean()
    rs = gain / loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    volume_base = frame.volume.shift(1).rolling(20, min_periods=10).mean()
    volume_ratio = frame.volume / volume_base.replace(0.0, np.nan)
    return {
        "atr": atr, "plus_di": plus_di, "minus_di": minus_di, "adx": adx,
        "ema9": ema9, "ema10": ema10, "ema50": ema50,
        "macd": macd, "macd_signal": macd_signal, "histogram": histogram,
        "tsi": tsi, "tsi_signal": tsi_signal, "rsi": rsi,
        "volume_ratio": volume_ratio,
    }


def _select_zone(
    zones: Iterable[Mapping[str, Any]], side: str, price: float, atr: float
) -> Dict[str, Any] | None:
    expected = "BULLISH" if side == "BUY" else "BEARISH"
    expected_sr = "SUPPORT" if side == "BUY" else "RESISTANCE"
    scored = []
    for raw in zones or []:
        if not isinstance(raw, Mapping):
            continue
        try:
            kind = str(raw.get("kind") or "").upper()
            low = float(raw.get("low"))
            high = float(raw.get("high"))
            if not (0 < low < high and _finite(low) and _finite(high)):
                continue
            distance = max(low - price, 0.0, price - high) / atr
            if distance > MAX_ZONE_DISTANCE_ATR:
                continue
            zone_status = str(raw.get("status") or "").upper()
            if zone_status in {"CONSUMED", "DAMAGED", "INVALID", "EXPIRED"}:
                continue
            touch_count = max(0, int(raw.get("touch_count", raw.get("touches", 0)) or 0))
            mitigation_count = max(0, int(raw.get("mitigation_count", raw.get("mitigations", 0)) or 0))
            # Repeatedly tested or heavily mitigated zones lose edge; do not
            # let a high nominal strength score disguise a depleted zone.
            if touch_count >= 4 or mitigation_count >= 2:
                continue
            sweep_confirmed = raw.get("sweep_confirmed") is True
            prior_rejection = raw.get("rejection_confirmed") is True
            if kind == "ORDER_BLOCK":
                definition = str(raw.get("zone_definition") or "").upper()
                direction = str(raw.get("direction") or "").upper()
                expected_definition = "BULLISH_LOW_TO_OPEN" if side == "BUY" else "BEARISH_OPEN_TO_HIGH"
                strength = float(raw.get("strength", 0) or 0)
                if (definition != expected_definition and direction != expected) or strength < 7.0:
                    continue
                base = 35.0 + min(25.0, strength * 2.5)
            elif kind == "FVG":
                size_atr = float(raw.get("size_atr", 0) or 0)
                if (str(raw.get("direction") or "").upper() != expected
                        or str(raw.get("status") or "").upper() not in {"UNFILLED", "PARTIALLY_FILLED"}
                        or size_atr < 0.08):
                    continue
                base = 25.0 + min(25.0, size_atr * 25.0)
            elif kind in {"SUPPORT", "RESISTANCE"}:
                strength = float(raw.get("strength", 0) or 0)
                tradeability = str(raw.get("tradeability") or "").upper()
                if (kind != expected_sr
                        or str(raw.get("status") or "").upper() not in {"CONFIRMED", "FLIPPED_CONFIRMED"}
                        or tradeability in {"CONSUMED_OR_DAMAGED", "LOW_QUALITY", "OBSERVE_ONLY", "WAIT_BREAKOUT_OR_RETEST"}
                        or strength < 55.0):
                    continue
                base = 32.0 + min(25.0, strength * 0.25)
            else:
                continue
            quality_adjustment = (
                (10.0 if sweep_confirmed else 0.0)
                + (5.0 if prior_rejection else 0.0)
                - min(12.0, touch_count * 3.0)
                - min(12.0, mitigation_count * 6.0)
            )
            score = (
                base + max(0.0, 20.0 * (1.0 - distance / MAX_ZONE_DISTANCE_ATR))
                + quality_adjustment
            )
            scored.append((score, distance, raw, low, high, kind, touch_count,
                           mitigation_count, sweep_confirmed, prior_rejection))
        except (TypeError, ValueError, OverflowError):
            continue
    if not scored:
        return None
    scored.sort(key=lambda row: (row[0], -row[1]), reverse=True)
    best = scored[0]
    confluence = sum(
        1 for row in scored[1:]
        if max(best[3], row[3]) <= min(best[4], row[4]) + atr * 0.15
    )
    best_score = min(100.0, best[0] + min(15.0, confluence * 7.5))
    if best_score < MIN_ZONE_QUALITY_SCORE:
        return None
    created_ts = best[2].get("available_timestamp", best[2].get("timestamp"))
    source_id = str(best[2].get("zone_id") or best[2].get("id") or "").strip()
    if source_id:
        zone_id = source_id
    else:
        identity_text = "|".join((
            best[5], str(best[2].get("direction") or "").upper(),
            f"{best[3]:.12g}", f"{best[4]:.12g}", str(created_ts or ""),
        ))
        zone_id = "zone:" + hashlib.sha256(identity_text.encode("utf-8")).hexdigest()[:20]
    return {
        "zone_id": zone_id, "kind": best[5], "low": best[3], "high": best[4],
        "direction": str(best[2].get("direction") or ("BULLISH" if side == "BUY" else "BEARISH")).upper(),
        "distance_atr": round(best[1], 3),
        "quality_score": round(best_score, 2),
        "approval": "APPROVED",
        "status": str(best[2].get("status") or "UNKNOWN").upper(),
        "strength": float(best[2].get("strength", 0) or 0) if _finite(best[2].get("strength", 0) or 0) else None,
        "zone_definition": str(best[2].get("zone_definition") or ""),
        "created_timestamp": created_ts,
        "available_timestamp": created_ts,
        "confluence_count": confluence,
        "touch_count": best[6],
        "mitigation_count": best[7],
        "liquidity_sweep_confirmed": best[8],
        "prior_rejection_confirmed": best[9],
    }


def evaluate_early_institutional_cross(
    frame: Any,
    side: str,
    zones: Iterable[Mapping[str, Any]],
    timeframe_seconds: int = 900,
    now_ms: int | None = None,
    market_regime: Any = None,
) -> Dict[str, Any]:
    """Accept only a fresh EMA9/VWAP cross with a closed retest and full confirmation."""
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return {"status": "REJECT", "reason": "INVALID_ENTRY_SIDE"}
    if not isinstance(frame, pd.DataFrame) or not _REQUIRED.issubset(frame.columns):
        return {"status": "WAIT", "reason": "CROSS_OHLCV_UNAVAILABLE"}
    x = frame.loc[:, sorted(_REQUIRED)].copy()
    for col in _REQUIRED:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    x = x.dropna().sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    if len(x) < MIN_BARS or (x.volume < 0).any():
        return {"status": "WAIT", "reason": "CROSS_INSUFFICIENT_CLOSED_HISTORY"}
    if ((x[["open", "high", "low", "close"]] <= 0).any().any()
            or (x.high < x[["open", "close", "low"]].max(axis=1)).any()
            or (x.low > x[["open", "close", "high"]].min(axis=1)).any()):
        return {"status": "WAIT", "reason": "CROSS_INVALID_OHLCV"}
    if int(timeframe_seconds) <= 0:
        return {"status": "WAIT", "reason": "CROSS_INVALID_TIMEFRAME"}
    duration_ms = int(timeframe_seconds) * 1000
    now_value = int(now_ms if now_ms is not None else __import__("time").time() * 1000)
    x = x[x.timestamp + duration_ms <= now_value].reset_index(drop=True)
    if len(x) < MIN_BARS:
        return {"status": "WAIT", "reason": "CROSS_CLOSED_HISTORY_UNAVAILABLE"}
    if market_regime is not None:
        regime_state = str(getattr(market_regime, "state", "") or "").upper()
        regime_direction = str(getattr(market_regime, "direction", "") or "").upper()
        expected_regime_direction = "BULLISH" if direction == "BUY" else "BEARISH"
        if (not regime_state or regime_state in {"RANGE_OR_UNCLEAR", "RANGE", "CHOP", "CHOPPY", "COMPRESSION"}
                or regime_direction != expected_regime_direction):
            return {"status": "WAIT", "reason": "CROSS_REGIME_CHOP_OR_OPPOSING_STRUCTURE",
                    "regime_state": regime_state or "UNKNOWN",
                    "regime_direction": regime_direction or "UNKNOWN"}
    vwap = compute_session_vwap(x, timeframe_seconds=timeframe_seconds, now_ms=now_value)
    if vwap is None or len(vwap) != len(x):
        return {"status": "WAIT", "reason": "SESSION_VWAP_UNAVAILABLE"}
    ind = _indicators(x)
    cross_idx = None
    search_start = max(1, len(x) - MAX_CROSS_AGE_BARS - 1)
    for idx in range(len(x) - 1, search_start - 1, -1):
        previous_gap = float(ind["ema9"].iloc[idx - 1] - vwap.iloc[idx - 1])
        current_gap = float(ind["ema9"].iloc[idx] - vwap.iloc[idx])
        crossed = previous_gap <= 0 < current_gap if direction == "BUY" else previous_gap >= 0 > current_gap
        if crossed:
            cross_idx = idx
            break
    if cross_idx is None:
        return {"status": "WAIT", "reason": "NO_FRESH_EMA9_SESSION_VWAP_CROSS"}
    i, last = cross_idx, len(x) - 1
    needed = ["atr", "plus_di", "minus_di", "adx", "ema9", "ema10", "ema50",
              "macd", "macd_signal", "histogram", "tsi", "tsi_signal", "rsi", "volume_ratio"]
    if any(not _finite(ind[key].iloc[j]) for key in needed for j in {i, max(0, i - 2), last}):
        return {"status": "WAIT", "reason": "CROSS_INDICATOR_WARMUP"}
    atr = float(ind["atr"].iloc[i])
    if atr <= 0:
        return {"status": "WAIT", "reason": "CROSS_ATR_INVALID"}
    px = float(x.close.iloc[last])
    vwap_cross = float(vwap.iloc[i])
    vwap_now = float(vwap.iloc[last])
    ema9_cross = float(ind["ema9"].iloc[i])
    ema10_cross = float(ind["ema10"].iloc[i])
    ema50_cross = float(ind["ema50"].iloc[i])
    adx_cross, adx_old, adx_now = (float(ind["adx"].iloc[j]) for j in (i, i - 2, last))
    plus_cross, minus_cross = float(ind["plus_di"].iloc[i]), float(ind["minus_di"].iloc[i])
    plus_now, minus_now = float(ind["plus_di"].iloc[last]), float(ind["minus_di"].iloc[last])
    if direction == "BUY":
        ema_aligned = (ema9_cross > vwap_cross and ind["ema9"].iloc[last] > vwap_now
                       and ema9_cross > ema50_cross and ind["ema9"].iloc[last] > ind["ema50"].iloc[last])
        vwap_aligned = float(x.close.iloc[i]) > vwap_cross and px > vwap_now
        di_aligned = plus_cross > minus_cross and plus_now > minus_now
        macd_aligned = (
            ind["macd"].iloc[i] > ind["macd_signal"].iloc[i] and ind["histogram"].iloc[i] > 0
            and ind["macd"].iloc[last] > ind["macd_signal"].iloc[last] and ind["histogram"].iloc[last] > 0
        )
        tsi_aligned = (
            ind["tsi"].iloc[i] > ind["tsi_signal"].iloc[i] and ind["tsi"].iloc[i] > 0
            and ind["tsi"].iloc[last] > ind["tsi_signal"].iloc[last] and ind["tsi"].iloc[last] > 0
        )
        rsi_ok = 50.0 <= float(ind["rsi"].iloc[i]) <= 72.0
        histogram_growing = (ind["histogram"].iloc[i] >= ind["histogram"].iloc[i - 1]
                             and ind["histogram"].iloc[last] >= ind["histogram"].iloc[last - 1])
    else:
        ema_aligned = (ema9_cross < vwap_cross and ind["ema9"].iloc[last] < vwap_now
                       and ema9_cross < ema50_cross and ind["ema9"].iloc[last] < ind["ema50"].iloc[last])
        vwap_aligned = float(x.close.iloc[i]) < vwap_cross and px < vwap_now
        di_aligned = minus_cross > plus_cross and minus_now > plus_now
        macd_aligned = (
            ind["macd"].iloc[i] < ind["macd_signal"].iloc[i] and ind["histogram"].iloc[i] < 0
            and ind["macd"].iloc[last] < ind["macd_signal"].iloc[last] and ind["histogram"].iloc[last] < 0
        )
        tsi_aligned = (
            ind["tsi"].iloc[i] < ind["tsi_signal"].iloc[i] and ind["tsi"].iloc[i] < 0
            and ind["tsi"].iloc[last] < ind["tsi_signal"].iloc[last] and ind["tsi"].iloc[last] < 0
        )
        rsi_ok = 28.0 <= float(ind["rsi"].iloc[i]) <= 50.0
        histogram_growing = (ind["histogram"].iloc[i] <= ind["histogram"].iloc[i - 1]
                             and ind["histogram"].iloc[last] <= ind["histogram"].iloc[last - 1])
    adx_supported = adx_cross >= 18.0 and adx_cross > adx_old and adx_now >= 18.0
    di_spread = abs(plus_cross - minus_cross)
    di_supported = di_aligned and di_spread >= 3.0
    if not adx_supported:
        return {"status": "WAIT", "reason": "ADX_NOT_SUPPORTING_AT_CROSS",
                "adx_at_cross": round(adx_cross, 3), "adx_two_bars_before": round(adx_old, 3)}
    if not di_supported:
        return {"status": "WAIT", "reason": "DIRECTIONAL_DI_NOT_CONFIRMED_AT_CROSS",
                "plus_di": round(plus_cross, 3), "minus_di": round(minus_cross, 3)}
    if not ema_aligned or not vwap_aligned:
        return {"status": "WAIT", "reason": "EMA9_OR_SESSION_VWAP_NOT_ALIGNED_AT_CROSS"}
    if not macd_aligned or not tsi_aligned or not histogram_growing:
        return {"status": "WAIT", "reason": "MACD_TSI_MOMENTUM_NOT_SUPPORTING_AT_CROSS"}
    if not rsi_ok:
        return {"status": "WAIT", "reason": "RSI_EXHAUSTION_OR_MOMENTUM_NOT_CONFIRMED"}
    volume_ratio = float(ind["volume_ratio"].iloc[i])
    current_volume_ratio = float(ind["volume_ratio"].iloc[last])
    if volume_ratio < 0.90 or current_volume_ratio < 0.70:
        return {"status": "WAIT", "reason": "CROSS_VOLUME_PARTICIPATION_WEAK",
                "volume_ratio": round(volume_ratio, 3)}
    extension_ema = abs(px - float(ind["ema9"].iloc[last])) / atr
    extension_vwap = abs(px - vwap_now) / atr
    zone = _select_zone(zones, direction, px, atr)
    if zone is None:
        return {"status": "WAIT", "reason": "NO_STRONG_DIRECTIONAL_INSTITUTIONAL_ZONE"}
    # A continuation can move away from the live EMA/VWAP while pulling back
    # into its original institutional zone. Only the original cross anchor or
    # that exact validated zone can keep the entry alive.
    cross_anchor_low, cross_anchor_high = min(ema9_cross, vwap_cross), max(ema9_cross, vwap_cross)
    distance_to_cross = max(cross_anchor_low - px, 0.0, px - cross_anchor_high) / atr
    distance_to_zone = max(float(zone["low"]) - px, 0.0, px - float(zone["high"])) / atr
    if (distance_to_cross > MAX_CROSS_ANCHOR_DISTANCE_ATR
            and distance_to_zone > MAX_RELATED_ZONE_DISTANCE_ATR):
        return {
            "status": "REJECT", "reason": "EARLY_CROSS_ALREADY_EXTENDED_FROM_CROSS_AND_ZONE",
            "distance_to_cross_atr": round(distance_to_cross, 5),
            "distance_to_zone_atr": round(distance_to_zone, 5),
            "max_cross_distance_atr": MAX_CROSS_ANCHOR_DISTANCE_ATR,
            "max_zone_distance_atr": MAX_RELATED_ZONE_DISTANCE_ATR,
            "extension_ema_atr": round(extension_ema, 3),
            "extension_vwap_atr": round(extension_vwap, 3),
        }
    cross_ts = int(x.timestamp.iloc[i])
    zone_ts = zone.get("available_timestamp")
    if zone_ts is None:
        return {"status": "WAIT", "reason": "ZONE_TIMESTAMP_UNAVAILABLE"}
    try:
        if int(zone_ts) <= 0:
            return {"status": "WAIT", "reason": "ZONE_TIMESTAMP_INVALID"}
        if int(zone_ts) >= int(x.timestamp.iloc[last]):
            return {"status": "WAIT", "reason": "ZONE_NOT_KNOWN_BEFORE_RETEST"}
    except (TypeError, ValueError, OverflowError):
        return {"status": "WAIT", "reason": "ZONE_TIMESTAMP_INVALID"}
    retest_idx = None
    retest_anchor = None
    retest_anchor_low = retest_anchor_high = None
    for j in range(i + 1, last + 1):
        candle = x.iloc[j]
        if int(candle.timestamp) <= int(zone_ts):
            continue
        ema9_at_retest = float(ind["ema9"].iloc[j])
        vwap_at_retest = float(vwap.iloc[j])
        cross_band_low, cross_band_high = sorted((ema9_at_retest, vwap_at_retest))
        line = cross_band_high if direction == "BUY" else cross_band_low
        body = abs(float(candle.close) - float(candle.open))
        candle_range = max(float(candle.high) - float(candle.low), 1e-12)
        zone_low, zone_high = float(zone["low"]), float(zone["high"])
        tolerance = RETEST_TOLERANCE_ATR * atr
        zone_intersects = (
            float(candle.low) <= zone_high + tolerance
            and float(candle.high) >= zone_low - tolerance
        )
        if direction == "BUY":
            zone_touched = (
                zone_intersects
                and zone_low - tolerance <= float(candle.low) <= zone_high + tolerance
                and float(candle.low) <= line + tolerance
            )
            deep_zone_break = zone_intersects and float(candle.low) < zone_low - tolerance
            cross_touched = (
                float(candle.low) <= cross_band_high + tolerance
                and float(candle.high) >= cross_band_low - tolerance
            )
            zone_confirmed = (
                zone_touched and float(candle.close) > float(candle.open)
                and float(candle.close) > zone_high
            )
            cross_confirmed = (
                cross_touched and not deep_zone_break
                and float(candle.close) > float(candle.open)
                and float(candle.close) > cross_band_high
            )
            rejection_wick = min(float(candle.open), float(candle.close)) - float(candle.low)
        else:
            zone_touched = (
                zone_intersects
                and zone_low - tolerance <= float(candle.high) <= zone_high + tolerance
                and float(candle.high) >= line - tolerance
            )
            deep_zone_break = zone_intersects and float(candle.high) > zone_high + tolerance
            cross_touched = (
                float(candle.high) >= cross_band_low - tolerance
                and float(candle.low) <= cross_band_high + tolerance
            )
            zone_confirmed = (
                zone_touched and float(candle.close) < float(candle.open)
                and float(candle.close) < zone_low
            )
            cross_confirmed = (
                cross_touched and not deep_zone_break
                and float(candle.close) < float(candle.open)
                and float(candle.close) < cross_band_low
            )
            rejection_wick = float(candle.high) - max(float(candle.open), float(candle.close))
        # Prefer an approved OB/FVG/SR rejection when the candle confirms both.
        # Otherwise a clean EMA9/VWAP-band rejection is a valid cross-location retest.
        candidate_anchor = (
            "INSTITUTIONAL_ZONE" if zone_confirmed
            else "CROSS_RETEST" if cross_confirmed else None
        )
        if candidate_anchor and rejection_wick >= max(body * 0.5, candle_range * 0.12):
            retest_idx = j
            retest_anchor = candidate_anchor
            if candidate_anchor == "INSTITUTIONAL_ZONE":
                retest_anchor_low, retest_anchor_high = zone_low, zone_high
            else:
                retest_anchor_low, retest_anchor_high = cross_band_low, cross_band_high
    if retest_idx is None:
        return {"status": "WAIT", "reason": "CROSS_RETEST_PENDING",
                "cross_timestamp": int(x.timestamp.iloc[i]),
                "cross_age_bars": int(last - i)}
    retest_ts = int(x.timestamp.iloc[retest_idx])
    if int(zone_ts) >= retest_ts:
        return {"status": "WAIT", "reason": "ZONE_NOT_KNOWN_BEFORE_RETEST"}
    # Momentum must remain directionally aligned from the cross through the
    # actual retest candle; a temporary opposing MACD/TSI cross invalidates it.
    path = range(i, retest_idx + 1)
    if direction == "BUY":
        momentum_path_ok = all(
            float(ind["macd"].iloc[k]) > float(ind["macd_signal"].iloc[k])
            and float(ind["histogram"].iloc[k]) > 0
            and float(ind["tsi"].iloc[k]) > float(ind["tsi_signal"].iloc[k])
            and float(ind["tsi"].iloc[k]) > 0
            for k in path
        )
    else:
        momentum_path_ok = all(
            float(ind["macd"].iloc[k]) < float(ind["macd_signal"].iloc[k])
            and float(ind["histogram"].iloc[k]) < 0
            and float(ind["tsi"].iloc[k]) < float(ind["tsi_signal"].iloc[k])
            and float(ind["tsi"].iloc[k]) < 0
            for k in path
        )
    if not momentum_path_ok:
        return {"status": "WAIT", "reason": "MACD_TSI_OPPOSING_CROSS_DURING_RETEST"}
    retest_close = float(x.close.iloc[retest_idx])
    retest_ts = int(x.timestamp.iloc[retest_idx])
    trigger_ts = int(x.timestamp.iloc[last])
    if trigger_ts < retest_ts or trigger_ts - retest_ts > int(timeframe_seconds * 1000):
        return {"status": "WAIT", "reason": "POST_RETEST_TRIGGER_WINDOW_EXPIRED"}
    if trigger_ts > retest_ts:
        retest_candle, trigger_candle = x.iloc[retest_idx], x.iloc[last]
        if direction == "BUY":
            trigger_confirmed = (
                float(trigger_candle.close) > float(trigger_candle.open)
                and float(trigger_candle.close) > float(retest_candle.high)
            )
        else:
            trigger_confirmed = (
                float(trigger_candle.close) < float(trigger_candle.open)
                and float(trigger_candle.close) < float(retest_candle.low)
            )
        if not trigger_confirmed:
            return {"status": "WAIT", "reason": "POST_RETEST_TRIGGER_PENDING"}
    zone_identity = str(zone.get("zone_id") or "")
    if not zone_identity:
        return {"status": "WAIT", "reason": "CROSS_RELATED_ZONE_ID_MISSING"}
    cross_event_id = (
        f"{direction}:EMA9_SESSION_VWAP:{int(x.timestamp.iloc[i])}:"
        f"RETEST:{retest_ts}:TRIGGER:{trigger_ts}:ANCHOR:{retest_anchor}:ZONE:{zone_identity}"
    )
    return {
        "status": "ACCEPT", "reason": "EARLY_INSTITUTIONAL_CROSS_CONFIRMED",
        "side": direction, "cross_timestamp": cross_ts,
        "cross_event_id": cross_event_id, "retest_timestamp": retest_ts,
        "trigger_timestamp": trigger_ts, "retest_confirmed": True, "momentum_path_confirmed": True,
        "retest_anchor": retest_anchor,
        "retest_anchor_low": round(float(retest_anchor_low), 10),
        "retest_anchor_high": round(float(retest_anchor_high), 10),
        "cross_age_bars": int(last - i), "price": px, "atr": atr,
        "retest_close": retest_close,
        "retest_rejection_wick": round(
            (min(float(x.open.iloc[retest_idx]), retest_close) - float(x.low.iloc[retest_idx]))
            if direction == "BUY"
            else (float(x.high.iloc[retest_idx]) - max(float(x.open.iloc[retest_idx]), retest_close)),
            10,
        ),
        "ema9": round(ema9_cross, 10), "ema10": round(ema10_cross, 10),
        "ema50": round(ema50_cross, 10), "session_vwap": round(vwap_cross, 10),
        "adx": round(adx_cross, 3), "adx_rising": True,
        "plus_di": round(plus_cross, 3), "minus_di": round(minus_cross, 3),
        "di_spread": round(di_spread, 3), "macd": "SUPPORTING", "tsi": "SUPPORTING",
        "rsi": round(float(ind["rsi"].iloc[i]), 2),
        "volume_ratio": round(volume_ratio, 3),
        "extension_ema_atr": round(extension_ema, 3),
        "extension_vwap_atr": round(extension_vwap, 3),
        "distance_to_cross_atr": round(distance_to_cross, 5),
        "distance_to_zone_atr": round(distance_to_zone, 5),
        "max_cross_distance_atr": MAX_CROSS_ANCHOR_DISTANCE_ATR,
        "max_zone_distance_atr": MAX_RELATED_ZONE_DISTANCE_ATR,
        "selected_anchor": "CROSS_ANCHOR" if distance_to_cross <= MAX_CROSS_ANCHOR_DISTANCE_ATR else "INSTITUTIONAL_ZONE",
        "zone": zone,
        "zone_quality_approval": zone.get("approval") == "APPROVED",
    }
