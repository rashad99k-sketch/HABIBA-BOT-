"""Contract-aware risk-first sizing for BingX linear USDT perpetuals.

20x is fixed. 40% of current Futures wallet equity is the uniform maximum margin allocation.
Quantity is constrained by an evidence-selected 5/6/7% allocated-margin risk budget.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any


# Margin allocation is a ceiling, never a target that overrides stop risk.
TRADE_ALLOCATION_PCT = 0.40
STRONG_TRADE_ALLOCATION_PCT = 0.40
# Fixed leverage and allocated-margin stop-risk policy.
POLICY_LEVERAGE = 20
TARGET_ACCOUNT_RISK_PCT = 5.00
MAX_ACCOUNT_RISK_PCT = 7.00
ALLOWED_RISK_TIERS = (5.0, 6.0, 7.0)

STRONG_CLASSIFICATIONS = {
    "SNIPER",
    "INSTITUTIONAL_SNIPER",
    "STRONG",
    "HIGH_CONFIDENCE",
}


def _finite_positive(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be finite and > 0")
    return number



@dataclass(frozen=True)
class StopRiskMetrics:
    """One canonical calculation of loss-at-structural-stop risk."""
    entry_price: float
    stop_price: float
    quantity: float
    contract_size: float
    stop_distance: float
    execution_buffer: float
    effective_stop_distance: float
    estimated_loss_usdt: float
    risk_basis_usdt: float
    risk_pct: float


def calculate_stop_risk(
    *,
    side: str,
    entry_price: float,
    stop_price: float,
    quantity: float,
    contract_size: float,
    risk_basis_usdt: float,
    stop_execution_buffer_pct: float = 0.05,
    validate_geometry: bool = True,
) -> StopRiskMetrics:
    """Calculate stop risk once, with identical units and one execution buffer."""
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    entry = _finite_positive(entry_price, "entry_price")
    stop = _finite_positive(stop_price, "stop_price")
    qty = _finite_positive(quantity, "quantity")
    contracts = _finite_positive(contract_size, "contract_size")
    basis = _finite_positive(risk_basis_usdt, "risk_basis_usdt")
    if validate_geometry:
        if direction == "BUY" and stop >= entry:
            raise ValueError("BUY structural stop must be below entry")
        if direction == "SELL" and stop <= entry:
            raise ValueError("SELL structural stop must be above entry")
    try:
        buffer_pct = float(stop_execution_buffer_pct)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("stop_execution_buffer_pct must be numeric") from exc
    if not isfinite(buffer_pct) or not (0.0 <= buffer_pct <= 0.5):
        raise ValueError("stop_execution_buffer_pct must be between 0 and 0.5")
    stop_distance = abs(entry - stop)
    execution_buffer = entry * buffer_pct / 100.0
    effective_distance = stop_distance + execution_buffer
    estimated_loss = qty * contracts * effective_distance
    risk_pct = estimated_loss / basis * 100.0
    if not all(isfinite(x) and x >= 0 for x in (
        stop_distance, execution_buffer, effective_distance, estimated_loss, risk_pct
    )):
        raise ValueError("stop-risk calculation produced a non-finite value")
    return StopRiskMetrics(
        entry_price=entry, stop_price=stop, quantity=qty, contract_size=contracts,
        stop_distance=stop_distance, execution_buffer=execution_buffer,
        effective_stop_distance=effective_distance, estimated_loss_usdt=estimated_loss,
        risk_basis_usdt=basis, risk_pct=risk_pct,
    )


def select_conservative_execution_prices(
    *,
    side: str,
    reference_price: float,
    simulated_vwap: float,
    worst_consumed_price: float,
) -> tuple[float, float]:
    """Return (risk-entry price, margin-entry price) from the consumed book."""
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    reference = _finite_positive(reference_price, "reference_price")
    average = _finite_positive(simulated_vwap, "simulated_vwap")
    worst = _finite_positive(worst_consumed_price, "worst_consumed_price")
    # Adverse entry moves away from the unchanged structural stop.
    risk_entry = max(reference, worst) if direction == "BUY" else min(reference, worst)
    # Margin is conservatively checked against the highest relevant price.
    margin_entry = max(reference, average, worst)
    return risk_entry, margin_entry


def allocation_for_classification(classification: str) -> tuple[float, str]:
    """Return a uniform 40% margin ceiling for every setup classification."""
    return TRADE_ALLOCATION_PCT, "UNIFORM_40_PERCENT_MARGIN"



def validate_trade_geometry(*, side: str, entry_price: float, stop_price: float,
                            tp1_price: float, tp2_price: float) -> None:
    """Fail closed when SL/TP levels are inverted for the requested direction."""
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    values = (entry_price, stop_price, tp1_price, tp2_price)
    try:
        entry, stop, tp1, tp2 = (float(value) for value in values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("entry/SL/TP prices must be numeric") from exc
    if not all(isfinite(value) and value > 0 for value in (entry, stop, tp1, tp2)):
        raise ValueError("entry/SL/TP prices must be finite and positive")
    if direction == "BUY" and not (stop < entry < tp1 < tp2):
        raise ValueError("BUY geometry requires SL < Entry < TP1 < TP2")
    if direction == "SELL" and not (tp2 < tp1 < entry < stop):
        raise ValueError("SELL geometry requires TP2 < TP1 < Entry < SL")

def effective_sizing_classification(requested: str, *, strong_tier_authorized: bool) -> str:
    """Keep strong-setup authorization separate; margin allocation remains uniformly 40%."""
    label = str(requested or "TREND").strip().upper()
    if label in STRONG_CLASSIFICATIONS and not strong_tier_authorized:
        return "TREND"
    return label


@dataclass(frozen=True)
class PositionSize:
    classification: str
    allocation_reason: str
    allocation_pct: float
    available_balance: float
    target_margin: float
    target_notional: float
    estimated_loss_at_stop: float
    stop_distance: float
    execution_buffer: float
    risk_limited_notional: float
    final_notional: float
    margin_required: float
    quantity: float
    contract_size: float
    estimated_risk_pct: float
    # Which limit set the final size, and how much of the margin target was reached.
    binding_constraint: str = "ALLOCATION"
    margin_achieved_ratio: float = 1.0
    risk_budget_usdt: float = 0.0
    risk_pct_of_balance: float = 0.0
    risk_balance_usdt: float = 0.0
    selected_risk_pct: float = TARGET_ACCOUNT_RISK_PCT
    risk_tier: str = "RISK_5"
    risk_tier_reason: str = "direct_call_default"


@dataclass(frozen=True)
class RiskTierDecision:
    """Evidence-backed stop-risk tier, measured against allocated-margin cap."""
    selected_risk_pct: float
    tier: str
    reason: str
    evidence: tuple[str, ...] = ()


def select_risk_tier(context: Any) -> RiskTierDecision:
    """Select 5/6/7% from trusted closed-candle evidence; default is 5%.

    Higher tiers require the exact momentum decision and EMA alignment calculated
    inside the validated entry path. Caller labels, booleans or scores cannot
    authorize higher risk by themselves.
    """
    default = RiskTierDecision(5.0, "RISK_5", "standard_or_incomplete_quality_evidence", ())
    if not isinstance(context, dict):
        return default

    side = str(context.get("side") or "").strip().upper()
    if side not in {"BUY", "SELL"}:
        return default
    expected = "BULLISH" if side == "BUY" else "BEARISH"
    structure = context.get("market_structure") if isinstance(context.get("market_structure"), dict) else {}
    structure_ok = structure.get("confirmed") is True and str(structure.get("direction") or "").upper() == expected

    ob = context.get("order_block") if isinstance(context.get("order_block"), dict) else {}
    fvg = context.get("fvg") if isinstance(context.get("fvg"), dict) else {}
    try:
        ob_strength = float(ob.get("strength", 0) or 0)
        ob_distance = float(ob.get("distance_atr", 999) if ob.get("distance_atr") is not None else 999)
        ob_state = str(ob.get("status") or context.get("order_block_state") or "UNKNOWN").upper()
        ob_ok = (isfinite(ob_strength) and isfinite(ob_distance) and ob_strength >= 5
                 and 0 <= ob_distance <= 1.5 and ob_state not in {"INVALIDATED", "MITIGATED", "UNKNOWN"})
    except (TypeError, ValueError, OverflowError):
        ob_ok = False
    try:
        fvg_size = float(fvg.get("size_atr", 0) or 0)
        fvg_ok = (isfinite(fvg_size) and fvg_size >= 0.08
                  and str(fvg.get("direction") or "").upper() == expected
                  and str(fvg.get("status") or "").upper() in {"UNFILLED", "PARTIALLY_FILLED"})
    except (TypeError, ValueError, OverflowError):
        fvg_ok = False
    zone_ok = ob_ok or fvg_ok
    closed_ok = str(context.get("data_quality") or "").upper() == "VALID_CLOSED_CANDLES"
    volume_ok = context.get("volume_confirmed") is True
    liquidity = context.get("liquidity") if isinstance(context.get("liquidity"), dict) else {}
    try:
        liquidity_confidence = float(liquidity.get("confidence", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        liquidity_confidence = 0.0
    liquidity_ok = (isfinite(liquidity_confidence) and liquidity_confidence >= 55
                    and str(liquidity.get("direction") or "").upper() == expected)
    evidence = [str(x).lower() for x in (context.get("evidence") or [])]
    pullback_type = str(context.get("pullback_type") or "").lower()
    retest_ok = (any(token in pullback_type for token in ("retest", "pullback", "micro_pullback"))
                 or any(any(token in item for token in ("retest", "pullback", "micro_pullback")) for item in evidence))
    try:
        score = float(context.get("score", 0) or 0)
        entry_confidence = float(context.get("entry_behavior_confidence", 0) or 0)
        golden_score = float((context.get("golden_zone") or {}).get("score", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        score, entry_confidence, golden_score = 0.0, 0.0, 0.0
    golden = context.get("golden_zone") if isinstance(context.get("golden_zone"), dict) else {}
    momentum = context.get("momentum_decision") if isinstance(context.get("momentum_decision"), dict) else {}
    momentum_state = str(momentum.get("expansion_state") or momentum.get("status") or "").upper()
    momentum_ok = (momentum.get("data_quality") == "VALID_CLOSED_CANDLES"
                   and str(momentum.get("side") or "").upper() == side
                   and momentum_state in {"EARLY_EXPANSION", "CONFIRMED_EXPANSION"}
                   and momentum.get("opposing") is False)
    ema = context.get("ema_alignment")
    ema_ok = (isinstance(ema, dict) and ema.get("aligned") is True
              and str(ema.get("direction") or "").upper() == expected
              and str(ema.get("source") or "").upper() == "TRUSTED_CLOSED_CANDLE_CALCULATION")
    non_extended = context.get("price_extended") is not True and momentum_state != "EXTENDED_WAIT_RETEST"

    six_percent_quality = all((closed_ok, structure_ok, zone_ok, volume_ok, liquidity_ok, retest_ok,
        momentum_ok, ema_ok, non_extended, isfinite(score), score >= 80.0))
    selected = 5.0
    reasons = ["standard_5pct_default_or_incomplete_quality"]
    if six_percent_quality:
        selected = 6.0
        reasons = ["closed_candles", "confirmed_directional_structure", "qualified_causal_zone",
            "volume_confirmed", "liquidity_aligned", "retest_confirmed", "trusted_momentum_expansion",
            "trusted_ema20_ema50_alignment", "non_extended_entry", "quality_score>=80"]

    seven_percent_exceptional = all((six_percent_quality,
        str(golden.get("state") or "").upper() == "GOLDEN_CONFLUENCE",
        isfinite(golden_score) and golden_score >= 80.0,
        isfinite(liquidity_confidence) and liquidity_confidence >= 70.0,
        isfinite(entry_confidence) and entry_confidence >= 80.0,
        momentum_state == "CONFIRMED_EXPANSION",
        context.get("volume_expansion_confirmed") is True))
    if seven_percent_exceptional:
        selected = 7.0
        reasons.extend(["golden_confluence>=80", "high_liquidity_confidence>=70",
            "entry_behavior_confidence>=80", "confirmed_momentum_expansion", "exceptional_volume_expansion"])

    return RiskTierDecision(selected, f"RISK_{int(selected)}", ",".join(reasons), tuple(reasons))

def calculate_position_size(
    *, classification: str, available_balance: float, entry_price: float,
    stop_price: float, side: str, leverage: int = 20,
    contract_size: float = 1.0, stop_execution_buffer_pct: float = 0.05,
    risk_balance_usdt: float | None = None,
    risk_on_allocated_margin: bool = False,
    target_risk_pct: float = TARGET_ACCOUNT_RISK_PCT,
    max_risk_pct: float = MAX_ACCOUNT_RISK_PCT,
    risk_tier: str = "RISK_5",
    risk_tier_reason: str = "direct_call_default",
) -> PositionSize:
    """Risk-first sizing for linear USDT perpetuals.

    40% of current wallet equity is a hard margin ceiling. Quantity is sized so
    estimated loss at the unchanged structural stop (including execution buffer) is
    target_risk_pct of allocated margin and can never exceed max_risk_pct.
    """
    balance = _finite_positive(available_balance, "available_balance")
    entry = _finite_positive(entry_price, "entry_price")
    stop = _finite_positive(stop_price, "stop_price")
    contracts = _finite_positive(contract_size, "contract_size")
    allocation_pct, allocation_reason = allocation_for_classification(classification)
    target_margin = balance * allocation_pct
    # Risk is always measured against the allocated margin, never total equity
    # or free margin. Keep the legacy flag accepted for caller compatibility.
    risk_balance = target_margin
    if risk_on_allocated_margin is False and risk_balance_usdt is not None:
        supplied_risk_basis = _finite_positive(risk_balance_usdt, "risk_balance_usdt")
        if supplied_risk_basis < target_margin:
            risk_balance = supplied_risk_basis
    try:
        lev_value = float(leverage)
        target_risk = float(target_risk_pct)
        max_risk = float(max_risk_pct)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid leverage or risk policy") from exc
    if not isfinite(lev_value) or lev_value != float(POLICY_LEVERAGE):
        raise ValueError("GGP policy requires exactly 20x leverage")
    if not (isfinite(target_risk) and target_risk in ALLOWED_RISK_TIERS):
        raise ValueError("target_risk_pct must be exactly 5, 6, or 7")
    if not (isfinite(max_risk) and target_risk <= max_risk <= MAX_ACCOUNT_RISK_PCT):
        raise ValueError("max_risk_pct must be >= target risk and <= 7.0")
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    if direction == "BUY" and stop >= entry:
        raise ValueError("BUY structural stop must be below entry")
    if direction == "SELL" and stop <= entry:
        raise ValueError("SELL structural stop must be above entry")
    buffer_pct = float(stop_execution_buffer_pct)
    if not isfinite(buffer_pct) or not (0.0 <= buffer_pct <= 0.5):
        raise ValueError("stop_execution_buffer_pct must be between 0 and 0.5")

    if risk_on_allocated_margin:
        risk_balance = target_margin
    target_notional = target_margin * POLICY_LEVERAGE
    stop_distance = abs(entry - stop)
    execution_buffer = entry * (buffer_pct / 100.0)
    effective_stop_distance = stop_distance + execution_buffer
    loss_per_notional = effective_stop_distance / entry
    if not isfinite(loss_per_notional) or loss_per_notional <= 0:
        raise ValueError("invalid stop-risk geometry")

    risk_budget = risk_balance * target_risk / 100.0
    hard_risk_cap = risk_balance * max_risk / 100.0
    risk_limited_notional = risk_budget / loss_per_notional
    final_notional = min(target_notional, risk_limited_notional)
    if final_notional <= 0 or not isfinite(final_notional):
        raise ValueError("risk-limited notional is invalid")
    quantity = final_notional / (entry * contracts)
    risk_metrics = calculate_stop_risk(
        side=direction, entry_price=entry, stop_price=stop, quantity=quantity,
        contract_size=contracts, risk_basis_usdt=risk_balance,
        stop_execution_buffer_pct=buffer_pct,
    )
    estimated_loss = risk_metrics.estimated_loss_usdt
    risk_pct_balance = risk_metrics.risk_pct
    if risk_pct_balance > max_risk + 1e-8 or estimated_loss > hard_risk_cap + 1e-8:
        raise ValueError("calculated position exceeds allocated-margin risk cap")
    margin_required = final_notional / POLICY_LEVERAGE
    achieved = margin_required / target_margin if target_margin > 0 else 0.0
    binding = "RISK_CAP" if risk_limited_notional < target_notional else "MARGIN_ALLOCATION"
    if quantity <= 0 or not isfinite(quantity):
        raise ValueError("calculated quantity is invalid")

    return PositionSize(
        classification=str(classification or "UNKNOWN"), allocation_reason=allocation_reason,
        allocation_pct=allocation_pct, available_balance=balance,
        target_margin=target_margin, target_notional=target_notional,
        estimated_loss_at_stop=estimated_loss, stop_distance=stop_distance,
        execution_buffer=execution_buffer, risk_limited_notional=risk_limited_notional,
        final_notional=final_notional, margin_required=margin_required,
        quantity=quantity, contract_size=contracts,
        estimated_risk_pct=risk_pct_balance, binding_constraint=binding,
        margin_achieved_ratio=achieved, risk_budget_usdt=risk_budget,
        risk_pct_of_balance=risk_pct_balance, risk_balance_usdt=risk_balance,
        selected_risk_pct=target_risk, risk_tier=str(risk_tier or f"RISK_{int(target_risk)}"),
        risk_tier_reason=str(risk_tier_reason or "unspecified"),
    )




@dataclass(frozen=True)
class ConservativeExecutionSize:
    """Risk and margin cap calculated from the adverse consumed order-book price."""
    sizing: PositionSize
    risk_entry_price: float
    margin_entry_price: float
    max_quantity: float
    required_margin: float
    risk_metrics: StopRiskMetrics


def size_for_conservative_execution(
    *,
    classification: str,
    available_balance: float,
    current_quantity: float,
    reference_price: float,
    simulated_vwap: float,
    worst_consumed_price: float,
    stop_price: float,
    side: str,
    leverage: int,
    contract_size: float,
    stop_execution_buffer_pct: float,
    target_risk_pct: float,
    max_risk_pct: float,
    risk_tier: str,
    risk_tier_reason: str,
) -> ConservativeExecutionSize:
    """Never increase the approved quantity; re-cap it for adverse entry and margin."""
    current_qty = _finite_positive(current_quantity, "current_quantity")
    risk_entry, margin_entry = select_conservative_execution_prices(
        side=side, reference_price=reference_price, simulated_vwap=simulated_vwap,
        worst_consumed_price=worst_consumed_price,
    )
    conservative_sizing = calculate_position_size(
        classification=classification, available_balance=available_balance,
        entry_price=risk_entry, stop_price=stop_price, side=side, leverage=leverage,
        contract_size=contract_size, stop_execution_buffer_pct=stop_execution_buffer_pct,
        risk_on_allocated_margin=True, target_risk_pct=target_risk_pct,
        max_risk_pct=max_risk_pct, risk_tier=risk_tier,
        risk_tier_reason=risk_tier_reason,
    )
    margin_quantity_limit = (
        conservative_sizing.target_margin * float(leverage)
        / (margin_entry * float(contract_size))
    )
    max_quantity = min(current_qty, conservative_sizing.quantity, margin_quantity_limit)
    max_quantity = _finite_positive(max_quantity, "conservative_max_quantity")
    risk_metrics = calculate_stop_risk(
        side=side, entry_price=risk_entry, stop_price=stop_price, quantity=max_quantity,
        contract_size=contract_size,
        risk_basis_usdt=conservative_sizing.risk_balance_usdt,
        stop_execution_buffer_pct=stop_execution_buffer_pct,
    )
    required_margin = max_quantity * float(contract_size) * margin_entry / float(leverage)
    if risk_metrics.risk_pct > float(target_risk_pct) + 1e-8:
        raise ValueError(
            f"conservative pre-trade stop risk {risk_metrics.risk_pct:.6f}% exceeds "
            f"selected cap {float(target_risk_pct):.6f}%"
        )
    if required_margin > conservative_sizing.target_margin * 1.000001:
        raise ValueError("conservative pre-trade margin exceeds allocated-margin cap")
    return ConservativeExecutionSize(
        sizing=conservative_sizing, risk_entry_price=risk_entry,
        margin_entry_price=margin_entry, max_quantity=max_quantity,
        required_margin=required_margin, risk_metrics=risk_metrics,
    )


@dataclass(frozen=True)
class ExecutionSizeCheck:
    """Auditable re-check of a rounded quantity at the live submission price."""
    quantity: float
    price: float
    contract_size: float
    leverage: int
    required_margin: float
    estimated_stop_loss: float
    margin_cap_usdt: float
    estimated_risk_pct: float = 0.0


def validate_execution_size(
    *,
    side: str,
    quantity: float,
    price: float,
    contract_size: float,
    stop_price: float,
    leverage: int,
    margin_cap_usdt: float,
    stop_execution_buffer_pct: float = 0.05,
    sizing_balance_usdt: float | None = None,
    max_risk_pct: float = MAX_ACCOUNT_RISK_PCT,
) -> ExecutionSizeCheck:
    """Fail closed if the exchange-rounded order exceeds its approved limits.

    This re-check verifies exchange-rounded margin, stop direction, contract
    size, leverage, and the absolute allocated-margin stop-risk ceiling.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    qty = _finite_positive(quantity, "quantity")
    live_price = _finite_positive(price, "price")
    contracts = _finite_positive(contract_size, "contract_size")
    stop = _finite_positive(stop_price, "stop_price")
    margin_cap = _finite_positive(margin_cap_usdt, "margin_cap_usdt")
    try:
        lev_value = float(leverage)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"execution requires exactly {POLICY_LEVERAGE}x leverage") from exc
    if not isfinite(lev_value) or lev_value != float(POLICY_LEVERAGE):
        raise ValueError(f"execution requires exactly {POLICY_LEVERAGE}x leverage")
    lev = POLICY_LEVERAGE
    if direction == "BUY" and stop >= live_price:
        raise ValueError("BUY structural stop must be below live price")
    if direction == "SELL" and stop <= live_price:
        raise ValueError("SELL structural stop must be above live price")
    buffer_pct = float(stop_execution_buffer_pct)
    if not isfinite(buffer_pct) or not (0.0 <= buffer_pct <= 0.5):
        raise ValueError("stop_execution_buffer_pct must be between 0 and 0.5")

    required_margin = qty * contracts * live_price / lev
    risk_metrics = calculate_stop_risk(
        side=direction, entry_price=live_price, stop_price=stop, quantity=qty,
        contract_size=contracts,
        risk_basis_usdt=(sizing_balance_usdt if sizing_balance_usdt is not None else margin_cap),
        stop_execution_buffer_pct=buffer_pct,
    )
    estimated_stop_loss = risk_metrics.estimated_loss_usdt
    tolerance = 1.000001
    if required_margin > margin_cap * tolerance:
        raise ValueError(
            f"execution margin {required_margin:.8f} exceeds approved cap {margin_cap:.8f} USDT"
        )
    risk_pct = 0.0
    if sizing_balance_usdt is not None:
        risk_balance = _finite_positive(sizing_balance_usdt, "sizing_balance_usdt")
        cap_pct = float(max_risk_pct)
        if not isfinite(cap_pct) or cap_pct not in ALLOWED_RISK_TIERS:
            raise ValueError("max_risk_pct must be exactly 5, 6, or 7")
        risk_pct = risk_metrics.risk_pct
        if risk_pct > cap_pct + 1e-8:
            raise ValueError(
                f"execution stop risk {risk_pct:.4f}% exceeds allocated-margin risk cap {cap_pct:.4f}%"
            )
    return ExecutionSizeCheck(
        quantity=qty, price=live_price, contract_size=contracts, leverage=lev,
        required_margin=required_margin, estimated_stop_loss=estimated_stop_loss,
        margin_cap_usdt=margin_cap, estimated_risk_pct=risk_pct,
    )

def is_strong_candidate(item: Any) -> bool:
    """Require independent structure, volume and causal-zone evidence for strong 60% allocation."""
    if not isinstance(item, dict):
        return False
    try:
        score = float(item.get("score", 0) or 0)
    except (TypeError, ValueError):
        return False
    if not isfinite(score) or score < 85.0:
        return False
    if item.get("volume_confirmed") is not True:
        return False
    structure = item.get("market_structure")
    if not isinstance(structure, dict) or structure.get("confirmed") is not True:
        return False
    ob = item.get("order_block")
    ob_valid = False
    if isinstance(ob, dict):
        try:
            ob_strength = float(ob.get("strength", 0) if ob.get("strength") is not None else 0)
            ob_distance = float(ob.get("distance_atr", 999) if ob.get("distance_atr") is not None else 999)
            ob_valid = (
                isfinite(ob_strength) and isfinite(ob_distance)
                and ob_strength >= 5.0
                and ob_distance <= 1.5
                and str(ob.get("status", "VALID")).upper() not in {"INVALIDATED", "MITIGATED"}
            )
        except (TypeError, ValueError):
            ob_valid = False
    fvg = item.get("fvg")
    try:
        fvg_size_atr = float(fvg.get("size_atr", 0) or 0) if isinstance(fvg, dict) else 0.0
    except (TypeError, ValueError):
        fvg_size_atr = 0.0
    fvg_valid = (
        isinstance(fvg, dict)
        and str(fvg.get("status", "")).upper() in {"UNFILLED", "PARTIALLY_FILLED"}
        and fvg_size_atr >= 0.08
    )
    if not (ob_valid or fvg_valid):
        return False
    setup = str(item.get("decision_setup_type") or item.get("setup_type") or "").upper()
    return "REVERSAL" in setup or "CONTINUATION" in setup


def extract_leverage_value(payload: Any, position_side: str | None = None) -> float | None:
    """Extract leverage from common CCXT/BingX payloads.

    For HEDGE mode, select the requested side's value rather than comparing
    it with the opposite side. For ONE-WAY, prefer bothLeverage/leverage.
    Unknown or malformed values remain None (fail closed).
    """
    if not isinstance(payload, dict):
        return None
    candidates: list[dict[str, Any]] = []
    pending = [payload]
    seen: set[int] = set()
    while pending:
        current = pending.pop(0)
        if not isinstance(current, dict) or id(current) in seen:
            continue
        seen.add(id(current))
        candidates.append(current)
        for key in ("info", "data", "result"):
            nested = current.get(key)
            if isinstance(nested, dict):
                pending.append(nested)
            elif isinstance(nested, list):
                pending.extend(item for item in nested if isinstance(item, dict))

    def numeric(keys: tuple[str, ...]) -> float | None:
        # Key priority must outrank nesting depth: an exact side field in
        # `info` is more authoritative than a generic top-level `leverage`.
        for key in keys:
            for candidate in candidates:
                if key not in candidate:
                    continue
                try:
                    number = float(candidate[key])
                except (TypeError, ValueError, OverflowError):
                    continue
                if isfinite(number) and number > 0:
                    return number
        return None

    side = str(position_side or "").strip().upper()
    if side == "LONG":
        return numeric(("longLeverage", "leverage", "bothLeverage"))
    if side == "SHORT":
        return numeric(("shortLeverage", "leverage", "bothLeverage"))

    observed = numeric(("bothLeverage", "leverage"))
    if observed is not None:
        return observed
    long_value = numeric(("longLeverage",))
    short_value = numeric(("shortLeverage",))
    if long_value is not None and short_value is not None and abs(long_value - short_value) <= 1e-9:
        return long_value
    return None
