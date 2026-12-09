"""Closed-candle MACD + True Strength Index position-management policy.

Pure calculations only: no exchange, entry, or order side effects. Callers must
supply a validated completed-candle frame and route any resulting close through
the existing verified execution path.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Dict, Iterable, Optional


EARLY = "EARLY"
MID = "MID"
LATE = "LATE"
TREND = "TREND_MODE"
NORMAL = "NORMAL_MONITORING"
SCALP = "SCALP_MODE"
PROFIT_PROTECTION = "PROFIT_PROTECTION_MODE"


def _num(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        result = float(value)
        return result if isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default


def macd_tsi_snapshot(frame: Any, side: str, *, minimum_rows: int = 60) -> Dict[str, Any]:
    """Calculate MACD(12,26,9), TSI(13,13,25) from completed candles only.

    The function requires an explicit timestamp column and finite OHLCV values;
    it intentionally refuses data without timestamps so a forming bar cannot be
    accidentally treated as confirmed.
    """
    result: Dict[str, Any] = {
        "valid": False, "reason": "insufficient_or_invalid_closed_candles",
        "macd": None, "macd_signal": None, "macd_hist": None,
        "tsi": None, "tsi_signal": None, "tsi_hist": None,
        "macd_dominance": "UNKNOWN", "tsi_dominance": "UNKNOWN",
        "histogram_expanding": False, "histogram_contracting": False,
        "macd_opposite_cross": False, "tsi_opposite_cross": False,
        "pre_cross": False, "momentum_supporting": False,
        "adverse_divergence": False, "macd_distance_to_cross": None,
        "tsi_distance_to_cross": None,
        "macd_gap_contracting": False, "tsi_gap_contracting": False,
        "histogram_slope": None, "tsi_slope": None,
        "closed_candle_ts": None,
    }
    direction = str(side or "").upper()
    if direction not in {"BUY", "SELL"} or frame is None or not hasattr(frame, "columns"):
        result["reason"] = "invalid_side_or_frame"
        return result
    try:
        import pandas as pd
        if not {"timestamp", "close", "open", "high", "low", "volume"}.issubset(frame.columns):
            result["reason"] = "missing_timestamp_or_ohlcv"
            return result
        data = frame.loc[:, ["timestamp", "open", "high", "low", "close", "volume"]].copy()
        for name in data.columns:
            data[name] = pd.to_numeric(data[name], errors="coerce")
        data = data.dropna().sort_values("timestamp").drop_duplicates("timestamp", keep="last")
        if len(data) < minimum_rows or not (data["close"] > 0).all() or not (data["high"] >= data["low"]).all():
            return result
        close = data["close"].astype(float)
        macd_line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
        macd_signal = macd_line.ewm(span=9, adjust=False).mean()
        hist = macd_line - macd_signal
        delta = close.diff()
        smooth = delta.ewm(span=13, adjust=False).mean().ewm(span=13, adjust=False).mean()
        abs_smooth = delta.abs().ewm(span=13, adjust=False).mean().ewm(span=13, adjust=False).mean()
        tsi = 100.0 * smooth / abs_smooth.replace(0, float("nan"))
        tsi_signal = tsi.ewm(span=25, adjust=False).mean()
        tsi_hist = tsi - tsi_signal
        values = [macd_line.iloc[-1], macd_signal.iloc[-1], hist.iloc[-1],
                  tsi.iloc[-1], tsi_signal.iloc[-1], tsi_hist.iloc[-1],
                  hist.iloc[-2], tsi_hist.iloc[-2]]
        if any(not isfinite(float(x)) for x in values):
            result["reason"] = "nonfinite_indicator_values"
            return result
        macd_dom = (float(macd_line.iloc[-1]) > float(macd_signal.iloc[-1]) and float(macd_line.iloc[-1]) >= 0) if direction == "BUY" else (float(macd_line.iloc[-1]) < float(macd_signal.iloc[-1]) and float(macd_line.iloc[-1]) <= 0)
        tsi_dom = (float(tsi.iloc[-1]) >= float(tsi_signal.iloc[-1]) and float(tsi.iloc[-1]) > 0) if direction == "BUY" else (float(tsi.iloc[-1]) <= float(tsi_signal.iloc[-1]) and float(tsi.iloc[-1]) < 0)
        side_hist = hist if direction == "BUY" else -hist
        side_tsi_hist = tsi_hist if direction == "BUY" else -tsi_hist
        expanding = float(side_hist.iloc[-1]) > float(side_hist.iloc[-2])
        contracting = (float(side_hist.iloc[-1]) >= 0 and abs(float(side_hist.iloc[-1])) < abs(float(side_hist.iloc[-2])))
        macd_cross = (float(macd_line.iloc[-2]) >= float(macd_signal.iloc[-2]) and float(macd_line.iloc[-1]) < float(macd_signal.iloc[-1])) if direction == "BUY" else (float(macd_line.iloc[-2]) <= float(macd_signal.iloc[-2]) and float(macd_line.iloc[-1]) > float(macd_signal.iloc[-1]))
        tsi_cross = (float(tsi.iloc[-2]) >= float(tsi_signal.iloc[-2]) and float(tsi.iloc[-1]) < float(tsi_signal.iloc[-1])) if direction == "BUY" else (float(tsi.iloc[-2]) <= float(tsi_signal.iloc[-2]) and float(tsi.iloc[-1]) > float(tsi_signal.iloc[-1]))
        # Early warning: histogram has contracted materially while TSI momentum
        # begins to lose directional control; neither signal alone is sufficient.
        macd_gap_signed = (float(macd_line.iloc[-1]) - float(macd_signal.iloc[-1])) * (1 if direction == "BUY" else -1)
        macd_gap_prev = (float(macd_line.iloc[-2]) - float(macd_signal.iloc[-2])) * (1 if direction == "BUY" else -1)
        tsi_gap_signed = (float(tsi.iloc[-1]) - float(tsi_signal.iloc[-1])) * (1 if direction == "BUY" else -1)
        tsi_gap_prev = (float(tsi.iloc[-2]) - float(tsi_signal.iloc[-2])) * (1 if direction == "BUY" else -1)
        pre_cross = (macd_gap_signed > 0 and tsi_gap_signed > 0
                     and macd_gap_signed < macd_gap_prev and tsi_gap_signed < tsi_gap_prev)
        adverse_divergence = False
        # Compare the latest two confirmed local price pivots (each has a closed
        # bar to its right) against the indicator value at the pivot.
        pivot_source = data["high"] if direction == "BUY" else data["low"]
        pivots = []
        start = max(1, len(data) - 32)
        for i in range(start, len(data) - 1):
            prev, point, nxt = float(pivot_source.iloc[i - 1]), float(pivot_source.iloc[i]), float(pivot_source.iloc[i + 1])
            is_pivot = point >= prev and point > nxt if direction == "BUY" else point <= prev and point < nxt
            if is_pivot:
                pivots.append(i)
        if len(pivots) >= 2:
            p1, p2 = pivots[-2], pivots[-1]
            price1, price2 = float(pivot_source.iloc[p1]), float(pivot_source.iloc[p2])
            macd1, macd2 = float(macd_line.iloc[p1]), float(macd_line.iloc[p2])
            tsi1, tsi2 = float(tsi.iloc[p1]), float(tsi.iloc[p2])
            if direction == "BUY":
                adverse_divergence = price2 > price1 * 1.0005 and (macd2 < macd1 or tsi2 < tsi1)
            else:
                adverse_divergence = price2 < price1 * 0.9995 and (macd2 > macd1 or tsi2 > tsi1)
        ts = float(data["timestamp"].iloc[-1])
        result.update({
            "valid": True, "reason": "closed_candle_indicators_valid",
            "macd": float(macd_line.iloc[-1]), "macd_signal": float(macd_signal.iloc[-1]),
            "macd_hist": float(hist.iloc[-1]), "tsi": float(tsi.iloc[-1]),
            "tsi_signal": float(tsi_signal.iloc[-1]), "tsi_hist": float(tsi_hist.iloc[-1]),
            "macd_dominance": ("BULLISH" if macd_dom else "BEARISH") if direction == "BUY" else ("BEARISH" if macd_dom else "BULLISH"),
            "tsi_dominance": "SUPPORTING" if tsi_dom else "WEAKENING",
            "macd_supporting": bool(macd_dom), "tsi_supporting": bool(tsi_dom),
            "histogram_expanding": bool(expanding), "histogram_contracting": bool(contracting),
            "macd_opposite_cross": bool(macd_cross), "tsi_opposite_cross": bool(tsi_cross),
            "pre_cross": bool(pre_cross), "momentum_supporting": bool(macd_dom and tsi_dom),
            "adverse_divergence": bool(adverse_divergence),
            "macd_distance_to_cross": abs(macd_gap_signed),
            "tsi_distance_to_cross": abs(tsi_gap_signed),
            "macd_gap_contracting": bool(macd_gap_signed > 0 and macd_gap_signed < macd_gap_prev),
            "tsi_gap_contracting": bool(tsi_gap_signed > 0 and tsi_gap_signed < tsi_gap_prev),
            "histogram_slope": float(side_hist.iloc[-1] - side_hist.iloc[-2]),
            "tsi_slope": float((tsi.iloc[-1] - tsi.iloc[-2]) * (1 if direction == "BUY" else -1)),
            "closed_candle_ts": ts,
        })
        return result
    except Exception:
        result["reason"] = "indicator_calculation_error"
        return result


def classify_entry_quality(snapshot: Dict[str, Any], *, side: str, entry_price: float,
                           current_price: float, atr: float,
                           adverse_rejection: bool = False,
                           near_opposing_liquidity: bool = False,
                           late_score_threshold: int = 3) -> Dict[str, Any]:
    """Classify a filled position using independent evidence; uncertainty is MID."""
    out = {"quality": MID, "mode": NORMAL, "score": 0, "evidence": [],
           "confidence": 0.0, "reason": "insufficient_evidence"}
    snap = snapshot if isinstance(snapshot, dict) else {}
    if not snap.get("valid"):
        out["reason"] = "indicator_data_unavailable"
        return out
    direction = str(side or "").upper()
    entry, price, volatility = _num(entry_price, 0.0), _num(current_price, 0.0), _num(atr, 0.0)
    if direction not in {"BUY", "SELL"} or not entry or not price or not volatility or entry <= 0 or price <= 0 or volatility <= 0:
        out["reason"] = "price_or_atr_unavailable"
        return out
    distance = abs(price - entry) / volatility
    aligned_macd, aligned_tsi = bool(snap.get("macd_supporting")), bool(snap.get("tsi_supporting"))
    contracting = bool(snap.get("histogram_contracting"))
    opposite_macd, opposite_tsi = bool(snap.get("macd_opposite_cross")), bool(snap.get("tsi_opposite_cross"))
    evidence = []
    if distance >= 1.8:
        evidence.append("price_extension_ge_1_8_atr")
    if distance >= 2.5:
        evidence.append("price_extension_ge_2_5_atr")
    if not aligned_macd:
        evidence.append("macd_not_supportive")
    if not aligned_tsi:
        evidence.append("tsi_not_supportive")
    if contracting:
        evidence.append("macd_histogram_contraction")
    if opposite_macd:
        evidence.append("macd_opposite_crossover")
    if opposite_tsi:
        evidence.append("tsi_opposite_crossover")
    if bool(snap.get("adverse_divergence")):
        evidence.append("macd_or_tsi_adverse_divergence")
    if bool(snap.get("pre_cross")):
        evidence.append("combined_pre_cross_weakening")
    if adverse_rejection:
        evidence.append("closed_candle_adverse_rejection")
    if near_opposing_liquidity:
        evidence.append("near_opposing_liquidity")
    # Independent signals: price extension, MACD deterioration, TSI deterioration,
    # price rejection, and opposing structure. No single observation is enough.
    score = min(6, sum((distance >= 1.8, not aligned_macd, contracting or opposite_macd,
                        not aligned_tsi or opposite_tsi, adverse_rejection,
                        near_opposing_liquidity, bool(snap.get("adverse_divergence")))))
    if score >= late_score_threshold and (not aligned_macd or not aligned_tsi or contracting or opposite_macd or opposite_tsi):
        quality, mode = LATE, SCALP
        reason = "multiple_independent_late_entry_signals"
    elif aligned_macd and aligned_tsi and bool(snap.get("histogram_expanding")) and distance <= 1.0 and not adverse_rejection:
        quality, mode, reason = EARLY, TREND, "aligned_expanding_momentum_near_entry"
    else:
        quality, mode, reason = MID, NORMAL, "trend_supported_or_mixed_evidence"
    return {"quality": quality, "mode": mode, "score": score,
            "evidence": evidence, "confidence": round(score / 6.0, 3),
            "reason": reason, "atr_distance": round(distance, 4)}


def adaptive_single_target(*, side: str, entry_price: float, atr: float,
                           opposing_level: float = 0.0, remaining_qty: float = 0.0,
                           taker_fee_rate: float = 0.001,
                           slippage_rate: float = 0.0005,
                           min_net_profit_usdt: float = 0.0) -> Dict[str, Any]:
    """Plan a single conservative price target net of round-trip cost estimates.

    Cost rates are explicit parameters and should be calibrated to exchange tier
    and observed fills; defaults are conservative planning assumptions, not a
    promised return. The target is capped before a nearby opposing liquidity level.
    """
    direction = str(side or "").upper()
    entry, volatility = _num(entry_price, 0.0), _num(atr, 0.0)
    level, qty = _num(opposing_level, 0.0), _num(remaining_qty, 0.0)
    fee, slip = _num(taker_fee_rate), _num(slippage_rate)
    min_net = max(0.0, _num(min_net_profit_usdt, 0.0) or 0.0)
    result = {"valid": False, "target_price": 0.0, "reason": "insufficient_inputs",
              "estimated_round_trip_cost_usdt": 0.0, "estimated_net_profit_usdt": 0.0,
              "gross_move": 0.0}
    if direction not in {"BUY", "SELL"} or not entry or entry <= 0 or not volatility or volatility <= 0 or not qty or qty <= 0 or fee is None or slip is None or fee < 0 or slip < 0:
        return result
    # Round-trip fees/slippage assessed on both entry and exit notional.
    cost_rate = 2.0 * (fee + slip)
    cost_per_unit = entry * cost_rate
    required_move = cost_per_unit + min_net / qty
    desired_move = max(0.55 * volatility, required_move * 1.25)
    desired_move = min(desired_move, 1.35 * volatility)
    if desired_move <= required_move:
        result["reason"] = "fees_slippage_exceed_conservative_atr_target"
        return result
    distance = desired_move
    if level and level > 0:
        pool_distance = level - entry if direction == "BUY" else entry - level
        if pool_distance > 0:
            distance = min(distance, max(0.0, pool_distance - 0.12 * volatility))
    if distance <= required_move:
        result["reason"] = "opposing_liquidity_too_close_for_net_profit"
        return result
    target = entry + distance if direction == "BUY" else entry - distance
    if target <= 0:
        return result
    gross = distance * qty
    costs = cost_rate * (entry + target) * 0.5 * qty
    net = gross - costs
    if net <= min_net:
        result["reason"] = "target_does_not_cover_estimated_costs"
        return result
    return {"valid": True, "target_price": round(target, 12),
            "reason": "atr_target_capped_before_opposing_liquidity_net_of_costs",
            "estimated_round_trip_cost_usdt": round(costs, 8),
            "estimated_net_profit_usdt": round(net, 8), "gross_move": round(distance, 12),
            "fee_rate_per_side": fee, "slippage_rate_per_side": slip}


def rejection_candle(frame: Any, side: str, atr: float) -> bool:
    """Confirm a closed-bar rejection wick opposing the position near candle close."""
    if frame is None or len(frame) < 2 or not hasattr(frame, "columns"):
        return False
    try:
        row = frame.iloc[-1]
        o, h, lo, c, vol = (_num(row.get(k)) for k in ("open", "high", "low", "close", "volume"))
        volatility = _num(atr, 0.0)
        if None in (o, h, lo, c, vol) or not volatility or volatility <= 0:
            return False
        span = h - lo
        if span <= 0 or span < 0.5 * volatility:
            return False
        body = abs(c - o)
        if str(side or "").upper() == "BUY":
            wick = h - max(o, c)
            close_location = (c - lo) / span
        elif str(side or "").upper() == "SELL":
            wick = min(o, c) - lo
            close_location = (h - c) / span
        else:
            return False
        return wick / span >= 0.45 and wick >= max(body, 0.15 * volatility) and close_location <= 0.45
    except Exception:
        return False


def profitable_reversal(snapshot: Dict[str, Any], *, rejection: bool,
                        estimated_net_profit: float) -> bool:
    """Require multi-indicator weakening, a closed rejection candle and net profit."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    if not snap.get("valid") or not rejection or (_num(estimated_net_profit, 0.0) or 0.0) <= 0:
        return False
    return bool(snap.get("macd_opposite_cross") and snap.get("tsi_opposite_cross"))


def assess_dynamic_momentum(snapshot: Dict[str, Any], *, current_roe: float,
                            peak_roe: float, peak_drawdown_roe: float,
                            price_confirmation: bool,
                            estimated_net_profit: float) -> Dict[str, Any]:
    """Combine MACD, TSI, closed price evidence and realized-in-position profit state."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    out = {"valid": False, "mode": NORMAL, "stage": "UNKNOWN", "reason": "indicator_data_unavailable",
           "early_warning": False, "convergence": False, "profit_protection": False,
           "reversal_confirmed": False, "evidence": []}
    if not snap.get("valid"):
        return out
    roe = _num(current_roe, 0.0) or 0.0
    peak = max(0.0, _num(peak_roe, 0.0) or 0.0)
    drawdown = max(0.0, _num(peak_drawdown_roe, 0.0) or 0.0)
    net_profit = _num(estimated_net_profit, 0.0) or 0.0
    macd_weak = bool(snap.get("histogram_contracting") or snap.get("macd_gap_contracting") or snap.get("macd_opposite_cross") or not snap.get("macd_supporting"))
    tsi_weak = bool(snap.get("tsi_gap_contracting") or snap.get("tsi_opposite_cross") or not snap.get("tsi_supporting") or (_num(snap.get("tsi_slope"), 0.0) or 0.0) <= 0)
    both_support = bool(snap.get("macd_supporting") and snap.get("tsi_supporting"))
    early = bool(snap.get("histogram_contracting") or snap.get("macd_gap_contracting") or snap.get("tsi_gap_contracting") or not snap.get("macd_supporting") or not snap.get("tsi_supporting"))
    convergence = bool(macd_weak and tsi_weak and (snap.get("pre_cross") or snap.get("macd_gap_contracting") or snap.get("tsi_gap_contracting")))
    profitable = bool(roe > 0 and net_profit > 0)
    drawdown_meaningful = drawdown >= max(0.25, peak * 0.18)
    protection = bool(convergence and price_confirmation and profitable and drawdown_meaningful)
    reversal = bool(snap.get("macd_opposite_cross") and snap.get("tsi_opposite_cross")
                    and price_confirmation and profitable and drawdown_meaningful)
    if reversal:
        mode, stage, reason = PROFIT_PROTECTION, "REVERSAL_CONFIRMED", "joint_opposing_crosses_with_price_and_peak_profit_confirmation"
    elif protection:
        mode, stage, reason = PROFIT_PROTECTION, "PROFIT_PROTECTION", "pre_cross_joint_deterioration_with_price_and_peak_profit_confirmation"
    elif convergence:
        mode, stage, reason = SCALP, "MOMENTUM_CONVERGENCE", "both_indicators_converging_no_exit_without_price_profit_confirmation"
    elif early:
        mode, stage, reason = SCALP, "EARLY_WARNING", "momentum_warning_requires_more_evidence"
    elif both_support and bool(snap.get("histogram_expanding")) and not snap.get("adverse_divergence"):
        mode, stage, reason = TREND, "MOMENTUM_HEALTHY", "macd_tsi_support_and_expansion"
    else:
        mode, stage, reason = SCALP, "CAUTION", "continuation_not_proven_but_no_confirmed_reversal"
    evidence = []
    if snap.get("histogram_contracting"): evidence.append("macd_histogram_contracting")
    if snap.get("macd_gap_contracting"): evidence.append("macd_signal_convergence")
    if snap.get("tsi_gap_contracting"): evidence.append("tsi_signal_convergence")
    if not snap.get("macd_supporting"): evidence.append("macd_not_supportive")
    if not snap.get("tsi_supporting"): evidence.append("tsi_not_supportive")
    if price_confirmation: evidence.append("closed_price_rejection_or_structure_confirmation")
    if profitable: evidence.append("positive_current_net_profit_and_roe")
    if drawdown_meaningful: evidence.append("meaningful_drawdown_from_peak_roe")
    return {"valid": True, "mode": mode, "stage": stage, "reason": reason,
            "early_warning": early, "convergence": convergence,
            "profit_protection": protection, "reversal_confirmed": reversal,
            "current_roe": roe, "peak_roe": peak, "peak_drawdown_roe": drawdown,
            "evidence": evidence}


def estimate_net_profit(*, side: str, entry_price: float, exit_price: float,
                        quantity: float, taker_fee_rate: float = 0.001,
                        slippage_rate: float = 0.0005) -> float:
    """Estimate linear-contract net PnL after round-trip fee/slippage assumptions."""
    direction = str(side or "").upper()
    entry, exit_, qty = _num(entry_price, 0.0), _num(exit_price, 0.0), _num(quantity, 0.0)
    fee, slip = _num(taker_fee_rate), _num(slippage_rate)
    if direction not in {"BUY", "SELL"} or not entry or not exit_ or not qty or entry <= 0 or exit_ <= 0 or qty <= 0 or fee is None or slip is None or fee < 0 or slip < 0:
        return 0.0
    gross = (exit_ - entry) * qty if direction == "BUY" else (entry - exit_) * qty
    cost = (entry + exit_) * qty * (fee + slip)
    return gross - cost
