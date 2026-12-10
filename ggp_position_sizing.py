"""Contract-aware sizing: full 50%/60% wallet allocation at fixed 20x.

The target position notional is allocated capital multiplied by leverage.
The wallet allocation determines margin; the exchange applies its configured
leverage. The structural stop is selected by the strategy and its resulting
cash loss is reported, never capped by a fixed percentage of allocated margin.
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


def calculate_position_size(
    *,
    classification: str,
    available_balance: float,
    entry_price: float,
    stop_price: float,
    side: str,
    leverage: int = 20,
    contract_size: float = 1.0,
    stop_execution_buffer_pct: float = 0.05,
) -> PositionSize:
    """Calculate a linear USDT-contract position from margin ceiling and SL risk.

    Target margin is the configured wallet allocation. The exchange leverage
    determines exposure; the bot computes the matching quantity and reports
    the cash loss implied by the supplied structural stop without a fixed risk cap.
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
    buffer_pct = float(stop_execution_buffer_pct)
    if not isfinite(buffer_pct) or not (0.0 <= buffer_pct <= 0.5):
        raise ValueError("stop_execution_buffer_pct must be between 0 and 0.5")

    allocation_pct, allocation_reason = allocation_for_classification(classification)
    target_margin = balance * allocation_pct
    target_notional = target_margin * lev

    stop_distance = abs(entry - stop)
    execution_buffer = entry * (buffer_pct / 100.0)
    # Allocate the requested margin first. The stop only determines the
    # estimated cash loss; it must never resize or veto a valid full allocation.
    effective_stop_distance = stop_distance + execution_buffer
    risk_limited_notional = target_notional  # compatibility diagnostic; not a sizing constraint
    final_notional = target_notional
    if final_notional <= 0 or not isfinite(final_notional):
        raise ValueError("target notional is invalid")
    margin_required = target_margin
    margin_achieved_ratio = 1.0
    quantity = final_notional / (entry * contracts)
    estimated_loss = quantity * contracts * effective_stop_distance
    estimated_risk_pct = estimated_loss / target_margin * 100.0
    binding_constraint = "ALLOCATION"

    if quantity <= 0 or not isfinite(quantity):
        raise ValueError("calculated quantity is invalid")

    return PositionSize(
        classification=str(classification or "UNKNOWN"),
        allocation_reason=allocation_reason,
        allocation_pct=allocation_pct,
        available_balance=balance,
        target_margin=target_margin,
        target_notional=target_notional,
        estimated_loss_at_stop=estimated_loss,
        stop_distance=stop_distance,
        execution_buffer=execution_buffer,
        risk_limited_notional=risk_limited_notional,
        final_notional=final_notional,
        margin_required=margin_required,
        quantity=quantity,
        contract_size=contracts,
        estimated_risk_pct=estimated_risk_pct,
        binding_constraint=binding_constraint,
        margin_achieved_ratio=margin_achieved_ratio,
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
) -> ExecutionSizeCheck:
    """Fail closed if the exchange-rounded order exceeds its approved limits.

    This re-check verifies exchange-rounded margin, stop direction, contract
    size and leverage. It reports the stop loss but does not impose a risk cap.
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
    return ExecutionSizeCheck(
        quantity=qty, price=live_price, contract_size=contracts, leverage=lev,
        required_margin=required_margin, estimated_stop_loss=estimated_stop_loss,
        margin_cap_usdt=margin_cap,
    )


def reconcile_execution_quantity(
    *,
    quantity: float,
    price: float,
    contract_size: float,
    leverage: int,
    margin_cap_usdt: float,
    amount_to_precision,
    min_amount: float = 0.0,
    min_cost: float = 0.0,
) -> tuple[float, float]:
    """Reduce an exchange-formatted quantity to the approved live-margin cap.

    The callback must be the exchange's own amount_to_precision function.
    The final margin is checked again after formatting; invalid metadata,
    unrepresentable quantities, and exchange minimums fail closed.
    """
    qty = _finite_positive(quantity, "quantity")
    live_price = _finite_positive(price, "price")
    contracts = _finite_positive(contract_size, "contract_size")
    cap = _finite_positive(margin_cap_usdt, "margin_cap_usdt")
    lev_value = _finite_positive(leverage, "leverage")
    if lev_value != float(POLICY_LEVERAGE):
        raise ValueError(f"execution requires exactly {POLICY_LEVERAGE}x leverage")
    minimum_amount = float(min_amount or 0.0)
    minimum_cost = float(min_cost or 0.0)
    if not isfinite(minimum_amount) or minimum_amount < 0:
        raise ValueError("exchange min amount metadata is invalid")
    if not isfinite(minimum_cost) or minimum_cost < 0:
        raise ValueError("exchange min cost metadata is invalid")

    cap_qty = cap * lev_value / (live_price * contracts)
    try:
        formatted = amount_to_precision(min(qty, cap_qty))
        candidate = float(formatted)
    except Exception as exc:
        raise ValueError(f"cannot format margin-capped quantity: {exc}") from exc
    if not isfinite(candidate) or candidate <= 0:
        raise ValueError("margin-capped quantity rounded to zero")

    # CCXT precision modes can be decimal places, tick size, or significant
    # digits. Do not infer a step from a float/string. If formatting crosses
    # the cap, binary-search the raw amount and retain the largest formatted
    # exchange quantity whose computed margin is strictly within the cap.
    if candidate * contracts * live_price / lev_value > cap:
        low = 0.0
        high = min(qty, cap_qty)
        best_quantity = 0.0
        best_formatted = None
        for _ in range(80):
            midpoint = (low + high) / 2.0
            try:
                trial_formatted = amount_to_precision(midpoint)
                trial_quantity = float(trial_formatted)
            except Exception as exc:
                raise ValueError(f"cannot search exchange quantity precision: {exc}") from exc
            if not isfinite(trial_quantity) or trial_quantity < 0:
                raise ValueError("exchange returned invalid formatted quantity")
            trial_margin = trial_quantity * contracts * live_price / lev_value
            if trial_quantity > 0 and trial_margin <= cap:
                if trial_quantity > best_quantity:
                    best_quantity = trial_quantity
                    best_formatted = trial_formatted
                low = midpoint
            else:
                high = midpoint
        if best_formatted is None:
            raise ValueError("no positive exchange-formatted quantity fits approved margin cap")
        candidate = float(best_formatted)
    final_margin = candidate * contracts * live_price / lev_value
    final_notional = candidate * contracts * live_price
    if final_margin > cap:
        raise ValueError("final execution quantity exceeds approved margin cap")
    if candidate < minimum_amount:
        raise ValueError(
            f"margin-capped quantity {candidate:.12g} is below exchange minimum amount {minimum_amount:.12g}"
        )
    if final_notional < minimum_cost:
        raise ValueError(
            f"margin-capped notional {final_notional:.8f} is below exchange minimum cost {minimum_cost:.8f}"
        )
    return candidate, final_margin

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
