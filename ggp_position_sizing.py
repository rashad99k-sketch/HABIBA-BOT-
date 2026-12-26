"""Contract-aware risk-first sizing for BingX linear USDT perpetuals.

20x is fixed. 40% of current Futures wallet equity is the uniform maximum margin allocation.
Quantity is constrained by an evidence-selected 3/4/5/6% allocated-margin risk budget.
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
MAX_ACCOUNT_RISK_PCT = 6.00
ALLOWED_RISK_TIERS = (3.0, 4.0, 5.0, 6.0)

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
    """Select 3/4/5/6% from independent closed-candle evidence; default is 3%.

    A score or caller-provided setup label alone can never authorize a higher tier.
    Stop distance changes quantity through sizing; it never moves the structural stop.
    """
    default = RiskTierDecision(3.0, "RISK_3", "insufficient_independent_evidence", ())
    if not isinstance(context, dict):
        return default
    side = str(context.get("side") or "").upper()
    if side not in {"BUY", "SELL"}:
        return default
    expected = "BULLISH" if side == "BUY" else "BEARISH"
    evidence = [str(x).lower() for x in (context.get("evidence") or [])]
    structure = context.get("market_structure") if isinstance(context.get("market_structure"), dict) else {}
    structure_direction = str(structure.get("direction") or "").upper()
    if not structure:
        return default
    structure_ok = structure.get("confirmed") is True and structure_direction == expected
    ob = context.get("order_block") if isinstance(context.get("order_block"), dict) else {}
    fvg = context.get("fvg") if isinstance(context.get("fvg"), dict) else {}
    try:
        strength = float(ob.get("strength", 0) or 0)
        distance = float(ob.get("distance_atr", 999) if ob.get("distance_atr") is not None else 999)
        ob_state = str(ob.get("status") or context.get("order_block_state") or "UNKNOWN").upper()
        ob_ok = isfinite(strength) and isfinite(distance) and strength >= 5 and 0 <= distance <= 1.5 and ob_state not in {"INVALIDATED", "MITIGATED", "UNKNOWN"}
    except (TypeError, ValueError, OverflowError):
        ob_ok = False
    try:
        fvg_size = float(fvg.get("size_atr", 0) or 0)
        fvg_ok = isfinite(fvg_size) and fvg_size >= 0.08 and str(fvg.get("direction") or "").upper() == expected and str(fvg.get("status") or "").upper() in {"UNFILLED", "PARTIALLY_FILLED"}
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
    liquidity_ok = isfinite(liquidity_confidence) and liquidity_confidence >= 55 and str(liquidity.get("direction") or "").upper() == expected
    pullback_type = str(context.get("pullback_type") or "").lower()
    retest_ok = (
        "retest" in pullback_type or "pullback" in pullback_type or "micro_pullback" in pullback_type
        or any(any(token in item for token in ("retest", "pullback", "micro_pullback")) for item in evidence)
    )
    try:
        score = float(context.get("score", 0) or 0)
        entry_confidence = float(context.get("entry_behavior_confidence", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        score, entry_confidence = 0.0, 0.0
    golden = context.get("golden_zone") if isinstance(context.get("golden_zone"), dict) else {}
    try:
        golden_score = float(golden.get("score", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        golden_score = 0.0
    intelligence = context.get("market_intelligence") if isinstance(context.get("market_intelligence"), dict) else {}
    momentum_ok = context.get("macd_tsi_aligned") is True or intelligence.get("macd_tsi_aligned") is True or (context.get("macd_aligned") is True and context.get("tsi_aligned") is True) or (intelligence.get("macd_aligned") is True and intelligence.get("tsi_aligned") is True)
    selected, reasons = 3.0, []
    if closed_ok and structure_ok and zone_ok:
        selected = 4.0
        reasons.extend(["closed_candles", "confirmed_structure", "valid_causal_zone"])
    if selected >= 4 and volume_ok and liquidity_ok and retest_ok and isfinite(score) and score >= 80:
        selected = 5.0
        reasons.extend(["volume_confirmed", "liquidity_aligned", "retest_confirmed", "quality_score>=80"])
    if selected >= 5 and str(golden.get("state") or "").upper() == "GOLDEN_CONFLUENCE" and isfinite(golden_score) and golden_score >= 80 and isfinite(liquidity_confidence) and liquidity_confidence >= 70 and isfinite(entry_confidence) and entry_confidence >= 80 and momentum_ok:
        selected = 6.0
        reasons.extend(["golden_confluence>=80", "high_liquidity_confidence", "entry_behavior>=80", "MACD_TSI_aligned"])
    return RiskTierDecision(selected, f"RISK_{int(selected)}", ",".join(reasons) if reasons else "conservative_3pct_default", tuple(reasons))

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
        raise ValueError("target_risk_pct must be exactly 3, 4, 5, or 6")
    if not (isfinite(max_risk) and target_risk <= max_risk <= MAX_ACCOUNT_RISK_PCT):
        raise ValueError("max_risk_pct must be >= target risk and <= 6.0")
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
    estimated_loss = quantity * contracts * effective_stop_distance
    risk_pct_balance = estimated_loss / risk_balance * 100.0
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
    effective_stop_distance = abs(live_price - stop) + live_price * buffer_pct / 100.0
    estimated_stop_loss = qty * contracts * effective_stop_distance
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
            raise ValueError("max_risk_pct must be exactly 3, 4, 5, or 6")
        risk_pct = estimated_stop_loss / risk_balance * 100.0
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
