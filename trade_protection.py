"""Pure, deterministic safety calculations for the single GGP position manager.

The module deliberately does not derive a liquidation price from leverage. BingX
cross-margin liquidation depends on account-wide collateral, open positions, risk
tiers, frozen orders and fees; only a fresh exchange position snapshot is accepted
as liquidation-price evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Optional

MAX_TRADE_LOSS_PCT = 9.0
DEFAULT_TAKER_FEE_PCT_PER_SIDE = 0.05
DEFAULT_SLIPPAGE_PCT_PER_SIDE = 0.10


def _positive(value: Any) -> Optional[float]:
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _nonnegative(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else default
    except (TypeError, ValueError, OverflowError):
        return default


@dataclass(frozen=True)
class StopLossEstimate:
    loss_usdt: float
    margin_usdt: float
    loss_pct_of_margin: float
    price_loss_usdt: float
    fee_estimate_usdt: float
    slippage_estimate_usdt: float
    allowed: bool
    limit_pct: float


def estimate_stop_loss(
    *, side: str, entry_price: float, stop_price: float, quantity: float,
    contract_size: float, leverage: float, margin_usdt: Optional[float] = None,
    stop_buffer_pct: float = 0.0,
    taker_fee_pct_per_side: float = DEFAULT_TAKER_FEE_PCT_PER_SIDE,
    slippage_pct_per_side: float = DEFAULT_SLIPPAGE_PCT_PER_SIDE,
    limit_pct: float = MAX_TRADE_LOSS_PCT,
) -> StopLossEstimate:
    """Estimate total loss at the structural stop in USDT and % of allocated margin.

    Fee and slippage inputs are percentage points per side (0.05 means 0.05%).
    Entry and exit fees plus adverse entry/exit slippage are included. The legacy
    stop-execution buffer is applied once to the stop distance. Invalid values fail
    closed rather than producing an apparent zero-risk result.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    entry = _positive(entry_price)
    stop = _positive(stop_price)
    qty = _positive(quantity)
    contract = _positive(contract_size)
    lev = _positive(leverage)
    if not all((entry, stop, qty, contract, lev)):
        raise ValueError("entry, stop, quantity, contract size and leverage must be positive")
    if direction == "BUY" and stop >= entry:
        raise ValueError("BUY stop must be below entry")
    if direction == "SELL" and stop <= entry:
        raise ValueError("SELL stop must be above entry")
    stop_buffer = _nonnegative(stop_buffer_pct, -1.0)
    fee_pct = _nonnegative(taker_fee_pct_per_side, -1.0)
    slippage_pct = _nonnegative(slippage_pct_per_side, -1.0)
    cap_pct = _positive(limit_pct)
    if min(stop_buffer, fee_pct, slippage_pct) < 0 or cap_pct is None:
        raise ValueError("risk buffers and cap must be finite and nonnegative/positive")

    allocated_margin = _positive(margin_usdt) or (entry * qty * contract / lev)
    if allocated_margin is None or allocated_margin <= 0:
        raise ValueError("allocated margin is unavailable")
    stop_distance = abs(entry - stop)
    stop_buffer_price = entry * stop_buffer / 100.0
    price_loss = qty * contract * (stop_distance + stop_buffer_price)
    slippage = qty * contract * (entry + stop) * slippage_pct / 100.0
    fees = qty * contract * (entry + stop) * fee_pct / 100.0
    total = price_loss + slippage + fees
    risk_pct = total / allocated_margin * 100.0
    return StopLossEstimate(
        loss_usdt=total,
        margin_usdt=allocated_margin,
        loss_pct_of_margin=risk_pct,
        price_loss_usdt=price_loss,
        fee_estimate_usdt=fees,
        slippage_estimate_usdt=slippage,
        allowed=risk_pct <= cap_pct + 1e-12,
        limit_pct=cap_pct,
    )


@dataclass(frozen=True)
class LiquidationAssessment:
    status: str  # SAFE, DANGER, UNKNOWN
    reason: str
    liquidation_price: Optional[float] = None
    mark_price: Optional[float] = None
    stop_price: Optional[float] = None
    safety_buffer_price: float = 0.0


@dataclass(frozen=True)
class NetUnrealizedEstimate:
    """Exchange unrealized PnL net of estimated close-only execution costs.

    Realized PnL, funding, and already-paid entry fees are reported separately
    by upstream systems when available; they are not guessed or deducted here.
    """
    exchange_unrealized_pnl_usdt: float
    notional_usdt: float
    estimated_closing_fee_usdt: float
    estimated_exit_slippage_usdt: float
    net_unrealized_pnl_usdt: float


def estimate_net_unrealized_pnl(
    *, exchange_unrealized_pnl_usdt: Any, mark_price: Any, quantity: Any,
    contract_size: Any, taker_fee_pct_per_side: float = DEFAULT_TAKER_FEE_PCT_PER_SIDE,
    slippage_pct_per_side: float = DEFAULT_SLIPPAGE_PCT_PER_SIDE,
) -> NetUnrealizedEstimate:
    """Subtract one estimated closing fee and one adverse exit slippage estimate.

    The exchange PnL field is treated as gross unrealized price PnL. Only the
    prospective close costs are deducted; funding and already-paid entry fees
    are not re-counted. Invalid or absent inputs fail closed.
    """
    try:
        gross = float(exchange_unrealized_pnl_usdt)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("exchange unrealized PnL is unavailable") from exc
    if not math.isfinite(gross):
        raise ValueError("exchange unrealized PnL is invalid")
    mark = _positive(mark_price)
    qty = _positive(quantity)
    contract = _positive(contract_size)
    fee_pct = _nonnegative(taker_fee_pct_per_side, -1.0)
    slip_pct = _nonnegative(slippage_pct_per_side, -1.0)
    if not all((mark, qty, contract)) or min(fee_pct, slip_pct) < 0:
        raise ValueError("mark, quantity, contract size or execution-cost inputs are invalid")
    notional = mark * qty * contract
    fee = notional * fee_pct / 100.0
    slippage = notional * slip_pct / 100.0
    return NetUnrealizedEstimate(
        exchange_unrealized_pnl_usdt=gross,
        notional_usdt=notional,
        estimated_closing_fee_usdt=fee,
        estimated_exit_slippage_usdt=slippage,
        net_unrealized_pnl_usdt=gross - fee - slippage,
    )


def assess_liquidation_safety(
    *, side: str, entry_price: Any, mark_price: Any, stop_price: Any,
    liquidation_price: Any, updated_at: Any, now: Optional[float] = None,
    max_age_seconds: float = 30.0, slippage_buffer_pct: float = 0.10,
    taker_fee_pct_per_side: float = DEFAULT_TAKER_FEE_PCT_PER_SIDE,
) -> LiquidationAssessment:
    """Assess only a fresh, valid exchange-reported liquidation price.

    A price of zero, a wrong-side liquidation price, invalid structural geometry,
    absent mark, or stale exchange snapshot is UNKNOWN (never SAFE). For valid
    values, the side-aware liquidation-vs-stop comparison is widened by a
    conservative buffer derived from execution slippage and two-sided taker fees.
    """
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}:
        return LiquidationAssessment("UNKNOWN", "invalid_position_side")
    entry, mark, stop, liq = map(_positive, (entry_price, mark_price, stop_price, liquidation_price))
    try:
        observed = float(updated_at)
        current = float(now if now is not None else __import__("time").time())
        max_age = float(max_age_seconds)
    except (TypeError, ValueError, OverflowError):
        return LiquidationAssessment("UNKNOWN", "invalid_snapshot_timestamp")
    if not all((entry, mark, stop, liq)):
        return LiquidationAssessment("UNKNOWN", "missing_or_invalid_price")
    if not math.isfinite(observed) or observed <= 0 or not math.isfinite(current) or max_age <= 0:
        return LiquidationAssessment("UNKNOWN", "invalid_snapshot_timestamp", liq, mark, stop)
    if current < observed or current - observed > max_age:
        return LiquidationAssessment("UNKNOWN", "stale_exchange_snapshot", liq, mark, stop)
    if direction == "BUY":
        if not (stop < entry and liq < entry):
            return LiquidationAssessment("UNKNOWN", "long_price_geometry_invalid", liq, mark, stop)
    else:
        if not (stop > entry and liq > entry):
            return LiquidationAssessment("UNKNOWN", "short_price_geometry_invalid", liq, mark, stop)
    slip_pct = _nonnegative(slippage_buffer_pct, -1.0)
    fee_pct = _nonnegative(taker_fee_pct_per_side, -1.0)
    if slip_pct < 0 or fee_pct < 0:
        return LiquidationAssessment("UNKNOWN", "invalid_safety_buffer", liq, mark, stop)
    buffer = stop * (slip_pct + 2.0 * fee_pct) / 100.0
    if direction == "BUY":
        danger = liq >= stop - buffer or mark <= liq + buffer
    else:
        danger = liq <= stop + buffer or mark >= liq - buffer
    return LiquidationAssessment(
        "DANGER" if danger else "SAFE",
        "liquidation_before_or_inside_stop_buffer" if danger else "stop_precedes_liquidation",
        liq, mark, stop, buffer,
    )


def live_loss_cap_breached(*, unrealized_pnl_usdt: Any, margin_usdt: Any,
                           limit_pct: float = MAX_TRADE_LOSS_PCT) -> tuple[bool, Optional[float], str]:
    """Return whether exchange-reported unrealized loss reaches the margin loss cap."""
    pnl = None
    margin = _positive(margin_usdt)
    try:
        value = float(unrealized_pnl_usdt)
        if math.isfinite(value):
            pnl = value
    except (TypeError, ValueError, OverflowError):
        pass
    cap = _positive(limit_pct)
    if pnl is None or margin is None or cap is None:
        return False, None, "LOSS_CAP_DATA_UNKNOWN"
    loss_pct = max(0.0, -pnl) / margin * 100.0
    return loss_pct >= cap, loss_pct, "LOSS_CAP_BREACH" if loss_pct >= cap else "WITHIN_LIMIT"
