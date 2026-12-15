"""Deterministic, exchange-independent adaptive trade-management intelligence.

Uses completed candles for regime/indicator context and the active candle only
for intrabar wick/sweep/retracement evidence. It never submits or modifies orders.
"""
from __future__ import annotations

import math
from typing import Any, Dict

import pandas as pd


def _num(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _directional_indicators(frame: pd.DataFrame, period: int = 14):
    high = pd.to_numeric(frame["high"], errors="coerce")
    low = pd.to_numeric(frame["low"], errors="coerce")
    close = pd.to_numeric(frame["close"], errors="coerce")
    up = high.diff()
    down = -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    tr = pd.concat([(high-low), (high-close.shift()).abs(),
                    (low-close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1.0/period, adjust=False, min_periods=period).mean()
    plus = 100.0 * plus_dm.ewm(alpha=1.0/period, adjust=False, min_periods=period).mean() / atr.replace(0, float("nan"))
    minus = 100.0 * minus_dm.ewm(alpha=1.0/period, adjust=False, min_periods=period).mean() / atr.replace(0, float("nan"))
    dx = 100.0 * (plus-minus).abs() / (plus+minus).replace(0, float("nan"))
    adx = dx.ewm(alpha=1.0/period, adjust=False, min_periods=period).mean()
    return atr, plus, minus, adx


def _momentum(frame: pd.DataFrame):
    close = pd.to_numeric(frame["close"], errors="coerce")
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    hist = macd - macd.ewm(span=9, adjust=False).mean()
    delta = close.diff()
    sm = delta.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    sa = delta.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100.0 * sm / sa.replace(0, float("nan"))
    tsi_spread = tsi - tsi.ewm(span=13, adjust=False).mean()
    return hist, tsi_spread



def _session_vwap(frame: pd.DataFrame) -> pd.Series:
    """Calculate OHLC4 session VWAP using UTC day boundaries and positive volume."""
    if not isinstance(frame, pd.DataFrame) or "timestamp" not in frame.columns:
        return pd.Series(float("nan"), index=frame.index, dtype=float)
    stamps = pd.to_numeric(frame["timestamp"], errors="coerce")
    valid_stamps = stamps.dropna()
    if valid_stamps.empty:
        return pd.Series(float("nan"), index=frame.index, dtype=float)
    scale = 86_400_000.0 if float(valid_stamps.median()) > 1e12 else 86_400.0
    session_key = (stamps // scale).where(stamps.notna())
    typical = (
        pd.to_numeric(frame["open"], errors="coerce")
        + pd.to_numeric(frame["high"], errors="coerce")
        + pd.to_numeric(frame["low"], errors="coerce")
        + pd.to_numeric(frame["close"], errors="coerce")
    ) / 4.0
    volume = pd.to_numeric(frame["volume"], errors="coerce").clip(lower=0.0)
    cumulative_pv = (typical * volume).groupby(session_key).cumsum()
    cumulative_volume = volume.groupby(session_key).cumsum().replace(0.0, float("nan"))
    return cumulative_pv / cumulative_volume


def _momentum_reversal_confirmed(side: str, hist_now: float, hist_prev: float,
                                 tsi_now: float, tsi_prev: float) -> bool:
    """Require MACD histogram and TSI to remain adverse for two closed bars."""
    direction = str(side or "").upper()
    if direction not in {"BUY", "SELL"}:
        return False
    sign = 1.0 if direction == "BUY" else -1.0
    h_now, h_prev = hist_now * sign, hist_prev * sign
    t_now, t_prev = tsi_now * sign, tsi_prev * sign
    return bool(
        h_now < 0.0 and h_prev < 0.0
        and t_now < 0.0 and t_prev < 0.0
        and h_now <= h_prev and t_now <= t_prev
    )


def _classify_entry_quality(side: str, ema9_distance_atr: float, vwap_distance_atr: float,
                            pre_entry_move_atr: float, retest_confirmed: bool,
                            rejection_against: bool, momentum_opposed: bool) -> str:
    """Classify immutable entry quality from directional, ATR-normalized evidence."""
    direction = str(side or "").upper()
    if direction not in {"BUY", "SELL"}:
        return "UNKNOWN"
    # Inputs are already normalized in the trade direction by the caller:
    # positive always means extended in the position's favor for both BUY/SELL.
    ema_extension = max(0.0, _num(ema9_distance_atr))
    vwap_extension = max(0.0, _num(vwap_distance_atr))
    prior_run = max(0.0, _num(pre_entry_move_atr))

    # A reclaimed EMA9/VWAP retest takes precedence over extension. This
    # protects orderly pullbacks even when the broader trend has travelled far.
    if retest_confirmed and not rejection_against and not momentum_opposed:
        return "HEALTHY_PULLBACK"

    # Late means price has travelled away from both dynamic references without
    # a valid retest. A single stretched EMA reading is not enough.
    if (
        not retest_confirmed
        and ema_extension >= 0.85
        and vwap_extension >= 0.60
        and prior_run >= 1.50
    ):
        return "LATE_ENTRY"

    # Early entries are close to both references and before a material run.
    if (
        ema_extension <= 0.60
        and vwap_extension <= 0.60
        and prior_run <= 1.25
        and not rejection_against
        and not momentum_opposed
    ):
        return "EARLY_ENTRY"
    return "UNKNOWN"


def _latest_confirmed_swings(frame: pd.DataFrame, left: int = 2, right: int = 2):
    """Return the latest confirmed pivot high/low using only closed history.

    A pivot is eligible only after its right-hand confirmation candles exist.
    The final row is excluded from pivot candidates so a just-closed breakout
    candle cannot define the level it is simultaneously breaking.
    """
    if not isinstance(frame, pd.DataFrame) or len(frame) < left + right + 5:
        return None, None
    history = frame.iloc[:-1]
    highs = pd.to_numeric(history["high"], errors="coerce").to_numpy(dtype=float)
    lows = pd.to_numeric(history["low"], errors="coerce").to_numpy(dtype=float)
    swing_high = None
    swing_low = None
    for i in range(left, len(history) - right):
        h_window = highs[i-left:i+right+1]
        l_window = lows[i-left:i+right+1]
        if not (math.isfinite(highs[i]) and math.isfinite(lows[i])):
            continue
        if highs[i] >= max(h_window) and (highs[i] > max(h_window[:left]) or highs[i] > max(h_window[left+1:])):
            swing_high = float(highs[i])
        if lows[i] <= min(l_window) and (lows[i] < min(l_window[:left]) or lows[i] < min(l_window[left+1:])):
            swing_low = float(lows[i])
    return swing_high, swing_low


def evaluate_trade_management_snapshot(
    closed_frame: Any,
    active_candle: Any,
    *,
    side: str,
    entry_price: float,
    mark_price: float,
    stop_price: float = 0.0,
    entry_timestamp: float = 0.0,
    peak_price: float = 0.0,
    profit_mode: str = "TWO_STAGE_50_50",
    leverage: float = 20.0,
    smart_money_state: Any = None,
) -> Dict[str, Any]:
    """Return regime, late-entry, live-reversal and profit-lock evidence.

    Percent thresholds refer to underlying price movement, not leveraged ROE.
    """
    direction = str(side or "").upper()
    result: Dict[str, Any] = {
        "valid": False, "market_regime": "UNKNOWN", "entry_timing": "UNKNOWN",
        "entry_quality": "UNKNOWN", "management_profile": "UNKNOWN",
        "late_entry": False, "reversal_score": 0.0, "reversal_confirmed": False,
        "momentum_reversal_confirmed": False, "entry_retest_confirmed": False,
        "entry_rejection_against": False, "entry_momentum_opposed": False,
        "entry_ema9_distance_atr": 0.0, "entry_vwap_distance_atr": 0.0,
        "pre_entry_move_atr": 0.0, "entry_ema9": 0.0, "entry_vwap": 0.0,
        "reversal_type": "NONE", "favorable_excursion_pct": 0.0,
        "current_favorable_pct": 0.0, "pullback_pct": 0.0,
        "retracement_confirmed": False, "liquidity_sweep": False,
        "rejection_confirmed": False, "capture_tier_pct": 0.0,
        "stop_distance_pct": 0.0, "stop_risk_warning": False,
        "distance_to_stop_pct": 0.0, "structure_break": False,
        "entry_market_regime": "UNKNOWN", "gross_roe_at_tier_pct": 0.0,
        "adx": 0.0, "di_plus": 0.0, "di_minus": 0.0,
        "macd_histogram": 0.0, "tsi_spread": 0.0, "rsi": 50.0,
        "volume_ratio": 0.0, "atr": 0.0,
        "efficiency_ratio": 0.0, "candle_overlap_ratio": 0.0,
        "directional_persistence": 0.0, "atr_expansion_ratio": 0.0,
        "closed_structure_break": False,
        "reason": "insufficient_valid_data",
    }
    if direction not in {"BUY", "SELL"} or not isinstance(closed_frame, pd.DataFrame):
        return result
    required = {"open", "high", "low", "close", "volume"}
    # EMA200 is part of the trend-quality decision. Do not initialize it
    # from a short 60-180 bar slice and treat that unstable value as confirmed.
    # The manager requests 401 rows so one forming candle can be excluded while
    # retaining 400 closed bars for a meaningful EMA200 warm-up.
    if not required.issubset(closed_frame.columns) or len(closed_frame) < 400:
        return result
    frame = closed_frame.tail(400).copy()
    for col in required:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close", "volume"])
    if len(frame) < 400 or (frame["close"] <= 0).any():
        return result
    entry, mark = _num(entry_price), _num(mark_price)
    if entry <= 0 or mark <= 0:
        return result

    atr_s, plus_s, minus_s, adx_s = _directional_indicators(frame)
    hist_s, tsi_s = _momentum(frame)
    close = frame["close"]
    ema9 = close.ewm(span=9, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    ema200 = close.ewm(span=200, adjust=False).mean()
    vwap_s = _session_vwap(frame)
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    # A monotonic rise has zero average loss and therefore RSI=100;
    # a monotonic decline has zero average gain and RSI=0. Avoid NaN here:
    # NaN was silently converted to the neutral default (50), hiding exhausted
    # entries exactly when the late-entry guard needed the signal.
    rs = gain / loss.replace(0, float("nan"))
    rsi_s = 100.0 - 100.0 / (1.0 + rs)
    rsi_s = rsi_s.mask((loss == 0) & (gain > 0), 100.0)
    rsi_s = rsi_s.mask((gain == 0) & (loss > 0), 0.0)
    rsi_s = rsi_s.mask((gain == 0) & (loss == 0), 50.0)
    # Compare the latest closed candle's participation to prior bars only.
    vol_avg = frame["volume"].shift(1).rolling(20, min_periods=10).mean()
    atr = _num(atr_s.iloc[-1])
    adx = _num(adx_s.iloc[-1])
    plus, minus = _num(plus_s.iloc[-1]), _num(minus_s.iloc[-1])
    hist_now, hist_prev = _num(hist_s.iloc[-1]), _num(hist_s.iloc[-2])
    tsi_now, tsi_prev = _num(tsi_s.iloc[-1]), _num(tsi_s.iloc[-2])
    rsi = _num(rsi_s.iloc[-1], 50.0)
    volume_ratio = _num(frame["volume"].iloc[-1] / vol_avg.iloc[-1]) if _num(vol_avg.iloc[-1]) > 0 else 0.0
    if atr <= 0 or not all(math.isfinite(x) for x in (adx, plus, minus, hist_now, tsi_now, rsi)):
        return result

    di_gap = abs(plus-minus)
    di_aligned = plus > minus if direction == "BUY" else minus > plus
    ema_aligned = (ema9.iloc[-1] > ema50.iloc[-1] > ema200.iloc[-1]) if direction == "BUY" else (ema9.iloc[-1] < ema50.iloc[-1] < ema200.iloc[-1])
    macd_support = hist_now > 0 if direction == "BUY" else hist_now < 0
    tsi_support = tsi_now > 0 if direction == "BUY" else tsi_now < 0

    # Multi-factor regime evidence from completed candles only. Efficiency ratio
    # distinguishes directional travel from chop; overlap and persistence stop
    # ADX alone from declaring a trend or a range.
    recent_close = close.tail(21)
    path_length = float(recent_close.diff().abs().sum())
    efficiency_ratio = (
        abs(float(recent_close.iloc[-1]) - float(recent_close.iloc[0])) / path_length
        if path_length > 0 else 0.0
    )
    recent_ranges = frame.tail(20)
    overlaps = []
    for idx in range(1, len(recent_ranges)):
        previous = recent_ranges.iloc[idx - 1]
        current_bar = recent_ranges.iloc[idx]
        overlap = max(
            0.0,
            min(float(previous["high"]), float(current_bar["high"]))
            - max(float(previous["low"]), float(current_bar["low"])),
        )
        denominator = max(
            min(
                float(previous["high"] - previous["low"]),
                float(current_bar["high"] - current_bar["low"]),
            ),
            1e-12,
        )
        overlaps.append(min(1.0, overlap / denominator))
    candle_overlap_ratio = (sum(overlaps) / len(overlaps)) if overlaps else 1.0
    directional_changes = close.diff().tail(8).dropna()
    if direction == "BUY":
        directional_persistence = float((directional_changes > 0).mean()) if len(directional_changes) else 0.0
    else:
        directional_persistence = float((directional_changes < 0).mean()) if len(directional_changes) else 0.0
    atr_baseline = _num(atr_s.tail(20).mean())
    atr_expansion_ratio = atr / atr_baseline if atr_baseline > 0 else 0.0

    # A confirmed close beyond a previously confirmed swing is structural
    # damage; an intrabar wick is not enough to demote a trend.
    closed_swing_high, closed_swing_low = _latest_confirmed_swings(frame)
    last_closed_price = _num(close.iloc[-1])
    closed_structure_break = bool(
        (direction == "BUY" and closed_swing_low is not None and last_closed_price < closed_swing_low)
        or (direction == "SELL" and closed_swing_high is not None and last_closed_price > closed_swing_high)
    )
    trend_evidence = (
        adx >= 22.0 and di_aligned and di_gap >= 4.0 and ema_aligned
        and macd_support and tsi_support
        and efficiency_ratio >= 0.30 and directional_persistence >= 0.625
        and candle_overlap_ratio <= 0.68 and not closed_structure_break
    )
    range_evidence_count = sum((
        adx < 18.0,
        di_gap <= 4.0,
        efficiency_ratio <= 0.24,
        candle_overlap_ratio >= 0.58,
        directional_persistence <= 0.50,
        atr_expansion_ratio <= 0.92,
        0.0 < volume_ratio <= 0.80,
    ))
    if trend_evidence:
        regime = "TREND"
    elif range_evidence_count >= 3 and (efficiency_ratio <= 0.28 or candle_overlap_ratio >= 0.62):
        regime = "RANGE"
    else:
        regime = "TRANSITION"

    # Resolve the original entry candle, not the current mark. Entry timing is
    # therefore stable as the open trade evolves.
    entry_late = False
    entry_timing = "UNKNOWN"
    entry_quality = "UNKNOWN"
    entry_i = None
    entry_ema9 = entry_vwap = 0.0
    entry_ema_distance = entry_vwap_distance = pre_entry_move = 0.0
    entry_retest = entry_rejection_against = entry_momentum_opposed = False
    try:
        entry_ts = _num(entry_timestamp)
        if "timestamp" in frame.columns and entry_ts > 0:
            stamps = pd.to_numeric(frame["timestamp"], errors="coerce")
            valid_stamps = stamps.dropna()
            timestamp_scale = 1000.0 if not valid_stamps.empty and float(valid_stamps.median()) > 1e12 else 1.0
            normalized_entry_ts = entry_ts * timestamp_scale
            idx = (stamps-normalized_entry_ts).abs().idxmin()
            if abs(_num(stamps.loc[idx])-normalized_entry_ts) <= 2 * 900.0 * timestamp_scale:
                entry_i = int(frame.index.get_loc(idx))
                entry_ema9 = _num(ema9.loc[idx])
                entry_vwap = _num(vwap_s.loc[idx])
                atr_at = _num(atr_s.loc[idx])
                rsi_at = _num(rsi_s.loc[idx], 50.0)
                sign = 1.0 if direction == "BUY" else -1.0
                if atr_at > 0 and entry_ema9 > 0:
                    entry_ema_distance = sign * (entry-entry_ema9) / atr_at
                    entry_vwap_distance = sign * (entry-entry_vwap) / atr_at if entry_vwap > 0 else 0.0
                    start_i = max(0, entry_i-6)
                    start_close = _num(frame["close"].iloc[start_i])
                    pre_entry_move = sign * (entry-start_close) / atr_at if start_close > 0 else 0.0

                    # A retest needs a real touch into EMA9/VWAP tolerance and
                    # a close back in trade direction. A passing wick alone is
                    # not a retest confirmation.
                    for candidate_i in range(max(0, entry_i-2), entry_i+1):
                        row = frame.iloc[candidate_i]
                        candidate_atr = _num(atr_s.iloc[candidate_i])
                        if candidate_atr <= 0:
                            continue
                        bar_open = _num(row["open"])
                        bar_high = _num(row["high"])
                        bar_low = _num(row["low"])
                        bar_close = _num(row["close"])
                        levels = [
                            _num(ema9.iloc[candidate_i]),
                            _num(vwap_s.iloc[candidate_i]),
                        ]
                        for level in levels:
                            if level <= 0:
                                continue
                            tolerance = max(candidate_atr*0.20, entry*0.0003)
                            touched = bar_low <= level+tolerance and bar_high >= level-tolerance
                            reclaimed = (
                                bar_close > bar_open and bar_close >= level
                                if direction == "BUY"
                                else bar_close < bar_open and bar_close <= level
                            )
                            if touched and reclaimed:
                                entry_retest = True
                                break
                        if entry_retest:
                            break

                    entry_row = frame.iloc[entry_i]
                    entry_open = _num(entry_row["open"])
                    entry_high = _num(entry_row["high"])
                    entry_low = _num(entry_row["low"])
                    entry_close = _num(entry_row["close"])
                    entry_body = abs(entry_close-entry_open)
                    entry_upper_wick = max(0.0, entry_high-max(entry_open, entry_close))
                    entry_lower_wick = max(0.0, min(entry_open, entry_close)-entry_low)
                    entry_rejection_against = bool(
                        (direction == "BUY" and entry_close < entry_open
                         and entry_upper_wick >= max(entry_body*1.25, atr_at*0.12))
                        or
                        (direction == "SELL" and entry_close > entry_open
                         and entry_lower_wick >= max(entry_body*1.25, atr_at*0.12))
                    )
                    if entry_i >= 1:
                        entry_momentum_opposed = _momentum_reversal_confirmed(
                            direction, _num(hist_s.iloc[entry_i]), _num(hist_s.iloc[entry_i-1]),
                            _num(tsi_s.iloc[entry_i]), _num(tsi_s.iloc[entry_i-1]),
                        )
                    entry_quality = (
                        _classify_entry_quality(
                            direction, entry_ema_distance, entry_vwap_distance,
                            pre_entry_move, entry_retest, entry_rejection_against,
                            entry_momentum_opposed,
                        )
                        if entry_vwap > 0.0 else "UNKNOWN"
                    )
                    entry_late = entry_quality == "LATE_ENTRY"
                    entry_timing = "LATE" if entry_late else "ON_TIME" if entry_quality != "UNKNOWN" else "UNKNOWN"

                    entry_adx = _num(adx_s.loc[idx])
                    entry_plus = _num(plus_s.loc[idx])
                    entry_minus = _num(minus_s.loc[idx])
                    entry_di_aligned = entry_plus > entry_minus if direction == "BUY" else entry_minus > entry_plus
                    entry_hist = _num(hist_s.loc[idx])
                    entry_tsi = _num(tsi_s.loc[idx])
                    entry_momentum_aligned = (entry_hist > 0 and entry_tsi > 0) if direction == "BUY" else (entry_hist < 0 and entry_tsi < 0)
                    entry_ema_aligned = (_num(ema9.loc[idx]) > _num(ema50.loc[idx]) > _num(ema200.loc[idx])) if direction == "BUY" else (_num(ema9.loc[idx]) < _num(ema50.loc[idx]) < _num(ema200.loc[idx]))
                    if entry_adx < 18.0:
                        entry_regime = "RANGE"
                    elif entry_adx >= 22.0 and entry_di_aligned and entry_momentum_aligned and entry_ema_aligned:
                        entry_regime = "TREND"
                    else:
                        entry_regime = "TRANSITION"
                    result["entry_market_regime"] = entry_regime
    except (TypeError, ValueError, KeyError, IndexError):
        pass

    entry_evidence = {
        "entry_quality": entry_quality,
        "management_profile": "RANGE_SCALP" if str(profit_mode or "").upper() == "RANGE_SCALP" else entry_quality,
        "entry_ema9": entry_ema9, "entry_vwap": entry_vwap,
        "entry_ema9_distance_atr": round(entry_ema_distance, 4),
        "entry_vwap_distance_atr": round(entry_vwap_distance, 4),
        "pre_entry_move_atr": round(pre_entry_move, 4),
        "entry_retest_confirmed": bool(entry_retest),
        "entry_rejection_against": bool(entry_rejection_against),
        "entry_momentum_opposed": bool(entry_momentum_opposed),
    }
    result.update(entry_evidence)

    # Active candle is used only if a current OHLC row is explicitly supplied.
    bar = active_candle if isinstance(active_candle, dict) else {}
    o, h, lo = _num(bar.get("open")), _num(bar.get("high")), _num(bar.get("low"))
    if not (o > 0 and h >= o and lo > 0 and lo <= o and h >= lo):
        result.update({
            "valid": True, "market_regime": regime, "entry_timing": entry_timing,
            "late_entry": entry_late, "reason": "no_verified_active_candle",
            "adx": round(adx, 3), "di_plus": round(plus, 3), "di_minus": round(minus, 3),
            "macd_histogram": hist_now, "tsi_spread": tsi_now, "rsi": round(rsi, 2),
            "volume_ratio": round(volume_ratio, 3), "atr": atr,
            "efficiency_ratio": round(efficiency_ratio, 4),
            "candle_overlap_ratio": round(candle_overlap_ratio, 4),
            "directional_persistence": round(directional_persistence, 4),
            "atr_expansion_ratio": round(atr_expansion_ratio, 4),
            "closed_structure_break": closed_structure_break,
        })
        return result
    body = abs(mark-o)
    upper_wick = max(0.0, h-max(o, mark))
    lower_wick = max(0.0, min(o, mark)-lo)
    if direction == "BUY":
        favorable_peak = max(h, _num(peak_price, entry))
        mfe = max(0.0, (favorable_peak-entry)/entry*100.0)
        current_move = (mark-entry)/entry*100.0
        pullback = max(0.0, (favorable_peak-mark)/entry*100.0)
        reversal_wick = upper_wick
        opposing_bar = mark < o
        sweep = h > _num(frame["high"].tail(10).max()) and mark < _num(frame["high"].tail(10).max())
        adverse_di = minus > plus
        momentum_fading = hist_now < hist_prev and tsi_now < tsi_prev
        momentum_opposed = hist_now < 0 and tsi_now < 0
        rsi_reversal = rsi < 55.0
    else:
        favorable_peak = min(lo, _num(peak_price, entry)) if _num(peak_price, entry) > 0 else lo
        mfe = max(0.0, (entry-favorable_peak)/entry*100.0)
        current_move = (entry-mark)/entry*100.0
        pullback = max(0.0, (mark-favorable_peak)/entry*100.0)
        reversal_wick = lower_wick
        opposing_bar = mark > o
        sweep = lo < _num(frame["low"].tail(10).min()) and mark > _num(frame["low"].tail(10).min())
        adverse_di = plus > minus
        momentum_fading = hist_now > hist_prev and tsi_now > tsi_prev
        momentum_opposed = hist_now > 0 and tsi_now > 0
        rsi_reversal = rsi > 45.0

    min_retrace = max(atr*0.10, entry*0.0005)
    retraced = pullback*entry/100.0 >= min_retrace
    wick_rejection = reversal_wick >= max(body*1.25, atr*0.12) and opposing_bar
    sweep_rejection = bool(sweep and opposing_bar)
    live_rejection = bool(wick_rejection or sweep_rejection)
    momentum_reversal = _momentum_reversal_confirmed(direction, hist_now, hist_prev, tsi_now, tsi_prev)
    volume_impulse = volume_ratio >= 1.15
    adx_fading = _num(adx_s.iloc[-1])- _num(adx_s.iloc[-2]) < 0
    score = 0.0
    reasons = []
    if retraced: score += 1.0; reasons.append("intrabar_retracement")
    if wick_rejection: score += 2.0; reasons.append("countertrend_long_wick")
    if sweep: score += 2.0; reasons.append("liquidity_sweep_and_reclaim")
    if momentum_fading: score += 1.0; reasons.append("macd_tsi_momentum_fading")
    if momentum_opposed: score += 1.5; reasons.append("macd_tsi_opposed")
    if adverse_di: score += 1.5; reasons.append("di_direction_flipped")
    if adx_fading: score += 0.5; reasons.append("adx_fading")
    if volume_impulse: score += 0.75; reasons.append("volume_impulse")
    if rsi_reversal: score += 0.5; reasons.append("rsi_reversal")
    smart = smart_money_state if isinstance(smart_money_state, dict) else {}
    banker = _num(smart.get("banker_pressure"), 50.0)
    retailer = _num(smart.get("retailer_pressure"), 50.0)
    smart_bias = str(smart.get("institutional_bias") or "NEUTRAL").upper()
    smart_opposed = (
        (direction == "BUY" and (smart_bias == "SELL" or retailer > banker + 8.0))
        or (direction == "SELL" and (smart_bias == "BUY" or banker > retailer + 8.0))
    )
    if smart_opposed: score += 1.0; reasons.append("smart_money_flow_opposes_position")
    stop_distance = abs(entry-_num(stop_price))/entry*100.0 if _num(stop_price) > 0 else 0.0
    distance_to_stop = abs(mark-_num(stop_price))/entry*100.0 if _num(stop_price) > 0 else 999.0
    # Structural invalidation is measured against the latest confirmed swing,
    # not the immediately preceding candle's noise. The close must break the
    # level; an intrabar wick is only reversal evidence, never a confirmed BOS.
    swing_high, swing_low = _latest_confirmed_swings(frame)
    last_closed = _num(frame["close"].iloc[-1])
    structure_break = bool(
        (direction == "BUY" and swing_low is not None and last_closed < swing_low)
        or (direction == "SELL" and swing_high is not None and last_closed > swing_high)
    )
    if structure_break:
        score += 2.0
        reasons.append("active_price_breaks_last_closed_structure")
    confirmed = bool(
        retraced and (sweep or wick_rejection or structure_break)
        and momentum_reversal
        and score >= (7.0 if regime == "TREND" and not entry_late else 5.5)
    )
    stop_near = bool(_num(stop_price) > 0 and distance_to_stop <= max((atr/entry)*0.50*100.0, 0.10))
    stop_warning = bool(current_move > 0 and ((stop_near and (confirmed or entry_late)) or (entry_late and mfe >= 0.25 and pullback >= max(0.10, mfe*0.50))))
    tier = max((x for x in (0.25, 0.50, 1.00, 2.00) if mfe >= x), default=0.0)
    result.update({
        "valid": True, "market_regime": regime, "entry_timing": entry_timing,
        "entry_quality": entry_quality,
        "management_profile": "RANGE_SCALP" if str(profit_mode or "").upper() == "RANGE_SCALP" else entry_quality,
        "late_entry": entry_late, "reversal_score": round(score, 2),
        "reversal_confirmed": confirmed,
        "momentum_reversal_confirmed": momentum_reversal, "reversal_type": "LIQUIDITY_SWEEP" if sweep else "WICK_REJECTION" if wick_rejection else "STRUCTURE_BREAK" if structure_break else "MOMENTUM_FADE" if momentum_fading else "NONE",
        "favorable_excursion_pct": round(mfe, 5), "current_favorable_pct": round(current_move, 5),
        "pullback_pct": round(pullback, 5), "retracement_confirmed": retraced,
        "liquidity_sweep": bool(sweep), "rejection_confirmed": live_rejection,
        "capture_tier_pct": tier, "stop_distance_pct": round(stop_distance, 5),
        "stop_risk_warning": stop_warning, "distance_to_stop_pct": round(distance_to_stop, 5),
        "structure_break": structure_break, "entry_market_regime": result.get("entry_market_regime", "UNKNOWN"),
        "gross_roe_at_tier_pct": round(tier * max(1.0, _num(leverage, 20.0)), 3),
        "adx": round(adx, 3),
        "di_plus": round(plus, 3), "di_minus": round(minus, 3),
        "macd_histogram": hist_now, "tsi_spread": tsi_now, "rsi": round(rsi, 2),
        "volume_ratio": round(volume_ratio, 3), "atr": atr,
        "efficiency_ratio": round(efficiency_ratio, 4),
        "candle_overlap_ratio": round(candle_overlap_ratio, 4),
        "directional_persistence": round(directional_persistence, 4),
        "atr_expansion_ratio": round(atr_expansion_ratio, 4),
        "closed_structure_break": closed_structure_break,
        "reason": ",".join(reasons) if reasons else "no_confirmed_reversal",
        "leverage": max(1.0, _num(leverage, 20.0)),
    })
    return result
