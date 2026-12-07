"""EMA9 + Session VWAP retest strategy with MACD confirmation.

Pure decision helpers. No order placement or direct trade-state mutation lives
here; callers must use the existing GGP entry/management and verified execution
paths. All signal calculations use completed candles only.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Dict, Optional
import math
import time

import numpy as np
import pandas as pd

from roro_confluence import compute_session_vwap, closed_candles, validate_ohlcv


@dataclass(frozen=True)
class StrategyDecision:
    valid: bool
    side: str
    state: str
    reason: str
    cross_timestamp: Optional[int] = None
    retest_timestamp: Optional[int] = None
    candle_timestamp: Optional[int] = None
    ema9: Optional[float] = None
    vwap: Optional[float] = None
    atr: Optional[float] = None
    macd_line: Optional[float] = None
    macd_signal: Optional[float] = None
    macd_histogram: Optional[float] = None
    macd_state: str = "UNKNOWN"
    volume_ratio: Optional[float] = None
    minimum_volume_ratio: Optional[float] = None
    event_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _bad(side: str, state: str, reason: str, **kwargs: Any) -> Dict[str, Any]:
    return StrategyDecision(False, str(side).upper(), state, reason, **kwargs).to_dict()


def _macd(df: pd.DataFrame):
    close = pd.to_numeric(df["close"], errors="coerce")
    line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    signal = line.ewm(span=9, adjust=False).mean()
    return line, signal, line - signal


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev = df["close"].shift(1)
    tr = pd.concat([(df["high"] - df["low"]),
                    (df["high"] - prev).abs(),
                    (df["low"] - prev).abs()], axis=1).max(axis=1)
    return tr.rolling(period, min_periods=period).mean()


def _macd_entry_status(df: pd.DataFrame, side: str, atr: float,
                        max_cross_age: int = 12) -> Dict[str, Any]:
    """Require the latest MACD crossover to occur on the correct side of zero.

    BUY requires a bullish MACD line/signal crossover with BOTH values below
    zero. SELL requires a bearish crossover with BOTH values above zero.
    The latest crossover must be recent and must match the requested direction.
    """
    line, signal, hist = _macd(df)
    if len(df) < 35 or not all(np.isfinite(float(x)) for x in
                               (line.iloc[-1], signal.iloc[-1], hist.iloc[-1])):
        return {"valid": False, "state": "NO_DATA", "reason": "insufficient_macd_data"}
    side = str(side).upper()
    if side not in {"BUY", "SELL"}:
        return {"valid": False, "state": "INVALID_SIDE", "reason": "invalid_macd_side"}

    l, sig, h = float(line.iloc[-1]), float(signal.iloc[-1]), float(hist.iloc[-1])
    pl, ps, ph = float(line.iloc[-2]), float(signal.iloc[-2]), float(hist.iloc[-2])
    bullish_cross = pl <= ps and l > sig
    bearish_cross = pl >= ps and l < sig

    # Find the newest crossover of either direction. A stale favourable cross
    # must not override a newer crossover in the wrong direction or zone.
    first = max(1, len(df) - max(1, int(max_cross_age)))
    latest_cross = None
    latest_cross_side = None
    for i in range(len(df) - 1, first - 1, -1):
        prev_line, prev_signal = float(line.iloc[i - 1]), float(signal.iloc[i - 1])
        curr_line, curr_signal = float(line.iloc[i]), float(signal.iloc[i])
        if prev_line <= prev_signal and curr_line > curr_signal:
            latest_cross, latest_cross_side = i, "BUY"
            break
        if prev_line >= prev_signal and curr_line < curr_signal:
            latest_cross, latest_cross_side = i, "SELL"
            break

    if latest_cross is None:
        return {"valid": False, "state": "WAITING_FOR_MACD_CROSS",
                "reason": "no_recent_closed_macd_crossover",
                "line": l, "signal": sig, "hist": h}
    if latest_cross_side != side:
        return {"valid": False, "state": "OPPOSING_CROSS",
                "reason": "latest_macd_crossover_opposes_entry_side",
                "line": l, "signal": sig, "hist": h,
                "macd_cross_timestamp": int(df.timestamp.iloc[latest_cross])}

    cross_line = float(line.iloc[latest_cross])
    cross_signal = float(signal.iloc[latest_cross])
    if side == "BUY" and not (cross_line < 0.0 and cross_signal < 0.0):
        return {"valid": False, "state": "MACD_ZERO_ZONE_REJECTED",
                "reason": "bullish_macd_cross_must_occur_below_zero",
                "line": l, "signal": sig, "hist": h,
                "macd_cross_timestamp": int(df.timestamp.iloc[latest_cross]),
                "macd_cross_line": cross_line, "macd_cross_signal": cross_signal}
    if side == "SELL" and not (cross_line > 0.0 and cross_signal > 0.0):
        return {"valid": False, "state": "MACD_ZERO_ZONE_REJECTED",
                "reason": "bearish_macd_cross_must_occur_above_zero",
                "line": l, "signal": sig, "hist": h,
                "macd_cross_timestamp": int(df.timestamp.iloc[latest_cross]),
                "macd_cross_line": cross_line, "macd_cross_signal": cross_signal}

    scale = max(float(atr), 1e-12)
    extension = abs(l) / scale
    histogram_accelerating = (h > ph) if side == "BUY" else (h < ph)
    if side == "BUY":
        if l <= sig or h <= 0:
            return {"valid": False, "state": "UNSUPPORTED", "reason": "macd_not_bullish_at_entry", "line": l, "signal": sig, "hist": h}
        if not histogram_accelerating:
            return {"valid": False, "state": "WAITING_FOR_MOMENTUM", "reason": "bullish_macd_histogram_not_expanding", "line": l, "signal": sig, "hist": h}
        if extension > 2.5 or (h < ph and abs(h) / scale > 0.75):
            return {"valid": False, "state": "EXTENDED", "reason": "macd_bullish_move_excessively_extended", "line": l, "signal": sig, "hist": h}
        if l < -0.75 * scale and not (h > ph and l > pl):
            return {"valid": False, "state": "RECOVERY_REQUIRED", "reason": "deep_negative_macd_without_confirmed_recovery", "line": l, "signal": sig, "hist": h}
        return {"valid": True, "state": "SUPPORTING_BULLISH_ACCELERATING",
                "reason": "bullish_macd_cross_below_zero_and_momentum_confirmed",
                "line": l, "signal": sig, "hist": h,
                "macd_cross_timestamp": int(df.timestamp.iloc[latest_cross]),
                "macd_cross_line": cross_line, "macd_cross_signal": cross_signal}

    if l >= sig or h >= 0:
        return {"valid": False, "state": "UNSUPPORTED", "reason": "macd_not_bearish_at_entry", "line": l, "signal": sig, "hist": h}
    if not histogram_accelerating:
        return {"valid": False, "state": "WAITING_FOR_MOMENTUM", "reason": "bearish_macd_histogram_not_expanding", "line": l, "signal": sig, "hist": h}
    if extension > 2.5 or (h > ph and abs(h) / scale > 0.75):
        return {"valid": False, "state": "EXTENDED", "reason": "macd_bearish_move_excessively_extended", "line": l, "signal": sig, "hist": h}
    if l > 0.75 * scale and not (h < ph and l < pl):
        return {"valid": False, "state": "RECOVERY_REQUIRED", "reason": "deep_positive_macd_without_confirmed_bearish_recovery", "line": l, "signal": sig, "hist": h}
    return {"valid": True, "state": "SUPPORTING_BEARISH_ACCELERATING",
            "reason": "bearish_macd_cross_above_zero_and_momentum_confirmed",
            "line": l, "signal": sig, "hist": h,
            "macd_cross_timestamp": int(df.timestamp.iloc[latest_cross]),
            "macd_cross_line": cross_line, "macd_cross_signal": cross_signal}


def evaluate_entry(df: pd.DataFrame, side: str, *, timeframe_seconds: int = 900,
                   now_ms: Optional[int] = None, max_cross_age: int = 12,
                   max_retest_atr: float = 0.75, max_retest_age: int = 3,
                   min_rejection_wick_ratio: float = 0.45,
                   min_rejection_body_atr: float = 0.08,
                   min_volume_ratio: float = 0.80,
                   max_macd_cross_age: int = 12) -> Dict[str, Any]:
    """Closed-candle EMA9/Session-VWAP cross -> retest/rejection + volume validation.

    ADX >= 18 is enforced by the shared execution entry gate in ggpbot.py.
    LIVE liquidity/spread/depth is validated against the fresh order book there.
    This pure strategy gate validates relative volume using closed candles only.
    """
    side = str(side or "").upper()
    if side not in {"BUY", "SELL"} or not validate_ohlcv(df):
        return _bad(side, "DATA_UNAVAILABLE", "invalid_side_or_ohlcv")
    closed = closed_candles(df, timeframe_seconds, now_ms=now_ms)
    if len(closed) < 40:
        return _bad(side, "DATA_UNAVAILABLE", "insufficient_closed_candles")
    vw = compute_session_vwap(closed, timeframe_seconds, now_ms=now_ms)
    if vw is None or vw.isna().all():
        return _bad(side, "DATA_UNAVAILABLE", "session_vwap_unavailable")
    ema9 = closed["close"].ewm(span=9, adjust=False).mean()
    atr_s = _atr(closed)
    atr = float(atr_s.iloc[-1]) if pd.notna(atr_s.iloc[-1]) else 0.0
    if not math.isfinite(atr) or atr <= 0:
        return _bad(side, "DATA_UNAVAILABLE", "atr_unavailable")
    bullish = side == "BUY"
    cross = None
    first = max(1, len(closed) - max(2, int(max_cross_age)))
    for i in range(len(closed) - 2, first - 1, -1):
        before = float(ema9.iloc[i - 1] - vw.iloc[i - 1])
        after = float(ema9.iloc[i] - vw.iloc[i])
        if (bullish and before <= 0 < after) or ((not bullish) and before >= 0 > after):
            cross = i
            break
    if cross is None:
        return _bad(side, "WAITING_FOR_CROSS", "no_fresh_confirmed_ema9_vwap_cross",
                    ema9=float(ema9.iloc[-1]), vwap=float(vw.iloc[-1]), atr=atr,
                    candle_timestamp=int(closed.timestamp.iloc[-1]))
    latest_idx = len(closed) - 1
    retest = None
    for j in range(cross + 1, latest_idx + 1):
        c, level = closed.iloc[j], float(vw.iloc[j])
        candle_range = max(float(c.high) - float(c.low), 1e-12)
        body = abs(float(c.close) - float(c.open))
        wick = ((min(float(c.open), float(c.close)) - float(c.low)) if bullish
                else (float(c.high) - max(float(c.open), float(c.close))))
        near = (float(c.low) <= level + max_retest_atr * atr if bullish
                else float(c.high) >= level - max_retest_atr * atr)
        close_back = float(c.close) > level if bullish else float(c.close) < level
        strong_wick = wick / candle_range >= min_rejection_wick_ratio and body / atr >= min_rejection_body_atr
        directional_close = (float(c.close) > float(c.open) if bullish else float(c.close) < float(c.open))
        if near and close_back and strong_wick and directional_close:
            retest = j
    if retest is None:
        return _bad(side, "WAITING_FOR_RETEST", "cross_without_strong_closed_vwap_rejection",
                    cross_timestamp=int(closed.timestamp.iloc[cross]), ema9=float(ema9.iloc[-1]),
                    vwap=float(vw.iloc[-1]), atr=atr, candle_timestamp=int(closed.timestamp.iloc[-1]))
    if latest_idx - retest > max(0, int(max_retest_age)):
        return _bad(side, "EXPIRED_RETEST", "retest_confirmation_too_old",
                    cross_timestamp=int(closed.timestamp.iloc[cross]), retest_timestamp=int(closed.timestamp.iloc[retest]),
                    ema9=float(ema9.iloc[-1]), vwap=float(vw.iloc[retest]), atr=atr,
                    candle_timestamp=int(closed.timestamp.iloc[-1]))
    level = float(vw.iloc[retest])
    distance = abs(float(closed.close.iloc[-1]) - level) / atr
    if distance > max_retest_atr:
        return _bad(side, "NO_CHASE", "retest_too_far_from_session_vwap",
                    cross_timestamp=int(closed.timestamp.iloc[cross]), retest_timestamp=int(closed.timestamp.iloc[retest]),
                    ema9=float(ema9.iloc[-1]), vwap=level, atr=atr, candle_timestamp=int(closed.timestamp.iloc[-1]))
    # Reject thin-volume confirmation. Compare the latest CLOSED candle with
    # the preceding 20 CLOSED candles; never use the in-progress candle.
    volume_values = pd.to_numeric(closed["volume"], errors="coerce")
    volume_baseline = float(volume_values.iloc[-21:-1].mean()) if len(volume_values) >= 21 else 0.0
    current_volume = float(volume_values.iloc[-1])
    volume_ratio = current_volume / volume_baseline if volume_baseline > 0 else float("nan")
    if not math.isfinite(volume_ratio) or volume_ratio < max(0.0, float(min_volume_ratio)):
        return _bad(side, "LOW_VOLUME", "closed_retest_volume_below_minimum",
                    cross_timestamp=int(closed.timestamp.iloc[cross]), retest_timestamp=int(closed.timestamp.iloc[retest]),
                    ema9=float(ema9.iloc[-1]), vwap=level, atr=atr,
                    candle_timestamp=int(closed.timestamp.iloc[-1]),
                    volume_ratio=volume_ratio if math.isfinite(volume_ratio) else None,
                    minimum_volume_ratio=float(min_volume_ratio))
    # MACD is advisory at entry. The entry thesis is the closed-candle EMA9/
    # Session-VWAP cross followed by a fresh VWAP retest and rejection; requiring
    # a second MACD crossover here delays valid setups and duplicates entry gates.
    line, signal, hist = _macd(closed)
    macd_line = float(line.iloc[-1]) if len(line) and pd.notna(line.iloc[-1]) else None
    macd_signal = float(signal.iloc[-1]) if len(signal) and pd.notna(signal.iloc[-1]) else None
    macd_hist = float(hist.iloc[-1]) if len(hist) and pd.notna(hist.iloc[-1]) else None
    if macd_line is None or macd_signal is None or macd_hist is None:
        macd_state = "UNKNOWN_ADVISORY"
    elif side == "BUY":
        macd_state = "SUPPORTING" if macd_line > macd_signal and macd_hist > 0 else "OPPOSING_OR_WEAK"
    else:
        macd_state = "SUPPORTING" if macd_line < macd_signal and macd_hist < 0 else "OPPOSING_OR_WEAK"
    cross_ts = int(closed.timestamp.iloc[cross])
    retest_ts = int(closed.timestamp.iloc[retest])
    event_id = f"EMA9VWAPRETEST:{side}:{cross_ts}:{retest_ts}"
    return StrategyDecision(True, side, "ENTRY_READY", "ema9_vwap_closed_cross_retest_rejection_confirmed",
                            cross_timestamp=cross_ts, retest_timestamp=retest_ts,
                            candle_timestamp=int(closed.timestamp.iloc[-1]), ema9=float(ema9.iloc[-1]),
                            vwap=level, atr=atr, macd_line=macd_line,
                            macd_signal=macd_signal, macd_histogram=macd_hist,
                            macd_state=macd_state, event_id=event_id,
                            volume_ratio=volume_ratio,
                            minimum_volume_ratio=float(min_volume_ratio)).to_dict()



def evaluate_management(df: pd.DataFrame, side: str, entry_price: float, current_price: float,
                        *, position_pnl_usdt: Optional[float] = None,
                        timeframe_seconds: int = 900,
                        now_ms: Optional[int] = None,
                        touch_atr_tolerance: float = 0.02) -> Dict[str, Any]:
    """Classify MACD dominance for the open position using closed candles only.

    position_pnl_usdt is the exchange-reported unrealized PnL, not a claim that
    fees/funding have been fully netted. Profit protection is only eligible when
    that reported PnL is explicitly positive.
    """
    side = str(side or "").upper()
    no = {"state": "NO_DATA", "reason": "insufficient_closed_macd_data",
          "profitable": False, "close_requested": False, "dominance": "UNKNOWN",
          "momentum": "UNKNOWN", "position_alignment": "UNKNOWN",
          "line_direction": "UNKNOWN", "signal_direction": "UNKNOWN",
          "histogram_direction": "UNKNOWN"}
    if side not in {"BUY", "SELL"} or not validate_ohlcv(df):
        return no
    closed = closed_candles(df, timeframe_seconds, now_ms=now_ms)
    if len(closed) < 35:
        return no
    line, signal, hist = _macd(closed)
    l, s, h = map(float, (line.iloc[-1], signal.iloc[-1], hist.iloc[-1]))
    pl, ps, ph = map(float, (line.iloc[-2], signal.iloc[-2], hist.iloc[-2]))
    if not all(math.isfinite(x) for x in (l, s, h, pl, ps, ph)) or len(closed) < 3:
        return no
    ppl, pps, pph = map(float, (line.iloc[-3], signal.iloc[-3], hist.iloc[-3]))
    if not all(math.isfinite(x) for x in (ppl, pps, pph)):
        return no
    line_delta = l - pl
    signal_delta = s - ps
    histogram_delta = h - ph
    line_direction = "RISING" if line_delta > 0 else "FALLING" if line_delta < 0 else "FLAT"
    signal_direction = "RISING" if signal_delta > 0 else "FALLING" if signal_delta < 0 else "FLAT"
    if h > 0:
        histogram_direction = "EXPANDING_BULLISH" if histogram_delta > 0 else "CONTRACTING_BULLISH" if histogram_delta < 0 else "FLAT_BULLISH"
    elif h < 0:
        histogram_direction = "EXPANDING_BEARISH" if histogram_delta < 0 else "CONTRACTING_BEARISH" if histogram_delta > 0 else "FLAT_BEARISH"
    else:
        histogram_direction = "ZERO"

    # Derive directional state and crossover from the latest two CLOSED candles.
    # A directional MACD state requires both line/signal ordering and histogram
    # sign; a line touch is observational only and never an exit by itself.
    bullish = bool(l > s and h > 0.0)
    bearish = bool(l < s and h < 0.0)
    bullish_cross = bool(pl <= ps and l > s)
    bearish_cross = bool(pl >= ps and l < s)

    atr_series = _atr(closed)
    management_atr = float(atr_series.iloc[-1]) if len(atr_series) and pd.notna(atr_series.iloc[-1]) else 0.0
    touch_threshold = max(abs(management_atr) * max(0.0, float(touch_atr_tolerance)), 1e-12)
    touch = bool(abs(l - s) <= touch_threshold)

    if bullish:
        dominance = "BULLISH"
        momentum = "ACCELERATING" if histogram_delta > 0 else "WEAKENING"
    elif bearish:
        dominance = "BEARISH"
        momentum = "ACCELERATING" if histogram_delta < 0 else "WEAKENING"
    else:
        dominance = "NEUTRAL"
        momentum = "MIXED"
    position_direction = "BULLISH" if side == "BUY" else "BEARISH"
    opposing_direction = "BEARISH" if side == "BUY" else "BULLISH"
    aligned = dominance == position_direction
    opposite = dominance == opposing_direction
    net_known = position_pnl_usdt is not None
    try:
        pnl = float(position_pnl_usdt) if net_known else float("nan")
        pnl_valid = net_known and math.isfinite(pnl)
    except (TypeError, ValueError):
        pnl, pnl_valid = float("nan"), False
    profitable = bool(pnl_valid and pnl > 0.0)
    opposing_cross = bearish_cross if side == "BUY" else bullish_cross
    # A cross is considered confirmed only on a completed candle and only when
    # histogram sign and line/signal relationship agree in the new direction.
    opposing_confirmed = bool(opposing_cross and opposite)
    converging = abs(h) < abs(ph) and ((side == "BUY" and h > 0) or (side == "SELL" and h < 0))
    # Pre-cross profit protection requires two-step contraction in line gap and
    # histogram magnitude, adverse MACD slope, two adverse closed closes, and
    # positive exchange-reported PnL. Convergence alone never exits.
    gap_now, gap_prev, gap_prev2 = abs(l - s), abs(pl - ps), abs(ppl - pps)
    gap_contracting = gap_now < gap_prev < gap_prev2
    hist_contracting = abs(h) < abs(ph) < abs(pph)
    line_turning_against = (line_delta < 0) if side == "BUY" else (line_delta > 0)
    closes = pd.to_numeric(closed["close"], errors="coerce")
    price_weakness = ((float(closes.iloc[-1]) < float(closes.iloc[-2]) < float(closes.iloc[-3]))
                      if side == "BUY" else
                      (float(closes.iloc[-1]) > float(closes.iloc[-2]) > float(closes.iloc[-3])))
    still_aligned = aligned and ((h > 0) if side == "BUY" else (h < 0))
    macd_extension_atr = abs(l) / max(abs(management_atr), 1e-12)
    # A late-entry warning requires stretched MACD relative to its own recent
    # range, plus confirmed contraction, adverse MACD slope and adverse closes.
    # It is guidance only; it cannot force a losing close.
    recent_macd_range = max((float(line.iloc[-10:].abs().max()) if len(line) >= 10 else abs(l)),
                            (float(signal.iloc[-10:].abs().max()) if len(signal) >= 10 else abs(s)),
                            1e-12)
    macd_stretch_ratio = abs(l) / recent_macd_range
    late_entry_risk = bool(
        still_aligned and not opposing_confirmed and macd_stretch_ratio >= 0.65
        and gap_contracting and hist_contracting and line_turning_against and price_weakness
    )
    early_profit_protection = bool(
        profitable and still_aligned and not opposing_confirmed
        and gap_contracting and hist_contracting and line_turning_against and price_weakness
    )
    if opposing_confirmed:
        if profitable:
            state, reason = "PROFIT_PROTECTION", "confirmed_opposing_macd_cross_with_positive_exchange_unrealized_pnl"
        else:
            state, reason = "RISK_EXIT", "confirmed_opposing_macd_cross_requires_risk_exit"
    elif early_profit_protection:
        state, reason = "EARLY_PROFIT_PROTECTION", "pre_cross_macd_dominance_shift_with_two_bar_price_weakness_and_positive_pnl"
    elif late_entry_risk:
        state, reason = "LATE_ENTRY_WARNING", "extended_macd_with_confirmed_momentum_fade_and_two_bar_price_weakness"
    elif touch:
        state, reason = "MACD_TOUCH", "macd_lines_touch_or_nearly_touch_wait_for_closed_confirmation"
    elif opposite:
        state, reason = "OPPOSING_PRESSURE", "macd_dominance_opposes_open_position"
    elif converging or (aligned and momentum == "WEAKENING"):
        state, reason = "CAUTION", "macd_momentum_weakening_without_confirmed_opposite_cross"
    elif aligned and momentum == "ACCELERATING":
        state, reason = "SUPPORTING_STRONG", "macd_dominance_and_histogram_support_open_position"
    elif aligned:
        state, reason = "SUPPORTING", "macd_dominance_supports_open_position"
    else:
        state, reason = "NEUTRAL", "macd_has_no_clear_directional_dominance"
    return {
        "state": state, "reason": reason, "profitable": profitable,
        "position_pnl_known": bool(pnl_valid),
        "position_pnl_usdt": pnl if pnl_valid else None,
        "dominance": dominance, "momentum": momentum,
        "line_direction": line_direction, "signal_direction": signal_direction,
        "histogram_direction": histogram_direction,
        "position_alignment": "ALIGNED" if aligned else "OPPOSING" if opposite else "NEUTRAL",
        "bullish_cross": bool(bullish_cross), "bearish_cross": bool(bearish_cross),
        "opposing_confirmed": opposing_confirmed,
        "early_profit_protection": early_profit_protection,
        "exit_signal_timestamp": int(closed.timestamp.iloc[-1]) if (opposing_confirmed or early_profit_protection) else None,
        "crossover_timestamp": int(closed.timestamp.iloc[-1]) if opposing_confirmed else None,
        "crossover_direction": ("BEARISH" if side == "BUY" else "BULLISH") if opposing_confirmed else None,
        "line": l, "signal": s, "hist": h, "histogram_delta": histogram_delta,
        "converging": converging, "touch": touch, "supports": aligned,
        "macd_extension_atr": macd_extension_atr,
        "macd_stretch_ratio": macd_stretch_ratio,
        "late_entry_risk": late_entry_risk,
        "trade_guidance": (
            "REVERSAL_CONFIRMED" if opposing_confirmed else
            "PROTECT_PROFIT_LATE_ENTRY" if early_profit_protection and late_entry_risk else
            "PROTECT_PROFIT_TREND_WEAKENING" if early_profit_protection else
            "LATE_ENTRY_WARNING" if late_entry_risk else
            "TREND" if aligned and momentum == "ACCELERATING" else
            "TREND_WEAKENING" if aligned and momentum == "WEAKENING" else
            "SCALP" if not aligned or dominance == "NEUTRAL" else "SCALP"
        ),
        "close_requested": bool(opposing_confirmed or early_profit_protection), "candle_timestamp": int(closed.timestamp.iloc[-1]),
    }
