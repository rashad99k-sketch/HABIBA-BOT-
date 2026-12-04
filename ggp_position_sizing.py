"""Contract-aware, stop-risk-capped GGP position sizing.

Capital allocation policy (margin target, not loss-at-stop):

    TRADE_ALLOCATION_PCT = 0.50   # standard trades: 50% of available balance
    LEVERAGE             = 20     # fixed

    target_margin   = available_balance * allocation_pct
    target_notional = target_margin * leverage
    raw_quantity    = target_notional / (entry_price * contract_size)

The allocation is a *ceiling*. The independent stop-risk budget is authoritative:
if the structural stop is wide, the risk gate reduces the size below the margin
target. That reduction is never silent -- `binding_constraint` and
`margin_achieved_ratio` record exactly which limit bound the final size so the
caller can log it.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any


# Standard trades target 50% of the real available wallet balance as margin.
TRADE_ALLOCATION_PCT = 0.50
# Strong (institutionally authorized) trades target 60%.
STRONG_TRADE_ALLOCATION_PCT = 0.60
# Fixed policy leverage.
POLICY_LEVERAGE = 20
# Owner-approved stop-risk ceiling; deployment variables cannot shadow it.
POLICY_MAX_TRADE_RISK_PCT = 1.5  # Legacy compatibility only; new institutional path uses allocated-margin risk.
POLICY_STANDARD_MARGIN_RISK_PCT = 5.0
POLICY_STRONG_MARGIN_RISK_PCT = 6.0
POLICY_MIN_STOP_LIQUIDATION_BUFFER_RATIO = 0.20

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
    """Return target margin allocation: 60% strong, 50% otherwise."""
    label = str(classification or "").strip().upper()
    if label in STRONG_CLASSIFICATIONS:
        return STRONG_TRADE_ALLOCATION_PCT, "STRONG_60_PERCENT_MARGIN"
    return TRADE_ALLOCATION_PCT, "STANDARD_50_PERCENT_MARGIN"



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
    """Prevent caller labels/manual routes from receiving the 60% tier by themselves."""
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
    max_risk_usdt: float
    stop_distance: float
    execution_buffer: float
    risk_limited_notional: float
    final_notional: float
    margin_required: float
    quantity: float
    contract_size: float
    estimated_loss_at_stop: float
    estimated_risk_pct: float
    # Which limit set the final size, and how much of the margin target was reached.
    binding_constraint: str = "ALLOCATION"
    margin_achieved_ratio: float = 1.0
    risk_of_allocated_margin_pct: float = 0.0
    risk_budget_basis: str = "LEGACY_BALANCE"


def calculate_position_size(
    *,
    classification: str,
    available_balance: float,
    entry_price: float,
    stop_price: float,
    side: str,
    leverage: int = 20,
    contract_size: float = 1.0,
    max_trade_risk_pct: float = POLICY_MAX_TRADE_RISK_PCT,
    stop_execution_buffer_pct: float = 0.05,
    risk_of_allocated_margin_pct: float | None = None,
) -> PositionSize:
    """Calculate a linear USDT-contract position from margin ceiling and SL risk.

    `max_trade_risk_pct` is a percentage of the sizing balance supplied by the
    caller (AVAILABLE/FREE balance for ordinary entries; WALLET TOTAL for the
    explicitly separate Sniper V2 path). It is applied exactly once. Margin
    allocation remains an independent ceiling, not the risk-budget basis.
    `stop_execution_buffer_pct` is an extra adverse price-move percentage,
    expressed in percentage points (0.05 means 0.05%).
    """
    balance = _finite_positive(available_balance, "available_balance")
    entry = _finite_positive(entry_price, "entry_price")
    stop = _finite_positive(stop_price, "stop_price")
    contracts = _finite_positive(contract_size, "contract_size")
    try:
        lev_value = float(leverage)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("GGP policy requires exactly 20x leverage") from exc
    if not isfinite(lev_value) or lev_value != float(POLICY_LEVERAGE):
        raise ValueError("GGP policy requires exactly 20x leverage")
    lev = POLICY_LEVERAGE
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    if direction == "BUY" and stop >= entry:
        raise ValueError("BUY structural stop must be below entry")
    if direction == "SELL" and stop <= entry:
        raise ValueError("SELL structural stop must be above entry")
    risk_pct = float(max_trade_risk_pct)
    if not isfinite(risk_pct) or not (0.1 <= risk_pct <= 5.0):
        raise ValueError("max_trade_risk_pct must be between 0.1 and 5.0 percent of sizing balance")
    allocated_risk_pct = None if risk_of_allocated_margin_pct is None else float(risk_of_allocated_margin_pct)
    if allocated_risk_pct is not None and (not isfinite(allocated_risk_pct) or not (1.0 <= allocated_risk_pct <= 8.0)):
        raise ValueError("risk_of_allocated_margin_pct must be between 1 and 8 percent")
    buffer_pct = float(stop_execution_buffer_pct)
    if not isfinite(buffer_pct) or not (0.0 <= buffer_pct <= 0.5):
        raise ValueError("stop_execution_buffer_pct must be between 0 and 0.5")

    allocation_pct, allocation_reason = allocation_for_classification(classification)
    target_margin = balance * allocation_pct
    target_notional = target_margin * lev

    stop_distance = abs(entry - stop)
    execution_buffer = entry * (buffer_pct / 100.0)
    # New institutional policy budgets risk against the actual target margin.
    # Legacy callers retain the old balance-based behavior until explicitly migrated.
    risk_budget = (target_margin * (allocated_risk_pct / 100.0)
                   if allocated_risk_pct is not None else balance * (risk_pct / 100.0))
    effective_stop_distance = stop_distance + execution_buffer
    risk_limited_notional = risk_budget * entry / effective_stop_distance
    # Allocation is a ceiling. Risk budget is authoritative: size down to the
    # lesser of the allocation target and the notional permitted by the SL.
    # This avoids both unsafe oversizing and unnecessary rejection of otherwise
    # valid setups. The caller still rejects if exchange minimums cannot be met.
    final_notional = min(target_notional, risk_limited_notional)
    if final_notional <= 0 or not isfinite(final_notional):
        raise ValueError("risk-capped notional is invalid")
    # Record which limit bound the size so a reduction below the allocation target
    # is explicit (never a silent downsizing).
    if final_notional < target_notional - 1e-12:
        binding_constraint = "RISK_GATE"
    else:
        binding_constraint = "ALLOCATION"
    margin_required = final_notional / lev
    margin_achieved_ratio = (margin_required / target_margin) if target_margin > 0 else 0.0
    quantity = final_notional / (entry * contracts)
    estimated_loss = quantity * contracts * effective_stop_distance
    estimated_risk_pct = estimated_loss / balance * 100.0

    if quantity <= 0 or not isfinite(quantity):
        raise ValueError("calculated quantity is invalid")

    return PositionSize(
        classification=str(classification or "UNKNOWN"),
        allocation_reason=allocation_reason,
        allocation_pct=allocation_pct,
        available_balance=balance,
        target_margin=target_margin,
        target_notional=target_notional,
        max_risk_usdt=risk_budget,
        stop_distance=stop_distance,
        execution_buffer=execution_buffer,
        risk_limited_notional=risk_limited_notional,
        final_notional=final_notional,
        margin_required=margin_required,
        quantity=quantity,
        contract_size=contracts,
        estimated_loss_at_stop=estimated_loss,
        estimated_risk_pct=estimated_risk_pct,
        binding_constraint=binding_constraint,
        margin_achieved_ratio=margin_achieved_ratio,
        risk_of_allocated_margin_pct=allocated_risk_pct or 0.0,
        risk_budget_basis="ALLOCATED_MARGIN" if allocated_risk_pct is not None else "SIZING_BALANCE",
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
    risk_budget_usdt: float
    margin_cap_usdt: float


def validate_execution_size(
    *,
    side: str,
    quantity: float,
    price: float,
    contract_size: float,
    stop_price: float,
    leverage: int,
    risk_budget_usdt: float,
    margin_cap_usdt: float,
    stop_execution_buffer_pct: float = 0.05,
) -> ExecutionSizeCheck:
    """Fail closed if the exchange-rounded order exceeds its approved limits.

    This is deliberately separate from sizing: it never applies a percentage
    allocation or risk percentage again. It checks the already-approved USDT
    limits against the exact quantity, contract size and price about to be sent.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    qty = _finite_positive(quantity, "quantity")
    live_price = _finite_positive(price, "price")
    contracts = _finite_positive(contract_size, "contract_size")
    stop = _finite_positive(stop_price, "stop_price")
    risk_cap = _finite_positive(risk_budget_usdt, "risk_budget_usdt")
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
    if estimated_stop_loss > risk_cap * tolerance:
        raise ValueError(
            f"execution stop risk {estimated_stop_loss:.8f} exceeds approved budget {risk_cap:.8f} USDT"
        )
    return ExecutionSizeCheck(
        quantity=qty, price=live_price, contract_size=contracts, leverage=lev,
        required_margin=required_margin, estimated_stop_loss=estimated_stop_loss,
        risk_budget_usdt=risk_cap, margin_cap_usdt=margin_cap,
    )


@dataclass(frozen=True)
class MaintenanceMarginTier:
    min_notional: float
    max_notional: float
    maintenance_margin_rate: float
    maintenance_amount: float


@dataclass(frozen=True)
class LiquidationSafetyCheck:
    estimated_liquidation_price: float
    stop_price: float
    stop_to_liquidation_distance: float
    available_entry_to_liquidation_gap: float
    buffer_ratio: float


def _first_numeric(item: dict[str, Any], names: tuple[str, ...], *, required: bool = False,
                   default: float = 0.0) -> float:
    for name in names:
        if name in item:
            try:
                value = float(item[name])
            except (TypeError, ValueError, OverflowError):
                continue
            if isfinite(value):
                return value
    if required:
        raise ValueError(f"maintenance tier missing numeric field: {names}")
    return default



def extract_margin_mode(payload: Any) -> str | None:
    """Extract BingX's account marginType without guessing a default."""
    if not isinstance(payload, dict):
        return None
    roots = [payload]
    for key in ("data", "result", "info"):
        value = payload.get(key)
        if isinstance(value, dict):
            roots.append(value)
    for root in roots:
        for key in ("marginType", "marginMode", "margin_type", "margin_mode"):
            value = root.get(key)
            if value is not None and str(value).strip():
                mode = str(value).strip().upper()
                return mode if mode in {"ISOLATED", "CROSSED", "SEPARATE_ISOLATED"} else None
    return None


def parse_maintenance_margin_tier(payload: Any, notional: float) -> MaintenanceMarginTier:
    """Select the applicable tier from BingX's documented data.tiers response."""
    target = _finite_positive(notional, "notional")
    roots = [payload]
    if isinstance(payload, dict):
        for key in ("data", "result"):
            if isinstance(payload.get(key), (dict, list)):
                roots.append(payload[key])
    tiers = None
    for root in roots:
        if isinstance(root, dict) and isinstance(root.get("tiers"), list):
            tiers = root["tiers"]
            break
        if isinstance(root, list) and root and all(isinstance(x, dict) for x in root):
            tiers = root
            break
    if not tiers:
        raise ValueError("BINGX_MAINTENANCE_TIERS_UNAVAILABLE")
    parsed = []
    for row in tiers:
        lower = _first_numeric(row, ("minPosition", "minNotional", "notionalFloor", "minNotionalValue"))
        upper = _first_numeric(row, ("maxPosition", "maxNotional", "notionalCap", "maxNotionalValue", "maxPositionValue"), required=True)
        rate = _first_numeric(row, ("maintMarginRate", "maintMarginRatio", "maintenanceMarginRate"), required=True)
        amount = _first_numeric(row, ("maintAmount", "maintenanceAmount", "maintenanceMarginAmount", "cum"))
        if lower < 0 or upper <= lower or not (0.0 <= rate < 1.0) or amount < 0:
            raise ValueError("BINGX_MAINTENANCE_TIER_INVALID")
        parsed.append(MaintenanceMarginTier(lower, upper, rate, amount))
    parsed.sort(key=lambda x: x.min_notional)
    selected = next((x for x in parsed if x.min_notional <= target <= x.max_notional), None)
    if selected is None:
        raise ValueError(f"BINGX_MAINTENANCE_TIER_NOT_FOUND:notional={target:.8f}")
    return selected


def estimate_isolated_liquidation_price(*, side: str, entry_price: float, quantity: float,
                                        contract_size: float, leverage: float,
                                        maintenance_margin_rate: float,
                                        maintenance_amount: float = 0.0,
                                        closing_fee_rate: float = 0.001,
                                        opening_fee_rate: float = 0.001) -> float:
    """Pre-trade isolated liquidation estimate; not a substitute for BingX post-fill data."""
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    entry = _finite_positive(entry_price, "entry_price")
    qty = _finite_positive(quantity, "quantity")
    contracts = _finite_positive(contract_size, "contract_size")
    lev = _finite_positive(leverage, "leverage")
    rate, amount, fee = float(maintenance_margin_rate), float(maintenance_amount), float(closing_fee_rate)
    open_fee_rate = float(opening_fee_rate)
    if not isfinite(open_fee_rate) or not (0.0 <= open_fee_rate < 0.1):
        raise ValueError("opening_fee_rate must be in [0,0.1)")
    if not isfinite(rate) or not (0.0 <= rate < 1.0):
        raise ValueError("maintenance_margin_rate must be in [0,1)")
    if not isfinite(amount) or amount < 0:
        raise ValueError("maintenance_amount must be finite and >= 0")
    if not isfinite(fee) or not (0.0 <= fee < 0.1):
        raise ValueError("closing_fee_rate must be in [0,0.1)")
    base_qty = qty * contracts
    notional = base_qty * entry
    initial_margin = notional / lev
    opening_fee = notional * open_fee_rate
    if direction == "BUY":
        denominator = base_qty * (1.0 - rate - fee)
        numerator = base_qty * entry - initial_margin + opening_fee - amount
    else:
        denominator = base_qty * (1.0 + rate + fee)
        numerator = base_qty * entry + initial_margin - opening_fee + amount
    if denominator <= 0 or numerator <= 0:
        raise ValueError("ISOLATED_LIQUIDATION_ESTIMATE_INVALID")
    price = numerator / denominator
    if not isfinite(price) or price <= 0:
        raise ValueError("ISOLATED_LIQUIDATION_ESTIMATE_INVALID")
    return price


def validate_liquidation_safety(*, side: str, entry_price: float, stop_price: float,
                                liquidation_price: float,
                                min_buffer_ratio: float = POLICY_MIN_STOP_LIQUIDATION_BUFFER_RATIO
                                ) -> LiquidationSafetyCheck:
    """Require the structural stop to trigger sufficiently before estimated liquidation."""
    direction = str(side or "").strip().upper()
    entry, stop, liquidation = (
        _finite_positive(entry_price, "entry_price"),
        _finite_positive(stop_price, "stop_price"),
        _finite_positive(liquidation_price, "liquidation_price"),
    )
    required = float(min_buffer_ratio)
    if not isfinite(required) or not (0.0 < required < 1.0):
        raise ValueError("min_buffer_ratio must be between 0 and 1")
    if direction == "BUY":
        if not liquidation < stop < entry:
            raise ValueError("LIQUIDATION_GUARD_STOP_NOT_ABOVE_LONG_LIQUIDATION")
        gap, distance = entry - liquidation, stop - liquidation
    elif direction == "SELL":
        if not entry < stop < liquidation:
            raise ValueError("LIQUIDATION_GUARD_STOP_NOT_BELOW_SHORT_LIQUIDATION")
        gap, distance = liquidation - entry, liquidation - stop
    else:
        raise ValueError("side must be BUY or SELL")
    ratio = distance / gap if gap > 0 else 0.0
    if ratio < required:
        raise ValueError(f"LIQUIDATION_GUARD_INSUFFICIENT_BUFFER:actual={ratio:.4f}:required={required:.4f}")
    return LiquidationSafetyCheck(liquidation, stop, distance, gap, ratio)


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
