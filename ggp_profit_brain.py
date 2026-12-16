"""Single, deterministic profit-mode policy for the GGP trade manager.

This module makes no exchange calls and never sends orders. It only classifies
trade-management mode and computes price targets; execution and fill verification
remain in the existing GGP execution layer.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Dict, Iterable, Optional, Tuple


RANGE_PROFIT_TARGETS_PCT = (0.5, 1.0, 2.0)
RANGE_MODE = "RANGE_SCALP"
TREND_MODE = "TREND_RIDE"
STANDARD_MODE = "TWO_STAGE_50_50"


REVERSAL_ENTRY_SETUPS = frozenset({
    "LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL",
    "EXHAUSTION_REVERSAL",
})
TREND_ENTRY_SETUPS = frozenset({
    "TREND_CONTINUATION_RETEST", "ACCEPTANCE_CONTINUATION",
})


def classify_entry_management_profile(setup_type: Any, entry_mode: str = "") -> str:
    """Freeze the position's intended management style at entry.

    This identity is independent from the evolving market/profit regime:
    a scalp setup can occur during a broader trend and remains a scalp entry.
    """
    setup = str(setup_type or "").strip().upper()
    mode = str(entry_mode or "").strip().upper()
    if setup in REVERSAL_ENTRY_SETUPS:
        return "SCALP"
    if setup in TREND_ENTRY_SETUPS:
        return "TREND"
    if setup == "INSTITUTIONAL_GOLDEN_CROSS":
        return "SCALP" if mode == "EARLY_SCALP" else "TREND"
    return "STANDARD"


def _number(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        result = float(value)
        return result if isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default



def adaptive_trail_multiplier(base_multiplier: float, continuation_probability: float, adx: float,
                              distribution_risk: float, exit_warning: int, ema_state: str = "UNKNOWN",
                              peak_drawdown_roe: float = 0.0, tp1_verified: bool = True) -> float:
    """RORO-derived adaptive runner defense; only returns a multiplier, never sends orders.

    A confirmed expanding trend gets room. Distribution, warnings and giveback
    progressively tighten the stop. It never widens an already-committed stop;
    the caller applies the existing monotonic ratchet.
    """
    mult = _number(base_multiplier, 1.5) or 1.5
    cont = _number(continuation_probability, 0.0) or 0.0
    adx_value = _number(adx, 0.0) or 0.0
    dist = _number(distribution_risk, 0.0) or 0.0
    warning = int(_number(exit_warning, 0.0) or 0)
    giveback = max(0.0, _number(peak_drawdown_roe, 0.0) or 0.0)
    if cont >= 0.78 and adx_value >= 25 and dist < 35 and warning <= 1:
        mult *= 1.20
    elif cont < 0.55 or dist >= 45 or warning >= 3:
        mult *= 0.75
    if dist >= 65 or warning >= 4:
        mult *= 0.75
    if ema_state in {"TREND_RIDE", "EMA20_PULLBACK", "EMA50_PULLBACK"} and cont >= 0.60 and dist < 45 and warning <= 2:
        mult *= 1.08
    elif ema_state == "EMA20_RETEST_PENDING" and cont >= 0.50 and dist < 45 and warning <= 2:
        mult *= 1.04
    elif ema_state in {"EMA50_BREAK_PENDING", "EMA50_BREAK_CONFIRMED"}:
        mult *= 0.82 if ema_state == "EMA50_BREAK_PENDING" else 0.65
    # Once meaningful MFE exists, reduce the amount of profit given back.
    if giveback >= 12:
        mult *= 0.80
    if giveback >= 25:
        mult *= 0.75
    if tp1_verified:
        mult *= 0.95
    return max(0.55, min(3.5, mult))


def ema_trend_context(df_closed: Any, side: str, atr: float = 0.0) -> Dict[str, Any]:
    """Classify completed-candle EMA20/EMA50 structure; no live/incomplete bar use."""
    result = {"state": "INSUFFICIENT_DATA", "ema20": None, "ema50": None,
              "close": None, "trend_aligned": False, "hold_structure": False,
              "break_confirmed": False}
    direction = str(side or "").upper()
    if direction not in {"BUY", "SELL"} or df_closed is None or len(df_closed) < 55:
        return result
    try:
        import pandas as pd
        close = pd.to_numeric(df_closed["close"], errors="coerce").dropna().astype(float)
        if len(close) < 55:
            return result
        ema20 = close.ewm(span=20, adjust=False).mean()
        ema50 = close.ewm(span=50, adjust=False).mean()
        c, e20, e50 = float(close.iloc[-1]), float(ema20.iloc[-1]), float(ema50.iloc[-1])
        p1, p2 = float(close.iloc[-2]), float(close.iloc[-3])
        aligned = e20 > e50 if direction == "BUY" else e20 < e50
        if direction == "BUY":
            if aligned and c >= e20: state = "TREND_RIDE"
            elif aligned and c >= e50: state = "EMA20_PULLBACK"
            elif aligned and c < e50: state = "EMA50_BREAK_PENDING" if p1 >= float(ema50.iloc[-2]) else "EMA50_BREAK_CONFIRMED"
            else: state = "EMA50_BREAK_PENDING" if c >= e50 else "EMA50_BREAK_CONFIRMED"
        else:
            if aligned and c <= e20: state = "TREND_RIDE"
            elif aligned and c <= e50: state = "EMA20_PULLBACK"
            elif aligned and c > e50: state = "EMA50_BREAK_PENDING" if p1 <= float(ema50.iloc[-2]) else "EMA50_BREAK_CONFIRMED"
            else: state = "EMA50_BREAK_PENDING" if c <= e50 else "EMA50_BREAK_CONFIRMED"
        result.update({"state": state, "ema20": e20, "ema50": e50, "close": c,
                       "trend_aligned": bool(aligned),
                       "hold_structure": state in {"TREND_RIDE", "EMA20_PULLBACK"},
                       "break_confirmed": state == "EMA50_BREAK_CONFIRMED"})
        return result
    except Exception:
        return result


def classify_profit_mode(context: Dict[str, Any]) -> Tuple[str, str, Tuple[str, ...]]:
    """Classify only from observed evidence; UNKNOWN never means RANGE_SCALP.

    RANGE_SCALP is deliberately gated by multiple independent signs of a weak,
    choppy or thin market. Missing data falls back to the safer 50/50 plan.
    """
    ctx = context if isinstance(context, dict) else {}
    side = str(ctx.get("side") or "").upper()
    if side not in {"BUY", "SELL"}:
        return STANDARD_MODE, "invalid_side_default_two_stage", ("invalid_side",)

    regime = str(ctx.get("regime") or "UNKNOWN").upper()
    state = str(ctx.get("trade_state") or "UNKNOWN").upper()
    adaptive_regime = str(ctx.get("adaptive_regime") or "UNKNOWN").upper()
    adx = _number(ctx.get("adx"))
    adx_slope = _number(ctx.get("adx_slope"))
    continuation = _number(ctx.get("continuation_probability"))
    plus = _number(ctx.get("di_plus"))
    minus = _number(ctx.get("di_minus"))
    volume_ratio = _number(ctx.get("volume_ratio"))
    momentum_strength = _number(ctx.get("momentum_strength"))
    spread_pct = _number(ctx.get("spread_pct"))
    depth_usdt = _number(ctx.get("orderbook_depth_usdt"))
    liquidity_quality = str(ctx.get("liquidity_quality") or "UNKNOWN").upper()
    structure_broken = bool(ctx.get("structure_broken", False))

    di_known = plus is not None and minus is not None
    di_aligned = (plus > minus) if side == "BUY" and di_known else (minus > plus) if side == "SELL" and di_known else False
    di_spread = abs(plus - minus) if di_known else None
    range_labels = {"RANGE", "RANGE_CHOP", "CHOP", "CHOPPY", "COMPRESSION", "SIDEWAYS", "RANGING", "RANGE_BOUND", "LOW_VOLATILITY"}
    regime_range = (
        regime in range_labels or state in range_labels
        or adaptive_regime == "RANGE"
    )
    weak_adx = adx is not None and (adx < 18.0 or (adx < 20.0 and adx_slope is not None and adx_slope <= 0.0))
    weak_continuation = continuation is not None and continuation <= 0.48
    low_volume = volume_ratio is not None and volume_ratio <= 0.75
    very_low_volume = volume_ratio is not None and volume_ratio <= 0.60
    di_tangled = di_spread is not None and di_spread <= 3.0
    weak_momentum = momentum_strength is not None and momentum_strength < 35.0
    wide_spread = spread_pct is not None and spread_pct >= 0.15
    shallow_book = depth_usdt is not None and depth_usdt > 0 and depth_usdt < _number(ctx.get("min_orderbook_depth_usdt"), 0.0)
    explicit_thin = liquidity_quality in {"THIN", "LOW", "ILLIQUID", "POOR"}
    thin_liquidity = explicit_thin or wide_spread or shallow_book

    evidence = []
    if regime_range:
        evidence.append("range_or_chop_regime")
    if adaptive_regime == "RANGE":
        evidence.append("closed_candle_multi_factor_range")
    elif adaptive_regime == "TREND":
        evidence.append("closed_candle_multi_factor_trend")
    if weak_adx:
        evidence.append("weak_or_falling_adx")
    if weak_continuation:
        evidence.append("weak_continuation_probability")
    if low_volume:
        evidence.append("low_relative_volume")
    if di_tangled:
        evidence.append("di_pressure_tangled")
    if weak_momentum:
        evidence.append("weak_momentum")
    if thin_liquidity:
        evidence.append("thin_liquidity_evidence")
    if structure_broken:
        evidence.append("trend_structure_broken")

    # Trend riding requires several independent, side-aligned observations.
    momentum_support = (momentum_strength is not None and momentum_strength >= 55.0) or bool(ctx.get("trend_expansion", False))
    regime_trend = (
        regime in {"STRONG_TREND", "VERY_STRONG", "EXPANSION"}
        or state in {"TREND_RIDE", "EXPANSION", "HEALTHY_PULLBACK"}
        or adaptive_regime in {"TREND", "STRONG_TREND"}
    )
    confirmed_trend = (
        adaptive_regime != "RANGE"
        and not structure_broken
        and regime_trend
        and adx is not None and adx >= 22.0
        and adx_slope is not None and adx_slope >= -1.5
        and continuation is not None and continuation >= 0.62
        and di_aligned
        and momentum_support
    )
    if confirmed_trend:
        return TREND_MODE, "confirmed_directional_regime_and_continuation", tuple(evidence + ["directional_di_alignment"])

    weakness_count = sum((weak_adx, weak_continuation, low_volume, di_tangled, weak_momentum, thin_liquidity, structure_broken))
    # RANGE_SCALP requires an identifiable range/weak regime plus more than one
    # supporting weakness, OR explicit thin-liquidity evidence plus weak trend data.
    # An explicit range label plus two independent weakness observations is
    # sufficient when at least one core trend metric is available.
    # The adaptive label is itself a multi-factor closed-candle decision;
    # it can qualify range only after its independent evidence stack passed.
    range_confirmed = (
        adaptive_regime == "RANGE"
        or (regime_range and weakness_count >= 2 and (adx is not None or continuation is not None))
    )
    weak_market_confirmed = (
        weak_adx and weak_continuation and (low_volume or di_tangled or thin_liquidity)
    )
    thin_market_confirmed = thin_liquidity and (weak_adx or weak_continuation or low_volume) and weakness_count >= 2
    if range_confirmed or weak_market_confirmed or thin_market_confirmed:
        return RANGE_MODE, "confirmed_range_weak_market_or_thin_liquidity", tuple(evidence)

    # Crucial fail-safe: indicator/API gaps do not automatically force a short
    # scalp or a full-position exit. Keep the canonical 50/50 management model.
    return STANDARD_MODE, "range_conditions_not_proven_keep_two_stage_50_50", tuple(evidence or ("insufficient_range_evidence",))


def advance_profit_mode(current_mode: str, candidate_mode: str,
                        previous_candidate: str = "", candidate_count: int = 0):
    """Require two distinct closed candles before changing management regime.

    RANGE_SCALP is selected only by proven weak/range evidence. Unknown or
    incomplete evidence maps to STANDARD_MODE, never to RANGE_SCALP or TREND_RIDE.
    The caller owns candle de-duplication and calls this once per new closed bar.
    """
    valid_modes = {RANGE_MODE, TREND_MODE, STANDARD_MODE}
    current = str(current_mode or STANDARD_MODE).upper()
    if current not in valid_modes:
        current = STANDARD_MODE
    candidate = str(candidate_mode or STANDARD_MODE).upper()
    if candidate not in valid_modes:
        candidate = STANDARD_MODE
    if candidate == current:
        return current, candidate, 0, False
    count = int(candidate_count or 0) + 1 if str(previous_candidate or "").upper() == candidate else 1
    if count >= 2:
        return candidate, candidate, 0, True
    return current, candidate, count, False


def momentum_reversal_should_exit(profit_mode: str, strategy_momentum_enabled: bool,
                                  strategy_momentum: Dict[str, Any], roe: float,
                                  entry_quality: str = "UNKNOWN") -> bool:
    """Legacy closed-candle exit, subordinate to the independent entry-quality policy.

    EARLY_ENTRY/HEALTHY_PULLBACK remain protected; LATE_ENTRY must use the
    stricter adaptive rejection + retracement + joint MACD/TSI path. RANGE_SCALP
    keeps its existing dedicated reversal management.
    """
    momentum = strategy_momentum if isinstance(strategy_momentum, dict) else {}
    mode = str(profit_mode or STANDARD_MODE).upper()
    quality = str(entry_quality or "UNKNOWN").upper()
    if mode == RANGE_MODE:
        # RANGE_SCALP owns a single adaptive target plus its own confirmed
        # closed-candle/intrabar reversal gates. Do not let this legacy path
        # bypass rejection and retracement evidence.
        return False
    if quality in {"EARLY_ENTRY", "HEALTHY_PULLBACK", "LATE_ENTRY"}:
        return False
    if mode == TREND_MODE:
        return False
    return bool(strategy_momentum_enabled and momentum.get("status") == "READY"
                and momentum.get("reversal_confirmed") and _number(roe, 0.0) > 0.25)


def trend_runner_should_defer_weak_tp2_exit(profit_mode: str, reason: str,
                                               side: str, structure_broken: bool,
                                               adx: float, continuation: float,
                                               di_plus: float, di_minus: float) -> bool:
    """Defer only a soft TP2-remote/continuation exit while trend structure persists."""
    direction = str(side or "").upper()
    if (str(profit_mode or STANDARD_MODE).upper() != TREND_MODE
            or str(reason or "") != "tp2_remote_and_continuation_weak"
            or bool(structure_broken) or direction not in {"BUY", "SELL"}):
        return False
    adx_value = _number(adx, 0.0) or 0.0
    cont = _number(continuation, 0.0) or 0.0
    plus = _number(di_plus, 0.0) or 0.0
    minus = _number(di_minus, 0.0) or 0.0
    di_aligned = plus > minus if direction == "BUY" else minus > plus
    # A modest one-bar continuation dip is tolerated only with strong ADX
    # and still-aligned directional pressure. Deep weakness is not overridden.
    return adx_value >= 22.0 and cont >= 0.35 and di_aligned


def range_target_price(side: str, entry_price: float, target_move_pct: float) -> float:
    side = str(side or "").upper()
    entry = _number(entry_price, 0.0) or 0.0
    move = _number(target_move_pct, 0.0) or 0.0
    if side not in {"BUY", "SELL"} or entry <= 0 or move <= 0:
        return 0.0
    factor = move / 100.0
    target = entry * (1.0 + factor) if side == "BUY" else entry * (1.0 - factor)
    return round(target, 12)


def target_reached(side: str, current_price: float, target_price: float) -> bool:
    side = str(side or "").upper()
    current = _number(current_price, 0.0) or 0.0
    target = _number(target_price, 0.0) or 0.0
    if side not in {"BUY", "SELL"} or current <= 0 or target <= 0:
        return False
    return current >= target if side == "BUY" else current <= target


def select_range_target_pct(context: Dict[str, Any]) -> Tuple[float, str]:
    """Select a conservative 0.5/1/2% price-move target for proven range mode.

    Thin/weak conditions always select 0.5%. 1% and 2% require completed-candle
    follow-through and independent volume/ADX/DI support, even inside a range.
    """
    ctx = context if isinstance(context, dict) else {}
    adx = _number(ctx.get("adx"), 0.0) or 0.0
    continuation = _number(ctx.get("continuation_probability"), 0.0) or 0.0
    volume_ratio = _number(ctx.get("volume_ratio"), 0.0) or 0.0
    plus = _number(ctx.get("di_plus"))
    minus = _number(ctx.get("di_minus"))
    side = str(ctx.get("side") or "").upper()
    low_liquidity = bool(ctx.get("thin_liquidity", False)) or volume_ratio <= 0.75
    if low_liquidity or adx < 18.0 or continuation < 0.45:
        return RANGE_PROFIT_TARGETS_PCT[0], "weak_or_thin_market_conservative_0.5pct"
    di_aligned = (plus > minus) if side == "BUY" and plus is not None and minus is not None else (minus > plus) if side == "SELL" and plus is not None and minus is not None else False
    aligned_count = _number(ctx.get("aligned_closed_candles"), 0.0) or 0.0
    adverse_rejection = bool(ctx.get("adverse_rejection", False))
    if aligned_count >= 2 and continuation >= 0.72 and adx >= 22 and volume_ratio >= 1.20 and di_aligned and not adverse_rejection:
        return RANGE_PROFIT_TARGETS_PCT[2], "strong_closed_candle_follow_through_2pct"
    if aligned_count >= 2 and continuation >= 0.55 and adx >= 18 and volume_ratio >= 0.85 and di_aligned and not adverse_rejection:
        return RANGE_PROFIT_TARGETS_PCT[1], "moderate_follow_through_1pct"
    return RANGE_PROFIT_TARGETS_PCT[0], "weak_follow_through_conservative_0.5pct"


def tp2_reassessment(side: str, current_price: float, tp2_price: float, atr: float,
                     continuation_probability: float, adx: float, adx_slope: float,
                     structure_aligned: bool, max_atr_distance: float = 3.0,
                     min_continuation: float = 0.45) -> Tuple[str, str]:
    side = str(side or "").upper()
    current = _number(current_price, 0.0) or 0.0
    target = _number(tp2_price, 0.0) or 0.0
    atr_value = _number(atr, 0.0) or 0.0
    continuation = _number(continuation_probability, 0.0) or 0.0
    adx_value = _number(adx, 0.0) or 0.0
    slope = _number(adx_slope, 0.0) or 0.0
    if side not in {"BUY", "SELL"} or current <= 0 or target <= 0 or atr_value <= 0:
        return "HOLD", "insufficient_tp2_evidence"
    distance = target - current if side == "BUY" else current - target
    if distance <= 0:
        return "HOLD", "target_reached"
    remote = distance / atr_value > max_atr_distance
    weakening = continuation < min_continuation or (adx_value < 18 and slope <= 0)
    if remote and weakening:
        return "CLOSE", "tp2_remote_and_continuation_weak"
    if remote and not structure_aligned:
        return "CLOSE", "tp2_remote_and_structure_lost"
    return "HOLD", "runner_structure_and_continuation_acceptable"


def thesis_failure_action(side: str, roe_pct: float, failure_score: float,
                          failure_reasons: Iterable[str], structural_invalidation: bool = False) -> Tuple[str, str]:
    """Return EXIT/PROTECT/HOLD from independent thesis-failure evidence.

    One weak signal does not force liquidation. A structural invalidation, a very
    high failure score, or two independent severe signals at a failed-thesis score
    are required for a strict exit. A positive trade with a moderate warning is
    protected at breakeven rather than force-closed.
    """
    direction = str(side or "").upper()
    reasons = {str(item).lower() for item in (failure_reasons or [])}
    roe = _number(roe_pct, 0.0) or 0.0
    score = _number(failure_score, 0.0) or 0.0
    opposite_candle = "strong_bearish_candle" in reasons if direction == "BUY" else "strong_bullish_candle" in reasons
    di_flip = "di_flip_bearish" in reasons if direction == "BUY" else "di_flip_bullish" in reasons
    severe_count = sum((
        "strong_reclaim" in reasons,
        di_flip,
        opposite_candle,
        "low_continuation_pressure" in reasons,
    ))
    if structural_invalidation:
        return "EXIT", "structural_invalidation"
    if score >= 70.0:
        return "EXIT", f"confirmed_thesis_failure_{score:.0f}"
    if score >= 50.0 and severe_count >= 2:
        return "EXIT", "multi_evidence_thesis_failure:" + ",".join(sorted(reasons))
    if score >= 50.0 and roe > 0.0:
        return "PROTECT", "soft_thesis_warning_protect_positive_trade"
    return "HOLD", "thesis_failure_not_confirmed"


def range_reversal_should_exit(context: Dict[str, Any]) -> Tuple[bool, str]:
    """Capture range profit on a sweep or a stricter confirmed no-sweep reversal.

    Both paths require >=0.25% favorable underlying-price movement and a newly
    closed adverse candle. The no-sweep path additionally requires a rejection
    candle, a stronger institutional reversal score, and closed-candle MACD/TSI/RSI
    reversal confirmation. TREND_RIDE is always excluded.
    """
    ctx = context if isinstance(context, dict) else {}
    if str(ctx.get("profit_mode") or "").upper() != RANGE_MODE:
        return False, "not_range_scalp_mode"
    side = str(ctx.get("side") or "").upper()
    if side not in {"BUY", "SELL"}:
        return False, "invalid_side"
    move_pct = _number(ctx.get("favorable_move_pct"), 0.0) or 0.0
    score = _number(ctx.get("reversal_score"), 0.0) or 0.0
    if move_pct < 0.25:
        return False, "favorable_price_move_below_0_25_pct"
    if not bool(ctx.get("adverse_closed_candle")):
        return False, "no_adverse_closed_candle"
    tier = "0_50" if move_pct >= 0.50 else "0_25"
    if bool(ctx.get("adverse_liquidity_sweep")):
        if score < 6.0:
            return False, "reversal_evidence_below_threshold"
        return True, f"range_scalp_{tier}_price_move_sweep_profit_capture"
    if not bool(ctx.get("adverse_rejection_candle")):
        return False, "no_sweep_and_no_confirmed_rejection_candle"
    if score < 7.0:
        return False, "no_sweep_reversal_score_below_strict_threshold"
    if not bool(ctx.get("momentum_reversal_confirmed")):
        return False, "no_sweep_momentum_reversal_not_confirmed"
    return True, f"range_scalp_{tier}_price_move_confirmed_rejection_profit_capture"



def range_intrabar_reversal_should_exit(context: Dict[str, Any]) -> Tuple[bool, str, str]:
    """Capture only after favorable MFE, live rejection, retracement and joint momentum reversal.

    Stop proximity is informational and never bypasses reversal confirmation.
    TREND_RIDE is protected unless the entry itself was independently classified
    as LATE_ENTRY. RANGE_SCALP keeps its single-target 0.25/0.50/1.00% capture.
    """
    ctx = context if isinstance(context, dict) else {}
    mode = str(ctx.get("profit_mode") or STANDARD_MODE).upper()
    if mode not in {RANGE_MODE, TREND_MODE, STANDARD_MODE}:
        return False, "trend_or_unsupported_mode", ""

    entry_quality = str(ctx.get("entry_quality") or "").upper()
    late_entry = bool(ctx.get("late_entry", False))
    if mode == TREND_MODE:
        # Legacy callers may provide the explicit late_entry flag only. A
        # contradictory EARLY_ENTRY/HEALTHY_PULLBACK classification wins.
        if entry_quality in {"EARLY_ENTRY", "HEALTHY_PULLBACK"}:
            return False, "trend_entry_quality_protected", ""
        if entry_quality != "LATE_ENTRY" and not late_entry:
            return False, "trend_or_unsupported_mode", ""
        if entry_quality and entry_quality != "LATE_ENTRY":
            return False, "trend_entry_quality_protected", ""

    side = str(ctx.get("side") or "").upper()
    if side not in {"BUY", "SELL"}:
        return False, "invalid_side", ""

    mfe = _number(ctx.get("favorable_excursion_pct"), 0.0) or 0.0
    if mfe < 0.25:
        return False, "favorable_excursion_below_0_25_pct", ""
    current_favorable = _number(ctx.get("current_favorable_pct"), 0.0) or 0.0
    if current_favorable <= 0.0:
        return False, "no_positive_live_profit_to_capture", ""
    if not bool(ctx.get("live_retracement_confirmed")):
        return False, "no_live_intrabar_retracement", ""

    # A wick rejection or a sweep-and-reclaim is required. Neither MACD/TSI
    # nor a counter candle may independently trigger a close.
    has_live_rejection = bool(ctx.get("live_rejection_confirmed"))
    if not has_live_rejection:
        return False, "no_live_sweep_or_rejection", ""
    if not bool(ctx.get("momentum_reversal_confirmed")):
        return False, "live_rejection_momentum_not_confirmed", ""

    score = _number(ctx.get("reversal_score"), 0.0) or 0.0
    required_score = 6.0 if bool(ctx.get("live_liquidity_sweep")) else 7.0
    if score < required_score:
        return False, "live_reversal_score_below_threshold", ""

    if mode == RANGE_MODE or mode == TREND_MODE:
        tier = "1.00%" if mfe >= 1.0 else "0.50%" if mfe >= 0.5 else "0.25%"
    else:
        tier = "2.00%" if mfe >= 2.0 else "1.00%" if mfe >= 1.0 else "0.50%" if mfe >= 0.5 else "0.25%"
    prefix = "late_entry_profit_lock" if mode == TREND_MODE else "intrabar"
    return True, f"{prefix}_{tier.replace('.', '_').replace('%', '')}_confirmed_reversal_capture", tier


def adaptive_profit_lock_plan(context: Dict[str, Any]) -> Tuple[float, str, float]:
    """Return a monotonic synthetic profit-stop candidate for the existing Board.

    This is deliberately not a close engine and never touches exchange orders.
    It protects a portion of already-observed MFE only when the entry/regime and
    independent retracement/reversal evidence justify it. RANGE_SCALP is excluded:
    its verified single target remains the sole routine range exit.
    """
    ctx = context if isinstance(context, dict) else {}
    direction = str(ctx.get("side") or "").upper()
    mode = str(ctx.get("profit_mode") or STANDARD_MODE).upper()
    if direction not in {"BUY", "SELL"} or mode == RANGE_MODE:
        return 0.0, "profit_lock_not_applicable", 0.0

    snapshot = ctx.get("adaptive_management")
    if not isinstance(snapshot, dict) or not bool(snapshot.get("valid")):
        return 0.0, "adaptive_snapshot_unavailable", 0.0

    entry = _number(ctx.get("entry"), 0.0) or 0.0
    current = _number(ctx.get("current_price"), 0.0) or 0.0
    current_sl = _number(ctx.get("synthetic_sl"), 0.0) or 0.0
    if entry <= 0 or current <= 0:
        return 0.0, "profit_lock_price_unavailable", 0.0

    regime = str(snapshot.get("market_regime") or ctx.get("market_regime") or "UNKNOWN").upper()
    quality = str(snapshot.get("entry_quality") or ctx.get("entry_quality") or "UNKNOWN").upper()
    mfe = _number(snapshot.get("favorable_excursion_pct"), 0.0) or 0.0
    current_favorable = _number(snapshot.get("current_favorable_pct"), 0.0) or 0.0
    retraced = bool(snapshot.get("retracement_confirmed"))
    rejection = bool(snapshot.get("rejection_confirmed"))
    momentum = bool(snapshot.get("momentum_reversal_confirmed"))
    structure_break = bool(snapshot.get("structure_break") or snapshot.get("closed_structure_break"))
    stop_warning = bool(snapshot.get("stop_risk_warning"))
    reversal_confirmed = bool(snapshot.get("reversal_confirmed"))
    reversal_score = _number(snapshot.get("reversal_score"), 0.0) or 0.0

    if mfe <= 0 or current_favorable <= 0:
        return 0.0, "no_open_profit_to_lock", 0.0

    # Early entries and healthy pullbacks must be allowed to breathe in a
    # proven trend. They are protected only after a real structural break or
    # the complete adaptive reversal evidence has formed.
    protected_entry = quality in {"EARLY_ENTRY", "HEALTHY_PULLBACK"}
    strict_reversal = bool(
        reversal_confirmed or (structure_break and retraced)
        or (retraced and rejection and momentum and reversal_score >= 5.5)
    )

    if quality == "LATE_ENTRY":
        eligible = (
            mfe >= 0.25 and current_favorable >= 0.10
            and (stop_warning or strict_reversal)
        )
        floor_fraction, minimum_floor, label = 0.50, 0.05, "late_entry_profit_lock"
    elif regime == "TREND":
        eligible = (
            mfe >= 1.00 and current_favorable >= 0.25
            and strict_reversal
        )
        floor_fraction, minimum_floor, label = 0.45, 0.15, "trend_reversal_profit_lock"
    elif regime == "TRANSITION":
        eligible = (
            mfe >= 0.50 and current_favorable >= 0.15
            and retraced and (strict_reversal or (rejection and momentum and reversal_score >= 4.0))
        )
        floor_fraction, minimum_floor, label = 0.35, 0.08, "transition_profit_lock"
    else:
        eligible = (
            mfe >= 0.50 and current_favorable >= 0.15
            and strict_reversal
        )
        floor_fraction, minimum_floor, label = 0.35, 0.08, "confirmed_weakening_profit_lock"

    if protected_entry and regime == "TREND" and not strict_reversal:
        eligible = False
    if not eligible:
        return 0.0, "profit_lock_evidence_not_confirmed", 0.0

    # Keep a buffer below the current mark so the new synthetic stop does not
    # immediately trigger because of quote noise or the same candle's retrace.
    market_buffer_pct = max(0.03, current_favorable * 0.15)
    maximum_floor = current_favorable - market_buffer_pct
    floor_pct = min(mfe * floor_fraction, maximum_floor)
    if floor_pct < minimum_floor:
        return 0.0, "profit_lock_floor_too_close_to_market", 0.0

    candidate = entry * (1.0 + floor_pct / 100.0) if direction == "BUY" else entry * (1.0 - floor_pct / 100.0)
    # A profit stop must remain on the profitable side of entry and behind the
    # current mark; never loosen the existing synthetic protection.
    if direction == "BUY":
        if candidate <= entry or candidate >= current:
            return 0.0, "profit_lock_candidate_invalid_for_buy", 0.0
        if current_sl > 0 and candidate <= current_sl + entry * 0.0005:
            return 0.0, "existing_buy_stop_already_tighter", 0.0
    else:
        if candidate >= entry or candidate <= current:
            return 0.0, "profit_lock_candidate_invalid_for_sell", 0.0
        if current_sl > 0 and candidate >= current_sl - entry * 0.0005:
            return 0.0, "existing_sell_stop_already_tighter", 0.0

    return round(candidate, 12), label, round(floor_pct, 5)


def estimate_range_execution_costs(
    *, taker_fee_pct: float, spread_pct: float,
    slippage_pct: float, funding_pct: float,
) -> Dict[str, float]:
    """Estimate conservative round-trip cost in underlying-price percentage.

    The taker fee is the per-side fee; opening and closing are both charged.
    Spread is the full quoted spread and slippage is an additional adverse-fill
    allowance. Funding is absolute and assumes one settlement.
    """
    values = {
        "taker_fee_pct": _number(taker_fee_pct),
        "spread_pct": _number(spread_pct),
        "slippage_pct": _number(slippage_pct),
        "funding_pct": _number(funding_pct),
    }
    if any(value is None or value < 0 for value in values.values()):
        return {"status": "INCOMPLETE"}
    total = 2.0 * values["taker_fee_pct"] + values["spread_pct"] + values["slippage_pct"] + values["funding_pct"]
    return {
        "status": "VALID",
        **{key: round(value, 6) for key, value in values.items()},
        "round_trip_cost_pct": round(total, 6),
        "funding_settlements_assumed": 1.0,
    }


def adaptive_range_target_price(side: str, entry_price: float, atr: float,
                                swing_levels: Iterable[float] = (),
                                min_atr: float = 0.55, max_atr: float = 2.50,
                                pool_buffer_atr: float = 0.10) -> Tuple[float, str]:
    """Choose a range target from the nearest opposing swing-liquidity pool.

    Only levels beyond entry are considered. A target is placed just before the
    pool; if no credible nearby pool exists, use a conservative ATR fallback.
    This is a price target planner only; it never submits or modifies orders.
    """
    direction = str(side or "").upper()
    entry = _number(entry_price, 0.0) or 0.0
    volatility = _number(atr, 0.0) or 0.0
    if direction not in {"BUY", "SELL"} or entry <= 0 or volatility <= 0:
        return 0.0, "adaptive_target_insufficient_data"
    levels = []
    for raw in swing_levels or ():
        level = _number(raw)
        if level is None or level <= 0:
            continue
        distance = (level - entry) if direction == "BUY" else (entry - level)
        if min_atr * volatility <= distance <= max_atr * volatility:
            levels.append((distance, level))
    if levels:
        distance, level = min(levels, key=lambda item: item[0])
        buffer = min(pool_buffer_atr * volatility, distance * 0.20)
        target = level - buffer if direction == "BUY" else level + buffer
        if (direction == "BUY" and target > entry) or (direction == "SELL" and target < entry):
            return round(target, 12), "nearest_opposing_swing_liquidity_pool"
    fallback_distance = 1.10 * volatility
    target = entry + fallback_distance if direction == "BUY" else entry - fallback_distance
    return round(target, 12), "atr_fallback_no_credible_nearby_liquidity"


def price_only_management_decision(context: Dict[str, Any], *, now_ts: Optional[float] = None) -> Dict[str, Any]:
    """Evaluate persisted price levels when indicator data is unavailable.

    This is a conservative fallback, not a second strategy engine: it can only
    trigger already-approved synthetic protection, TP1/TP2, or a previously
    cost-validated single-exit scalp target. It never recalculates targets,
    changes position size, or submits exchange orders.
    """
    ctx = context if isinstance(context, dict) else {}
    hold = {"action": "HOLD", "reason": "price_only_no_action", "params": {}}
    side = str(ctx.get("side") or "").strip().upper()
    current = _number(ctx.get("current_price"), 0.0) or 0.0
    entry = _number(ctx.get("entry"), 0.0) or 0.0
    remaining = _number(ctx.get("remaining_qty"), 0.0) or 0.0
    initial = _number(ctx.get("initial_qty"), 0.0) or 0.0
    if side not in {"BUY", "SELL"} or current <= 0 or entry <= 0 or remaining <= 0:
        return {**hold, "reason": "price_only_invalid_position_or_price"}
    if (bool(ctx.get("execution_unresolved")) or bool(ctx.get("close_reconciliation_required"))
            or bool(ctx.get("recovery_hold"))):
        return {**hold, "reason": "price_only_execution_or_recovery_unresolved"}

    native_sl = (
        _number(ctx.get("native_sl_original_price"))
        or _number(ctx.get("native_sl"))
        or _number(ctx.get("sl"))
        or 0.0
    )
    tolerance = max(entry * 1e-8, 1e-12)
    protected_levels = []
    synthetic_sl = _number(ctx.get("synthetic_sl"), 0.0) or 0.0
    trail_stop = _number(ctx.get("trail_stop"), 0.0) or 0.0

    # Only monitor internal stops that materially improve the original exchange
    # stop. The native stop itself remains the exchange's responsibility.
    if synthetic_sl > 0 and (
        native_sl <= 0
        or (side == "BUY" and synthetic_sl > native_sl + tolerance)
        or (side == "SELL" and synthetic_sl < native_sl - tolerance)
    ):
        protected_levels.append(("SYNTHETIC_STOP", synthetic_sl))
    if bool(ctx.get("trail_active")) and trail_stop > 0 and (
        native_sl <= 0
        or (side == "BUY" and trail_stop > native_sl + tolerance)
        or (side == "SELL" and trail_stop < native_sl - tolerance)
    ):
        protected_levels.append(("TRAILING_STOP", trail_stop))

    if protected_levels:
        active_stop = (
            max(level for _, level in protected_levels)
            if side == "BUY" else min(level for _, level in protected_levels)
        )
        stop_hit = current <= active_stop if side == "BUY" else current >= active_stop
        if stop_hit:
            labels = {name for name, level in protected_levels if abs(level-active_stop) <= tolerance}
            stop_name = "TRAILING_STOP" if "TRAILING_STOP" in labels else "SYNTHETIC_STOP"
            reason = ("price_only_trailing_protection_triggered"
                      if stop_name == "TRAILING_STOP"
                      else "price_only_synthetic_protection_triggered")
            return {
                "action": "FULL_CLOSE", "reason": reason,
                "params": {"close_reason": stop_name, "protection_price": active_stop,
                           "protection_scope": "INTERNAL_SYNTHETIC_ONLY",
                           "native_sl_unchanged": True},
            }

    # RANGE_SCALP single-exit target is usable here only when its saved execution
    # cost snapshot is still valid and the price move remains net-positive.
    if bool(ctx.get("scalp_single_exit_enabled")):
        target = _number(ctx.get("scalp_target_price"), 0.0) or 0.0
        target_valid = str(ctx.get("scalp_target_status") or "").upper() == "VALID"
        costs_valid = str(ctx.get("scalp_target_cost_status") or "").upper() == "VALID"
        cost_updated = _number(ctx.get("scalp_target_cost_updated_at"), 0.0) or 0.0
        now = float(now_ts) if now_ts is not None else __import__("time").time()
        cost_age = now - cost_updated if cost_updated > 0 else float("inf")
        cost_pct = _number(ctx.get("scalp_target_estimated_cost_pct"))
        gross_pct = ((current-entry)/entry*100.0 if side == "BUY"
                     else (entry-current)/entry*100.0)
        net_pct = gross_pct - cost_pct if cost_pct is not None else float("-inf")
        if (target_valid and costs_valid and target > 0 and 0 <= cost_age <= 21600
                and cost_pct is not None and cost_pct >= 0 and net_pct >= 0.05
                and target_reached(side, current, target)):
            return {
                "action": "FULL_CLOSE", "reason": "price_only_range_scalp_target",
                "params": {"close_reason": "RANGE_SCALP_TARGET", "target_price": target,
                           "qty_to_close": remaining, "net_profit_pct": net_pct},
            }

    if not bool(ctx.get("tp1_hit")) and not bool(ctx.get("tp2_hit")) and initial > 0:
        tp1 = _number(ctx.get("tp1_price"), 0.0) or _number(ctx.get("synthetic_tp1"), 0.0) or 0.0
        target_remaining = initial * 0.5
        quantity_to_close = max(0.0, remaining - target_remaining)
        quantity_tolerance = max(initial * 0.002, 1e-10)
        if (tp1 > 0 and target_reached(side, current, tp1)
                and quantity_to_close > quantity_tolerance):
            return {
                "action": "PARTIAL_CLOSE", "reason": "price_only_tp1_target_reached",
                "params": {"ratio": min(1.0, quantity_to_close / remaining),
                           "target_remaining_qty": target_remaining,
                           "close_reason": "TP1", "target_price": tp1},
            }

    if bool(ctx.get("tp1_hit")) and not bool(ctx.get("tp2_hit")):
        tp2 = _number(ctx.get("tp2_price"), 0.0) or 0.0
        if tp2 > 0 and target_reached(side, current, tp2):
            return {
                "action": "FULL_CLOSE", "reason": "price_only_tp2_target_reached",
                "params": {"close_reason": "TP2", "target_price": tp2,
                           "qty_to_close": remaining},
            }
    return hold
