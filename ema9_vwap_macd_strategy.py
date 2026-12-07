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


def _macd_entry_status(df: pd.DataFrame, side: str, atr: float) -> Dict[str, Any]:
    line, signal, hist = _macd(df)
    if len(df) < 35 or not all(np.isfinite(float(x)) for x in (line.iloc[-1], signal.iloc[-1], hist.iloc[-1])):
        return {"valid": False, "state": "NO_DATA", "reason": "insufficient_macd_data"}
    l, s, h = float(line.iloc[-1]), float(signal.iloc[-1]), float(hist.iloc[-1])
    pl, ps, ph = float(line.iloc[-2]), float(signal.iloc[-2]), float(hist.iloc[-2])
    bullish_cross = pl <= ps and l > s and h > 0
    bearish_cross = pl >= ps and l < s and h < 0
    scale = max(float(atr), 1e-12)
    extension = abs(l) / scale
    histogram_accelerating = (h > ph) if side == "BUY" else (h < ph)
    if side == "BUY":
        if bearish_cross:
            return {"valid": False, "state": "OPPOSING_CROSS", "reason": "fresh_bearish_macd_cross", "line": l, "signal": s, "hist": h}
        if l <= s or h <= 0:
            return {"valid": False, "state": "UNSUPPORTED", "reason": "macd_not_bullish_at_entry", "line": l, "signal": s, "hist": h}
        if not histogram_accelerating:
            return {"valid": False, "state": "WAITING_FOR_MOMENTUM", "reason": "bullish_macd_histogram_not_expanding", "line": l, "signal": s, "hist": h}
        if extension > 2.5 or (h < ph and abs(h) / scale > 0.75):
            return {"valid": False, "state": "EXTENDED", "reason": "macd_bullish_move_excessively_extended", "line": l, "signal": s, "hist": h}
        if l < -0.75 * scale and not (h > ph and l > pl):
            return {"valid": False, "state": "RECOVERY_REQUIRED", "reason": "deep_negative_macd_without_confirmed_recovery", "line": l, "signal": s, "hist": h}
        state = "SUPPORTING_BULLISH_ACCELERATING" if histogram_accelerating else "SUPPORTING_BULLISH_WEAKENING"
        return {"valid": True, "state": state, "reason": "macd_bullish_dominance_confirmed", "line": l, "signal": s, "hist": h}
    if bullish_cross:
        return {"valid": False, "state": "OPPOSING_CROSS", "reason": "fresh_bullish_macd_cross", "line": l, "signal": s, "hist": h}
    if l >= s or h >= 0:
        return {"valid": False, "state": "UNSUPPORTED", "reason": "macd_not_bearish_at_entry", "line": l, "signal": s, "hist": h}
    if not histogram_accelerating:
        return {"valid": False, "state": "WAITING_FOR_MOMENTUM", "reason": "bearish_macd_histogram_not_expanding", "line": l, "signal": s, "hist": h}
    if extension > 2.5 or (h > ph and abs(h) / scale > 0.75):
        return {"valid": False, "state": "EXTENDED", "reason": "macd_bearish_move_excessively_extended", "line": l, "signal": s, "hist": h}
    if l > 0.75 * scale and not (h < ph and l < pl):
        return {"valid": False, "state": "RECOVERY_REQUIRED", "reason": "deep_positive_macd_without_confirmed_bearish_recovery", "line": l, "signal": s, "hist": h}
    state = "SUPPORTING_BEARISH_ACCELERATING" if histogram_accelerating else "SUPPORTING_BEARISH_WEAKENING"
    return {"valid": True, "state": state, "reason": "macd_bearish_dominance_confirmed", "line": l, "signal": s, "hist": h}


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder RSI; input must contain closed-candle closes only."""
    delta = pd.to_numeric(close, errors="coerce").diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    out = out.mask((avg_loss == 0.0) & (avg_gain > 0.0), 100.0)
    out = out.mask((avg_gain == 0.0) & (avg_loss > 0.0), 0.0)
    out = out.mask((avg_gain == 0.0) & (avg_loss == 0.0), 50.0)
    return out


def _overbought_oversold_block(rsi_value: float, side: str,
                                overbought: float, oversold: float) -> Optional[Dict[str, Any]]:
    """Reject chasing BUYs into overbought and SELLs into oversold conditions."""
    if not math.isfinite(float(rsi_value)):
        return {"state": "NO_DATA", "reason": "rsi_unavailable"}
    if side == "BUY" and rsi_value >= overbought:
        return {"state": "OVERBOUGHT_BLOCK", "reason": "buy_blocked_in_overbought_zone"}
    if side == "SELL" and rsi_value <= oversold:
        return {"state": "OVERSOLD_BLOCK", "reason": "sell_blocked_in_oversold_zone"}
    return None


def evaluate_entry(df: pd.DataFrame, side: str, *, timeframe_seconds: int = 900,
                   now_ms: Optional[int] = None, max_cross_age: int = 12,
                   max_retest_atr: float = 0.75, max_retest_age: int = 3,
                   min_rejection_wick_ratio: float = 0.45,
                   min_rejection_body_atr: float = 0.08,
                   rsi_period: int = 14, rsi_overbought: float = 70.0,
                   rsi_oversold: float = 30.0) -> Dict[str, Any]:
    """Closed-candle cross -> retest/rejection -> RSI exhaustion guard -> MACD."""
    if not (0.0 < float(rsi_oversold) < float(rsi_overbought) < 100.0):
        return _bad(side, "CONFIG_INVALID", "invalid_rsi_exhaustion_thresholds")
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
    # Exhaustion is a hard entry veto, not an alternative signal. Check both
    # the cross candle and the latest closed confirmation candle to prevent
    # late entries after an exhausted move.
    rsi = _rsi(closed["close"], period=max(2, int(rsi_period)))
    cross_rsi = float(rsi.iloc[cross]) if pd.notna(rsi.iloc[cross]) else float("nan")
    latest_rsi = float(rsi.iloc[-1]) if pd.notna(rsi.iloc[-1]) else float("nan")
    for rsi_value, label in ((cross_rsi, "cross"), (latest_rsi, "confirmation")):
        exhaustion = _overbought_oversold_block(
            rsi_value, side, float(rsi_overbought), float(rsi_oversold)
        )
        if exhaustion:
            return _bad(
                side, exhaustion["state"], f"{exhaustion['reason']}:{label}_candle",
                cross_timestamp=int(closed.timestamp.iloc[cross]),
                ema9=float(ema9.iloc[-1]), vwap=float(vw.iloc[-1]), atr=atr,
                candle_timestamp=int(closed.timestamp.iloc[-1]),
            )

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
    macd = _macd_entry_status(closed, side, atr)
    common = dict(cross_timestamp=int(closed.timestamp.iloc[cross]), retest_timestamp=int(closed.timestamp.iloc[retest]),
                  candle_timestamp=int(closed.timestamp.iloc[-1]), ema9=float(ema9.iloc[-1]), vwap=level,
                  atr=atr, macd_line=macd.get("line"), macd_signal=macd.get("signal"),
                  macd_histogram=macd.get("hist"), macd_state=macd.get("state"))
    if not macd.get("valid"):
        return _bad(side, "WAITING_FOR_MACD", str(macd.get("reason")), **common)
    cross_ts = int(closed.timestamp.iloc[cross])
    retest_ts = int(closed.timestamp.iloc[retest])
    event_id = f"EMA9VWAPMACD:{side}:{cross_ts}:{retest_ts}"
    return StrategyDecision(True, side, "ENTRY_READY", "ema9_vwap_retest_and_macd_confirmed",
                            cross_timestamp=cross_ts, retest_timestamp=retest_ts,
                            candle_timestamp=int(closed.timestamp.iloc[-1]), ema9=float(ema9.iloc[-1]),
                            vwap=level, atr=atr, macd_line=macd.get("line"),
                            macd_signal=macd.get("signal"), macd_histogram=macd.get("hist"),
                            macd_state=macd.get("state"), event_id=event_id).to_dict()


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
    if not all(math.isfinite(x) for x in (l, s, h, pl, ps, ph)):
        return no
    atr_s = _atr(closed)
    atr = float(atr_s.iloc[-1]) if pd.notna(atr_s.iloc[-1]) else 0.0
    diff = abs(l - s)
    touch = atr > 0 and diff / atr <= max(0.0, float(touch_atr_tolerance))
    bullish = l > s and h > 0
    bearish = l < s and h < 0
    bullish_cross = pl <= ps and l > s and h > 0
    bearish_cross = pl >= ps and l < s and h < 0
    histogram_delta = h - ph
    line_delta = l - pl
    signal_delta = s - ps
    line_direction = "RISING" if line_delta > 0 else "FALLING" if line_delta < 0 else "FLAT"
    signal_direction = "RISING" if signal_delta > 0 else "FALLING" if signal_delta < 0 else "FLAT"
    if h > 0:
        histogram_direction = "EXPANDING_BULLISH" if histogram_delta > 0 else "CONTRACTING_BULLISH" if histogram_delta < 0 else "FLAT_BULLISH"
    elif h < 0:
        histogram_direction = "EXPANDING_BEARISH" if histogram_delta < 0 else "CONTRACTING_BEARISH" if histogram_delta > 0 else "FLAT_BEARISH"
    else:
        histogram_direction = "ZERO"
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
    if opposing_confirmed and profitable:
        state, reason = "PROFIT_PROTECTION", "confirmed_opposing_macd_cross_with_positive_exchange_unrealized_pnl"
    elif touch:
        state, reason = "MACD_TOUCH", "macd_lines_touch_or_nearly_touch_wait_for_closed_confirmation"
    elif opposite or opposing_confirmed:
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
        "line": l, "signal": s, "hist": h, "histogram_delta": histogram_delta,
        "converging": converging, "touch": touch, "supports": aligned,
        "close_requested": False, "candle_timestamp": int(closed.timestamp.iloc[-1]),
    }
