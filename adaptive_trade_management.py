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



def _structure_zone_context(frame: pd.DataFrame, side: str, price: float, atr: float) -> Dict[str, Any]:
    """Build confirmed swing structure and clustered support/resistance context."""
    out = {"support":0.0,"resistance":0.0,"support_strength":0,"resistance_strength":0,
           "nearest_opposing_zone":0.0,"opposing_zone_distance_atr":999.0,
           "opposing_zone_near":False,"opposing_zone_strength":0,"structure_state":"UNKNOWN",
           "breakout_state":"NONE","breakout_level":0.0,"breakout_retest":False,"zone_rejection":False}
    if not isinstance(frame,pd.DataFrame) or len(frame)<15 or atr<=0 or price<=0: return out
    hist=frame.iloc[:-1].tail(100)
    highs=pd.to_numeric(hist["high"],errors="coerce").to_numpy(dtype=float)
    lows=pd.to_numeric(hist["low"],errors="coerce").to_numpy(dtype=float)
    piv_hi=[]; piv_lo=[]
    for i in range(2,len(hist)-2):
        hw,lw=highs[i-2:i+3],lows[i-2:i+3]
        if not all(math.isfinite(x) for x in (*hw,*lw)): continue
        if highs[i]>=max(hw) and (highs[i]>max(hw[:2]) or highs[i]>max(hw[3:])): piv_hi.append((i,float(highs[i])))
        if lows[i]<=min(lw) and (lows[i]<min(lw[:2]) or lows[i]<min(lw[3:])): piv_lo.append((i,float(lows[i])))
    tolerance=max(atr*0.30,price*0.0005)
    def cluster(levels,above):
        candidates=[v for _,v in levels if (v>price if above else v<price)]
        if not candidates:return 0.0,0
        groups=[]
        for value in candidates:
            group=next((g for g in groups if abs(value-sum(g)/len(g))<=tolerance),None)
            if group is None:groups.append([value])
            else:group.append(value)
        groups.sort(key=lambda g:(abs(sum(g)/len(g)-price),-len(g)))
        g=groups[0];return sum(g)/len(g),len(g)
    resistance,rs=cluster(piv_hi,True);support,ss=cluster(piv_lo,False)
    out.update({"support":support,"resistance":resistance,"support_strength":ss,"resistance_strength":rs})
    if len(piv_hi)>=2 and len(piv_lo)>=2:
        hh=piv_hi[-1][1]>piv_hi[-2][1];hl=piv_lo[-1][1]>piv_lo[-2][1]
        lh=piv_hi[-1][1]<piv_hi[-2][1];ll=piv_lo[-1][1]<piv_lo[-2][1]
        out["structure_state"]="HH_HL" if hh and hl else "LH_LL" if lh and ll else "EXPANDING" if hh and ll else "MIXED"
    opposing=resistance if side=="BUY" else support; strength=rs if side=="BUY" else ss
    if opposing>0:
        d=abs(opposing-price)/atr
        out.update({"nearest_opposing_zone":opposing,"opposing_zone_distance_atr":round(d,4),
                    "opposing_zone_near":d<=0.45,"opposing_zone_strength":strength})
    last,prev=frame.iloc[-1],frame.iloc[-2]
    o,h,lo,cl=(_num(last[k]) for k in ("open","high","low","close"))
    pclose=_num(prev["close"]);body=abs(cl-o);rng=max(h-lo,1e-12);body_ratio=body/rng
    avgvol=_num(frame["volume"].tail(21).iloc[:-1].mean())
    volratio=_num(last["volume"])/avgvol if avgvol>0 else 0.0
    rh=max((v for _,v in piv_hi),default=0.0);rl=min((v for _,v in piv_lo),default=0.0)
    if rh>0 and h>rh+0.10*atr and cl<=rh: out.update({"breakout_state":"FALSE_BREAKOUT_UP","breakout_level":rh})
    elif rl>0 and lo<rl-0.10*atr and cl>=rl: out.update({"breakout_state":"FALSE_BREAKOUT_DOWN","breakout_level":rl})
    elif rh>0 and cl>rh+0.15*atr and pclose<=rh and body_ratio>=0.55 and volratio>=1.10: out.update({"breakout_state":"REAL_BREAKOUT_UP_PENDING_RETEST","breakout_level":rh})
    elif rl>0 and cl<rl-0.15*atr and pclose>=rl and body_ratio>=0.55 and volratio>=1.10: out.update({"breakout_state":"REAL_BREAKOUT_DOWN_PENDING_RETEST","breakout_level":rl})
    elif rh>0 and pclose>rh and lo<=rh+0.20*atr and cl>rh: out.update({"breakout_state":"BREAKOUT_UP_RETEST_HELD","breakout_level":rh,"breakout_retest":True})
    elif rl>0 and pclose<rl and h>=rl-0.20*atr and cl<rl: out.update({"breakout_state":"BREAKOUT_DOWN_RETEST_HELD","breakout_level":rl,"breakout_retest":True})
    out["zone_rejection"]=bool(out["opposing_zone_near"] and ((side=="BUY" and cl<o and h-cl>=max(body*1.1,atr*0.10)) or (side=="SELL" and cl>o and cl-lo>=max(body*1.1,atr*0.10))))
    return out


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
        "late_entry": False, "reversal_score": 0.0, "reversal_confirmed": False,
        "reversal_type": "NONE", "favorable_excursion_pct": 0.0,
        "current_favorable_pct": 0.0, "pullback_pct": 0.0,
        "retracement_confirmed": False, "liquidity_sweep": False,
        "rejection_confirmed": False, "capture_tier_pct": 0.0,
        "stop_distance_pct": 0.0, "stop_risk_warning": False,
        "distance_to_stop_pct": 0.0, "structure_break": False,
        "entry_market_regime": "UNKNOWN", "gross_roe_at_tier_pct": 0.0,
        "adx": 0.0, "di_plus": 0.0, "di_minus": 0.0,
        "macd_histogram": 0.0, "tsi_spread": 0.0, "rsi": 50.0,
        "volume_ratio": 0.0, "atr": 0.0, "support": 0.0, "resistance": 0.0,
        "support_strength": 0, "resistance_strength": 0, "nearest_opposing_zone": 0.0,
        "opposing_zone_distance_atr": 999.0, "opposing_zone_near": False,
        "opposing_zone_strength": 0, "structure_state": "UNKNOWN",
        "breakout_state": "NONE", "breakout_level": 0.0, "breakout_retest": False,
        "zone_rejection": False, "reason": "insufficient_valid_data",
    }
    if direction not in {"BUY", "SELL"} or not isinstance(closed_frame, pd.DataFrame):
        return result
    required = {"open", "high", "low", "close", "volume"}
    if not required.issubset(closed_frame.columns) or len(closed_frame) < 60:
        return result
    frame = closed_frame.tail(180).copy()
    for col in required:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close", "volume"])
    if len(frame) < 60 or (frame["close"] <= 0).any():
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
    vol_avg = frame["volume"].rolling(20).mean()
    atr = _num(atr_s.iloc[-1])
    adx = _num(adx_s.iloc[-1])
    plus, minus = _num(plus_s.iloc[-1]), _num(minus_s.iloc[-1])
    hist_now, hist_prev = _num(hist_s.iloc[-1]), _num(hist_s.iloc[-2])
    tsi_now, tsi_prev = _num(tsi_s.iloc[-1]), _num(tsi_s.iloc[-2])
    rsi = _num(rsi_s.iloc[-1], 50.0)
    volume_ratio = _num(frame["volume"].iloc[-1] / vol_avg.iloc[-1]) if _num(vol_avg.iloc[-1]) > 0 else 0.0
    if atr <= 0 or not all(math.isfinite(x) for x in (adx, plus, minus, hist_now, tsi_now, rsi)):
        return result
    zone_context = _structure_zone_context(frame, direction, mark, atr)

    di_gap = abs(plus-minus)
    di_aligned = plus > minus if direction == "BUY" else minus > plus
    ema_aligned = (ema9.iloc[-1] > ema50.iloc[-1] > ema200.iloc[-1]) if direction == "BUY" else (ema9.iloc[-1] < ema50.iloc[-1] < ema200.iloc[-1])
    macd_support = hist_now > 0 if direction == "BUY" else hist_now < 0
    tsi_support = tsi_now > 0 if direction == "BUY" else tsi_now < 0
    if adx < 18.0 or (adx < 20.0 and di_gap < 5.0 and not ema_aligned):
        regime = "RANGE"
    elif adx >= 22.0 and di_aligned and ema_aligned and macd_support and tsi_support:
        regime = "TREND"
    else:
        regime = "TRANSITION"

    # Locate the actual entry candle when timestamps are available; never label
    # an entry late from today's distance after the trade has already evolved.
    entry_late = False
    entry_timing = "UNKNOWN"
    try:
        stamp_col = "timestamp" if "timestamp" in frame.columns else None
        entry_ts = _num(entry_timestamp)
        if stamp_col and entry_ts > 0:
            stamps = pd.to_numeric(frame[stamp_col], errors="coerce")
            timestamp_scale = 1000.0 if stamps.dropna().median() > 1e12 else 1.0
            if timestamp_scale > 1.0:
                entry_ts *= timestamp_scale
            idx = (stamps-entry_ts).abs().idxmin()
            if abs(_num(stamps.loc[idx])-entry_ts) <= 2 * 900.0 * timestamp_scale:
                entry_i = frame.index.get_loc(idx)
                e9_at = _num(ema9.loc[idx])
                atr_at = _num(atr_s.loc[idx])
                rsi_at = _num(rsi_s.loc[idx], 50.0)
                if atr_at > 0 and e9_at > 0:
                    extension = abs(entry-e9_at) / atr_at
                    directional_exhaustion = (rsi_at >= 68 and direction == "BUY") or (rsi_at <= 32 and direction == "SELL")
                    late_extension = extension >= 1.25
                    if entry_i >= 3:
                        local = frame.iloc[max(0, entry_i-20):entry_i+1]
                        span = max(_num(local["high"].max())-_num(local["low"].min()), atr_at)
                        location = (entry-_num(local["low"].min()))/span
                        near_edge = location >= 0.85 if direction == "BUY" else location <= 0.15
                    else:
                        near_edge = False
                    # A fresh entry printed at the edge of the recent range while RSI is
                    # exhausted is itself a late-entry condition, even if the
                    # close is not far from EMA9 (common in fast, orderly trends).
                    entry_late = bool(
                        (late_extension and (directional_exhaustion or near_edge))
                        or (near_edge and directional_exhaustion)
                    )
                    entry_timing = "LATE" if entry_late else "ON_TIME"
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

    # Active candle is used only if a current OHLC row is explicitly supplied.
    bar = active_candle if isinstance(active_candle, dict) else {}
    o, h, lo = _num(bar.get("open")), _num(bar.get("high")), _num(bar.get("low"))
    if not (o > 0 and h >= o and lo > 0 and lo <= o and h >= lo):
        result.update({"valid": True, "market_regime": regime, "entry_timing": entry_timing,
                       "late_entry": entry_late, "reason": "no_verified_active_candle"})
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
    if zone_context.get("zone_rejection"):
        score += 1.5
        reasons.append("rejection_at_opposing_support_resistance_zone")
    if str(zone_context.get("breakout_state", "")).startswith("FALSE_BREAKOUT"):
        score += 1.0
        reasons.append("failed_breakout_reclaim")
    confirmed = bool(retraced and (sweep or wick_rejection or structure_break) and score >= (7.0 if regime == "TREND" and not entry_late else 5.5))
    stop_near = bool(_num(stop_price) > 0 and distance_to_stop <= max((atr/entry)*0.50*100.0, 0.10))
    stop_warning = bool(current_move > 0 and ((stop_near and (confirmed or entry_late)) or (entry_late and mfe >= 0.25 and pullback >= max(0.10, mfe*0.50))))
    tier = max((x for x in (0.25, 0.50, 1.00, 2.00) if mfe >= x), default=0.0)
    result.update({
        "valid": True, "market_regime": regime, "entry_timing": entry_timing,
        "late_entry": entry_late, "reversal_score": round(score, 2),
        "reversal_confirmed": confirmed, "reversal_type": "LIQUIDITY_SWEEP" if sweep else "WICK_REJECTION" if wick_rejection else "STRUCTURE_BREAK" if structure_break else "MOMENTUM_FADE" if momentum_fading else "NONE",
        "favorable_excursion_pct": round(mfe, 5), "current_favorable_pct": round(current_move, 5),
        "pullback_pct": round(pullback, 5), "retracement_confirmed": retraced,
        "liquidity_sweep": bool(sweep), "rejection_confirmed": bool(wick_rejection),
        "capture_tier_pct": tier, "stop_distance_pct": round(stop_distance, 5),
        "stop_risk_warning": stop_warning, "distance_to_stop_pct": round(distance_to_stop, 5),
        "structure_break": structure_break, "entry_market_regime": result.get("entry_market_regime", "UNKNOWN"),
        "gross_roe_at_tier_pct": round(tier * max(1.0, _num(leverage, 20.0)), 3),
        "adx": round(adx, 3),
        "di_plus": round(plus, 3), "di_minus": round(minus, 3),
        "macd_histogram": hist_now, "tsi_spread": tsi_now, "rsi": round(rsi, 2),
        "volume_ratio": round(volume_ratio, 3), "atr": atr,
        **zone_context,
        "reason": ",".join(reasons) if reasons else "no_confirmed_reversal",
        "leverage": max(1.0, _num(leverage, 20.0)),
    })
    return result
