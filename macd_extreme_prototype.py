"""MACD Extreme signal mathematics and research risk-sizing helpers.

The unified Watchlist imports this module for closed-candle event detection.
This module itself has no exchange client and cannot place or authorize orders.
All signal inputs must be completed OHLCV candles.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from hashlib import sha256
from math import isfinite
from typing import Iterable, Optional, Sequence


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class SetupState(str, Enum):
    WAITING_FOR_CROSS = "WAITING_FOR_CROSS"
    CROSS_DETECTED = "CROSS_DETECTED"
    INSTITUTIONAL_ANALYSIS = "INSTITUTIONAL_ANALYSIS"
    WAITING_FOR_RETEST = "WAITING_FOR_RETEST"
    WAITING_FOR_REJECTION = "WAITING_FOR_REJECTION"
    SCALP_READY = "SCALP_READY"
    TREND_CANDIDATE = "TREND_CANDIDATE"
    TREND_CONFIRMED = "TREND_CONFIRMED"
    INVALIDATED = "INVALIDATED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class Candle:
    timestamp: int  # candle open timestamp, milliseconds
    open: float
    high: float
    low: float
    close: float
    volume: float

    def valid(self) -> bool:
        values = (self.open, self.high, self.low, self.close, self.volume)
        return (
            self.timestamp >= 0
            and all(isfinite(float(v)) for v in values)
            and min(self.open, self.high, self.low, self.close) > 0
            and self.volume >= 0
            and self.high >= max(self.open, self.close, self.low)
            and self.low <= min(self.open, self.close, self.high)
        )


@dataclass(frozen=True)
class MacdConfig:
    fast: int = 12
    slow: int = 26
    signal: int = 9
    extreme_lookback: int = 240
    extreme_tail: float = 0.15
    timeframe_ms: int = 900_000
    max_cross_age_bars: int = 4
    min_history: int = 80
    require_extreme: bool = True

    def validate(self) -> None:
        if not (2 <= self.fast < self.slow and 2 <= self.signal):
            raise ValueError("invalid_macd_periods")
        if self.extreme_lookback < self.min_history or self.min_history < self.slow + self.signal:
            raise ValueError("insufficient_extreme_history")
        if not (0.01 <= self.extreme_tail <= 0.30):
            raise ValueError("extreme_tail_out_of_range")
        if self.timeframe_ms <= 0 or self.max_cross_age_bars < 1:
            raise ValueError("invalid_time_window")


@dataclass(frozen=True)
class MacdEvent:
    event_id: str
    symbol: str
    side: Side
    cross_timestamp: int
    macd_atr: float
    signal_atr: float
    histogram_atr: float
    extreme_threshold: float
    extreme_percentile: float
    reasons: tuple[str, ...] = ()
    extreme_confirmed: bool = True


@dataclass(frozen=True)
class Zone:
    kind: str  # ORDER_BLOCK | FVG | SUPPORT | RESISTANCE
    low: float
    high: float
    available_timestamp: int
    invalidation_price: float
    displacement_atr: float
    volume_ratio: float
    structure_confirmed: bool
    valid: bool = True
    touches_before_retest: int = 0


@dataclass(frozen=True)
class RejectionEvidence:
    timestamp: int
    side: Side
    wick_ratio: float
    close_location: float
    body_directional: bool


@dataclass(frozen=True)
class InstitutionalResult:
    state: SetupState
    reason: str
    side: Side
    zone_kind: Optional[str] = None
    distance_atr: Optional[float] = None
    rejection: Optional[RejectionEvidence] = None
    evidence: tuple[str, ...] = ()


def _ema(values: Sequence[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    seed = sum(float(v) for v in values[:period]) / period
    out = [float("nan")] * (period - 1) + [seed]
    for value in values[period:]:
        out.append(alpha * float(value) + (1.0 - alpha) * out[-1])
    return out


def _true_ranges(candles: Sequence[Candle]) -> list[float]:
    result = []
    for i, candle in enumerate(candles):
        if i == 0:
            result.append(candle.high - candle.low)
        else:
            prev = candles[i - 1].close
            result.append(max(candle.high - candle.low,
                              abs(candle.high - prev), abs(candle.low - prev)))
    return result


def _rolling_mean(values: Sequence[float], period: int) -> list[float]:
    out = [float("nan")] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1:i + 1]
        out[i] = sum(window) / period
    return out


def _percentile(values: Sequence[float], p: float) -> float:
    ordered = sorted(float(v) for v in values if isfinite(float(v)))
    if not ordered:
        raise ValueError("empty_percentile_sample")
    pos = (len(ordered) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    fraction = pos - lo
    return ordered[lo] * (1.0 - fraction) + ordered[hi] * fraction


def _validate_candles(candles: Sequence[Candle], now_ms: int, timeframe_ms: int) -> list[Candle]:
    if not candles:
        return []
    ordered = list(candles)
    if any(not c.valid() for c in ordered):
        return []
    timestamps = [c.timestamp for c in ordered]
    if timestamps != sorted(timestamps) or len(set(timestamps)) != len(timestamps):
        return []
    # Exclude every candle that has not fully closed. Never infer closure from list position.
    return [c for c in ordered if c.timestamp + timeframe_ms <= int(now_ms)]


def detect_extreme_cross(
    symbol: str,
    candles: Sequence[Candle],
    now_ms: int,
    config: MacdConfig = MacdConfig(),
) -> Optional[MacdEvent]:
    """Detect the most recent eligible closed-candle MACD line/signal crossover.

    The historical ATR-normalized percentile is retained as event context. Set
    ``require_extreme`` to keep the legacy strict extreme-only filter; production
    discovery can record every crossover and let institutional analysis qualify it.
    The threshold uses prior observations only, excluding the cross candle.
    """
    config.validate()
    closed = _validate_candles(candles, now_ms, config.timeframe_ms)
    required = max(config.extreme_lookback + config.slow + config.signal + 3, config.min_history)
    if len(closed) < required:
        return None
    if int(now_ms) - (closed[-1].timestamp + config.timeframe_ms) > config.max_cross_age_bars * config.timeframe_ms:
        return None

    closes = [c.close for c in closed]
    macd_fast = _ema(closes, config.fast)
    macd_slow = _ema(closes, config.slow)
    if not macd_fast or not macd_slow:
        return None
    macd = [float("nan")] * len(closed)
    for i in range(len(closed)):
        if isfinite(macd_fast[i]) and isfinite(macd_slow[i]):
            macd[i] = macd_fast[i] - macd_slow[i]
    valid_macd = [v for v in macd if isfinite(v)]
    signal_compact = _ema(valid_macd, config.signal)
    signal = [float("nan")] * (len(macd) - len(signal_compact)) + signal_compact
    atr = _rolling_mean(_true_ranges(closed), 14)
    normalized = [
        (macd[i] / atr[i]) if isfinite(macd[i]) and isfinite(atr[i]) and atr[i] > 0 else float("nan")
        for i in range(len(closed))
    ]
    hist = [macd[i] - signal[i] if isfinite(macd[i]) and isfinite(signal[i]) else float("nan")
            for i in range(len(closed))]

    # Scan recent closed candles, not only the newest one. The scanner rotates
    # symbols, so a valid cross must survive a delayed scan for a bounded window.
    min_index = max(1, len(closed) - config.max_cross_age_bars - 1)
    for i in range(len(closed) - 1, min_index - 1, -1):
        if not all(isfinite(v) for v in (
            macd[i - 1], macd[i], signal[i - 1], signal[i],
            normalized[i], hist[i],
        )):
            continue
        bullish = macd[i - 1] <= signal[i - 1] and macd[i] > signal[i]
        bearish = macd[i - 1] >= signal[i - 1] and macd[i] < signal[i]
        if not bullish and not bearish:
            continue
        cross_ts = closed[i].timestamp
        if int(now_ms) - (cross_ts + config.timeframe_ms) > config.max_cross_age_bars * config.timeframe_ms:
            continue

        # Only observations strictly before the cross are eligible.
        sample_start = max(0, i - config.extreme_lookback)
        history = [normalized[j] for j in range(sample_start, i) if isfinite(normalized[j])]
        if len(history) < config.min_history:
            continue
        tail = config.extreme_tail
        lower = _percentile(history, tail)
        upper = _percentile(history, 1.0 - tail)
        current = normalized[i]
        extreme_confirmed = current <= lower if bullish else current >= upper
        if config.require_extreme and not extreme_confirmed:
            continue

        side = Side.BUY if bullish else Side.SELL
        digest = sha256(f"{symbol}|{side.value}|{cross_ts}".encode()).hexdigest()[:24]
        rank = sum(1 for value in history if value <= current) / len(history)
        return MacdEvent(
            event_id=digest,
            symbol=str(symbol),
            side=side,
            cross_timestamp=cross_ts,
            macd_atr=current,
            signal_atr=signal[i] / atr[i],
            histogram_atr=hist[i] / atr[i],
            extreme_threshold=lower if bullish else upper,
            extreme_percentile=rank,
            reasons=(
                "closed_candle_cross", "macd_normalized_by_atr",
                "historical_extreme_confirmed" if extreme_confirmed else "historical_extreme_not_confirmed",
            ),
            extreme_confirmed=bool(extreme_confirmed),
        )
    return None


def evaluate_institutional_location(
    event: MacdEvent,
    zone: Optional[Zone],
    candles: Sequence[Candle],
    now_ms: int,
    atr: float,
    *,
    timeframe_ms: int = 900_000,
    max_distance_atr: float = 1.5,
    max_event_age_bars: int = 4,
    min_displacement_atr: float = 1.0,
    min_volume_ratio: float = 0.80,
    min_wick_ratio: float = 0.35,
    max_prior_touches: int = 1,
) -> InstitutionalResult:
    """Evaluate causal zone, retest and a closed rejection candle; never places orders."""
    closed = _validate_candles(candles, now_ms, timeframe_ms)
    if not closed or not isfinite(atr) or atr <= 0:
        return InstitutionalResult(SetupState.REJECTED, "invalid_or_unclosed_market_data", event.side)
    if not isinstance(max_event_age_bars, int) or max_event_age_bars < 1:
        return InstitutionalResult(SetupState.REJECTED, "invalid_event_age_limit", event.side)
    if now_ms - (event.cross_timestamp + timeframe_ms) > max_event_age_bars * timeframe_ms:
        return InstitutionalResult(SetupState.EXPIRED, "macd_cross_event_expired", event.side)
    if zone is None or not zone.valid:
        return InstitutionalResult(SetupState.WAITING_FOR_RETEST, "no_valid_institutional_zone", event.side)
    if not (0 < zone.low < zone.high and zone.invalidation_price > 0):
        return InstitutionalResult(SetupState.REJECTED, "malformed_zone", event.side)
    if zone.available_timestamp > event.cross_timestamp:
        return InstitutionalResult(SetupState.REJECTED, "zone_not_causal_at_cross", event.side)
    expected = {"BUY": {"ORDER_BLOCK", "FVG", "SUPPORT"},
                "SELL": {"ORDER_BLOCK", "FVG", "RESISTANCE"}}[event.side.value]
    if zone.kind not in expected:
        return InstitutionalResult(SetupState.REJECTED, "zone_side_mismatch", event.side)
    if zone.displacement_atr < min_displacement_atr:
        return InstitutionalResult(SetupState.REJECTED, "weak_zone_displacement", event.side)
    if zone.volume_ratio < min_volume_ratio:
        return InstitutionalResult(SetupState.REJECTED, "weak_zone_volume", event.side)
    if not zone.structure_confirmed:
        return InstitutionalResult(SetupState.REJECTED, "zone_structure_unconfirmed", event.side)
    if zone.touches_before_retest > max_prior_touches:
        return InstitutionalResult(SetupState.REJECTED, "zone_overused", event.side)

    # Invalidation is direction-aware and based on completed closes, not intrabar wicks.
    post_cross = [c for c in closed if c.timestamp > event.cross_timestamp]
    if event.side == Side.BUY and any(c.close < zone.invalidation_price for c in post_cross):
        return InstitutionalResult(SetupState.INVALIDATED, "bullish_zone_invalidated", event.side)
    if event.side == Side.SELL and any(c.close > zone.invalidation_price for c in post_cross):
        return InstitutionalResult(SetupState.INVALIDATED, "bearish_zone_invalidated", event.side)
    if not post_cross:
        return InstitutionalResult(SetupState.WAITING_FOR_RETEST, "waiting_for_post_cross_candle", event.side)

    last = post_cross[-1]
    overlaps = last.low <= zone.high and last.high >= zone.low
    if not overlaps:
        distance = max(zone.low - last.close, 0.0, last.close - zone.high) / atr
        state = SetupState.WAITING_FOR_RETEST if distance <= max_distance_atr else SetupState.EXPIRED
        reason = "waiting_for_zone_retest" if state == SetupState.WAITING_FOR_RETEST else "price_too_far_from_zone"
        return InstitutionalResult(state, reason, event.side, zone.kind, distance)

    candle_range = last.high - last.low
    if candle_range <= 0:
        return InstitutionalResult(SetupState.WAITING_FOR_REJECTION, "zero_range_retest_candle", event.side, zone.kind)
    if event.side == Side.BUY:
        wick = min(last.open, last.close) - last.low
        close_location = (last.close - last.low) / candle_range
        directional = last.close > last.open and last.close > zone.low
    else:
        wick = last.high - max(last.open, last.close)
        close_location = (last.high - last.close) / candle_range
        directional = last.close < last.open and last.close < zone.high
    wick_ratio = max(0.0, wick / candle_range)
    if not directional or wick_ratio < min_wick_ratio or close_location < 0.65:
        return InstitutionalResult(SetupState.WAITING_FOR_REJECTION, "retest_without_directional_rejection",
                                   event.side, zone.kind, 0.0)
    rejection = RejectionEvidence(last.timestamp, event.side, wick_ratio, close_location, directional)
    return InstitutionalResult(
        SetupState.SCALP_READY, "causal_zone_retest_and_closed_rejection_confirmed",
        event.side, zone.kind, 0.0, rejection,
        ("macd_extreme_cross", "causal_institutional_zone", "post_cross_retest",
         "closed_directional_rejection"),
    )



@dataclass(frozen=True)
class RiskSizedOrder:
    """Research sizing output; does not submit or authorize an exchange order."""
    wallet_balance: float
    margin_cap: float
    leverage: int
    target_risk_usdt: float
    risk_budget_usdt: float
    notional: float
    required_margin: float
    quantity: float
    estimated_stop_loss: float
    binding_constraint: str


def calculate_risk_sized_order(
    *,
    wallet_balance: float,
    entry_price: float,
    stop_price: float,
    side: Side,
    contract_size: float = 1.0,
    leverage: int = 20,
    margin_allocation_pct: float = 20.0,
    target_risk_usdt: Optional[float] = None,
    hard_risk_cap_usdt: Optional[float] = None,
    max_risk_pct: float = 1.5,
    stop_execution_buffer_pct: float = 0.05,
) -> RiskSizedOrder:
    """Size to a compounding 1.5% wallet-equity risk budget.

    No fixed-dollar ceiling is applied by default: the budget grows and shrinks
    with the supplied equity. ``hard_risk_cap_usdt`` and ``target_risk_usdt`` are
    optional lower ceilings for controlled experiments only. Production sizing
    remains owned by ggp_position_sizing.calculate_position_size.
    The structural stop is never tightened to force use of the margin allocation.
    """
    values = (wallet_balance, entry_price, stop_price, contract_size, max_risk_pct)
    if not all(isfinite(float(v)) and float(v) > 0 for v in values):
        raise ValueError("sizing_inputs_must_be_finite_positive")
    if hard_risk_cap_usdt is not None and (
        not isfinite(float(hard_risk_cap_usdt)) or float(hard_risk_cap_usdt) <= 0
    ):
        raise ValueError("hard_risk_cap_must_be_finite_positive")
    if side not in (Side.BUY, Side.SELL):
        raise ValueError("invalid_side")
    if side == Side.BUY and stop_price >= entry_price:
        raise ValueError("buy_stop_must_be_below_entry")
    if side == Side.SELL and stop_price <= entry_price:
        raise ValueError("sell_stop_must_be_above_entry")
    if leverage != 20:
        raise ValueError("policy_requires_20x_leverage")
    if not (0 < margin_allocation_pct <= 20.0):
        raise ValueError("margin_allocation_must_be_between_zero_and_20_percent")
    if not (0 < max_risk_pct <= 1.5):
        raise ValueError("max_risk_pct_must_not_exceed_1_5_percent")
    if not (0 <= stop_execution_buffer_pct <= 0.5):
        raise ValueError("invalid_stop_execution_buffer")
    margin_cap = wallet_balance * margin_allocation_pct / 100.0
    risk_budget = wallet_balance * max_risk_pct / 100.0
    if hard_risk_cap_usdt is not None:
        risk_budget = min(risk_budget, float(hard_risk_cap_usdt))
    if target_risk_usdt is not None:
        if not isfinite(float(target_risk_usdt)) or float(target_risk_usdt) <= 0:
            raise ValueError("target_risk_must_be_finite_positive")
        risk_budget = min(risk_budget, float(target_risk_usdt))
    effective_distance = abs(entry_price - stop_price) + entry_price * stop_execution_buffer_pct / 100.0
    if effective_distance <= 0:
        raise ValueError("invalid_effective_stop_distance")
    notional_by_margin = margin_cap * leverage
    notional_by_risk = risk_budget * entry_price / effective_distance
    notional = min(notional_by_margin, notional_by_risk)
    margin = notional / leverage
    quantity = notional / (entry_price * contract_size)
    estimated_loss = quantity * contract_size * effective_distance
    binding = "RISK_CAP" if notional_by_risk < notional_by_margin else "MARGIN_CAP"
    if not all(isfinite(v) and v > 0 for v in (notional, margin, quantity, estimated_loss)):
        raise ValueError("calculated_order_size_invalid")
    if margin > margin_cap * 1.000001 or estimated_loss > risk_budget * 1.000001:
        raise ValueError("calculated_order_exceeds_policy")
    return RiskSizedOrder(
        wallet_balance=wallet_balance, margin_cap=margin_cap, leverage=leverage,
        target_risk_usdt=(float(target_risk_usdt) if target_risk_usdt is not None else risk_budget), risk_budget_usdt=risk_budget,
        notional=notional, required_margin=margin, quantity=quantity,
        estimated_stop_loss=estimated_loss, binding_constraint=binding,
    )


def validate_rounded_risk_order(
    *, quantity: float, entry_price: float, stop_price: float,
    contract_size: float, leverage: int, margin_cap: float,
    risk_budget_usdt: float, side: Side, stop_execution_buffer_pct: float = 0.05,
) -> tuple[float, float]:
    """Re-check exchange-rounded quantity; reject rather than silently exceed caps."""
    values = (quantity, entry_price, contract_size, margin_cap, risk_budget_usdt)
    if not all(isfinite(float(v)) and float(v) > 0 for v in values):
        raise ValueError("rounded_order_inputs_invalid")
    if leverage != 20:
        raise ValueError("policy_requires_20x_leverage")
    if not isfinite(float(stop_execution_buffer_pct)) or not (0 <= stop_execution_buffer_pct <= 0.5):
        raise ValueError("invalid_stop_execution_buffer")
    if side == Side.BUY and stop_price >= entry_price:
        raise ValueError("buy_stop_must_be_below_entry")
    if side == Side.SELL and stop_price <= entry_price:
        raise ValueError("sell_stop_must_be_above_entry")
    effective_distance = abs(entry_price - stop_price) + entry_price * stop_execution_buffer_pct / 100.0
    margin = quantity * contract_size * entry_price / leverage
    loss = quantity * contract_size * effective_distance
    if margin > margin_cap * 1.000001:
        raise ValueError("rounded_quantity_exceeds_margin_cap")
    if loss > risk_budget_usdt * 1.000001:
        raise ValueError("rounded_quantity_exceeds_stop_risk_cap")
    return margin, loss


def assess_trend_promotion(
    side: Side,
    *,
    bos_confirmed: bool,
    adx: float,
    adx_rising: bool,
    di_aligned: bool,
    follow_through_closed: bool,
    min_adx: float = 20.0,
) -> tuple[SetupState, str]:
    """Promote an existing scalp state only; this function never authorizes another order."""
    if not all(isfinite(float(v)) for v in (adx, min_adx)):
        return SetupState.SCALP_READY, "invalid_trend_metrics"
    if bos_confirmed and adx >= min_adx and adx_rising and di_aligned and follow_through_closed:
        return SetupState.TREND_CONFIRMED, "trend_structure_and_strength_confirmed"
    if bos_confirmed or adx >= min_adx or follow_through_closed:
        return SetupState.TREND_CANDIDATE, "trend_evidence_incomplete"
    return SetupState.SCALP_READY, "remain_in_scalp_mode"


@dataclass
class EventLedger:
    """Bounded in-memory dedupe ledger; persistence is deliberately left to integration."""
    max_items: int = 5000
    _seen: dict[str, int] = field(default_factory=dict)

    def consume(self, event_id: str, timestamp: int) -> bool:
        if not event_id:
            return False
        if event_id in self._seen:
            return False
        self._seen[event_id] = int(timestamp)
        if len(self._seen) > self.max_items:
            oldest = sorted(self._seen.items(), key=lambda item: item[1])[:len(self._seen) - self.max_items]
            for key, _ in oldest:
                self._seen.pop(key, None)
        return True
