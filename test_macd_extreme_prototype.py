import math
import pytest

from macd_extreme_prototype import (
    Candle, EventLedger, InstitutionalResult, MacdConfig, MacdEvent,
    RejectionEvidence, SetupState, Side, Zone, assess_trend_promotion,
    detect_extreme_cross, evaluate_institutional_location,
)


TF = 900_000


def _synthetic_cross(side: Side):
    closes = [100.0 + 0.03 * math.sin(i * 0.4) for i in range(260)]
    multiplier = 0.985 if side == Side.BUY else 1.015
    slow_multiplier = 0.999 if side == Side.BUY else 1.001
    for _ in range(15):
        closes.append(closes[-1] * multiplier)
    slow_bars = 8 if side == Side.BUY else 9
    for _ in range(slow_bars):
        closes.append(closes[-1] * slow_multiplier)
    candles = []
    for i, close in enumerate(closes):
        op = closes[i - 1] if i else close
        high = max(op, close) * 1.002
        low = min(op, close) * 0.998
        candles.append(Candle(i * TF, op, high, low, close, 1000.0 + i))
    return candles


def _event(side=Side.BUY, timestamp=0):
    return MacdEvent(
        event_id=f"event-{side.value}-{timestamp}",
        symbol="TEST/USDT:USDT",
        side=side,
        cross_timestamp=timestamp,
        macd_atr=-2.0 if side == Side.BUY else 2.0,
        signal_atr=-1.8 if side == Side.BUY else 1.8,
        histogram_atr=0.2 if side == Side.BUY else -0.2,
        extreme_threshold=-1.0 if side == Side.BUY else 1.0,
        extreme_percentile=0.05 if side == Side.BUY else 0.95,
    )


def _zone(side=Side.BUY, **overrides):
    data = dict(
        kind="ORDER_BLOCK" if side == Side.BUY else "ORDER_BLOCK",
        low=99.0,
        high=101.0,
        available_timestamp=0,
        invalidation_price=98.0 if side == Side.BUY else 102.0,
        displacement_atr=1.5,
        volume_ratio=1.1,
        structure_confirmed=True,
        valid=True,
        touches_before_retest=0,
    )
    data.update(overrides)
    return Zone(**data)


def _retest_candle(side=Side.BUY, timestamp=TF, close_override=None):
    if side == Side.BUY:
        op, high, low, close = 100.0, 102.0, 98.0, 101.8
    else:
        op, high, low, close = 100.0, 102.0, 98.0, 98.2
    if close_override is not None:
        close = close_override
    return Candle(timestamp, op, high, low, close, 1200.0)


@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
def test_detects_extreme_macd_cross_on_closed_candle(side):
    candles = _synthetic_cross(side)
    event = detect_extreme_cross(
        "TEST/USDT:USDT", candles, candles[-1].timestamp + TF,
        MacdConfig(extreme_lookback=240, min_history=80),
    )
    assert event is not None
    assert event.side == side
    assert event.cross_timestamp == candles[-1].timestamp
    if side == Side.BUY:
        assert event.macd_atr < 0 and event.signal_atr < 0
        assert event.extreme_percentile <= 0.15
    else:
        assert event.macd_atr > 0 and event.signal_atr > 0
        assert event.extreme_percentile >= 0.85
    assert "historical_extreme_confirmed" in event.reasons


def test_does_not_use_forming_candle():
    candles = _synthetic_cross(Side.BUY)
    event = detect_extreme_cross(
        "TEST/USDT:USDT", candles, candles[-1].timestamp + TF - 1,
        MacdConfig(extreme_lookback=240, min_history=80),
    )
    assert event is None


def test_rejects_stale_market_data():
    candles = _synthetic_cross(Side.BUY)
    event = detect_extreme_cross(
        "TEST/USDT:USDT", candles, candles[-1].timestamp + 6 * TF,
        MacdConfig(extreme_lookback=240, min_history=80, max_cross_age_bars=4),
    )
    assert event is None


def test_flat_market_does_not_create_cross():
    candles = [
        Candle(i * TF, 100, 100.1, 99.9, 100, 1000)
        for i in range(300)
    ]
    assert detect_extreme_cross(
        "TEST/USDT:USDT", candles, candles[-1].timestamp + TF,
        MacdConfig(extreme_lookback=240, min_history=80),
    ) is None


def test_rejects_unsorted_or_duplicate_candles():
    candles = _synthetic_cross(Side.BUY)
    bad = candles[:-1] + [candles[-2]]
    assert detect_extreme_cross(
        "TEST/USDT:USDT", bad, candles[-1].timestamp + TF,
        MacdConfig(extreme_lookback=240, min_history=80),
    ) is None


def test_invalid_config_fails_closed():
    with pytest.raises(ValueError):
        detect_extreme_cross("X", [], 0, MacdConfig(fast=26, slow=12))


def test_valid_zone_and_closed_rejection_produce_scalp_ready():
    event = _event()
    candle = _retest_candle()
    result = evaluate_institutional_location(
        event, _zone(), [candle], 2 * TF, atr=1.0, timeframe_ms=TF,
    )
    assert result.state == SetupState.SCALP_READY
    assert result.rejection is not None
    assert result.rejection.timestamp > event.cross_timestamp


def test_zone_created_after_cross_is_rejected_as_non_causal():
    result = evaluate_institutional_location(
        _event(), _zone(available_timestamp=1),
        [_retest_candle()], 2 * TF, atr=1.0, timeframe_ms=TF,
    )
    assert result.state == SetupState.REJECTED
    assert result.reason == "zone_not_causal_at_cross"


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"displacement_atr": 0.2}, "weak_zone_displacement"),
        ({"volume_ratio": 0.2}, "weak_zone_volume"),
        ({"structure_confirmed": False}, "zone_structure_unconfirmed"),
        ({"touches_before_retest": 4}, "zone_overused"),
        ({"valid": False}, "no_valid_institutional_zone"),
    ],
)
def test_weak_or_invalid_zone_never_authorizes(overrides, reason):
    zone = _zone(**overrides)
    result = evaluate_institutional_location(
        _event(), zone, [_retest_candle()], 2 * TF, atr=1.0, timeframe_ms=TF,
    )
    assert result.state in {SetupState.REJECTED, SetupState.WAITING_FOR_RETEST}
    assert result.reason == reason


def test_price_far_from_zone_expires_without_chasing():
    candle = Candle(TF, 103.0, 103.5, 102.8, 103.2, 1000)
    result = evaluate_institutional_location(
        _event(), _zone(), [candle], 2 * TF, atr=1.0, timeframe_ms=TF,
    )
    assert result.state == SetupState.EXPIRED
    assert result.reason == "price_too_far_from_zone"


def test_invalidated_zone_cannot_be_used():
    candle = Candle(TF, 98.5, 99.0, 96.0, 97.0, 1000)
    result = evaluate_institutional_location(
        _event(), _zone(), [candle], 2 * TF, atr=1.0, timeframe_ms=TF,
    )
    assert result.state == SetupState.INVALIDATED


def test_retest_without_rejection_waits():
    candle = Candle(TF, 100.0, 101.0, 98.0, 99.5, 1000)
    result = evaluate_institutional_location(
        _event(), _zone(), [candle], 2 * TF, atr=1.0, timeframe_ms=TF,
    )
    assert result.state == SetupState.WAITING_FOR_REJECTION


def test_expired_cross_cannot_authorize_zone_entry():
    result = evaluate_institutional_location(
        _event(), _zone(), [_retest_candle()], 7 * TF, atr=1.0, timeframe_ms=TF,
    )
    assert result.state == SetupState.EXPIRED
    assert result.reason == "macd_cross_event_expired"


def test_trend_promotion_requires_all_confirmations():
    state, reason = assess_trend_promotion(
        Side.BUY, bos_confirmed=True, adx=25, adx_rising=True,
        di_aligned=True, follow_through_closed=True,
    )
    assert state == SetupState.TREND_CONFIRMED


def test_partial_trend_evidence_does_not_promote():
    state, _ = assess_trend_promotion(
        Side.BUY, bos_confirmed=True, adx=18, adx_rising=False,
        di_aligned=False, follow_through_closed=False,
    )
    assert state == SetupState.TREND_CANDIDATE


def test_no_trend_evidence_keeps_scalp_mode():
    state, _ = assess_trend_promotion(
        Side.SELL, bos_confirmed=False, adx=14, adx_rising=False,
        di_aligned=False, follow_through_closed=False,
    )
    assert state == SetupState.SCALP_READY


def test_event_ledger_deduplicates_and_bounds():
    ledger = EventLedger(max_items=2)
    assert ledger.consume("a", 1) is True
    assert ledger.consume("a", 2) is False
    assert ledger.consume("b", 3) is True
    assert ledger.consume("c", 4) is True
    assert len(ledger._seen) == 2
    assert ledger.consume("", 5) is False


@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
def test_risk_sizing_respects_margin_and_dollar_risk_caps(side):
    from macd_extreme_prototype import calculate_risk_sized_order
    entry = 100.0
    stop = 99.70 if side == Side.BUY else 100.30
    result = calculate_risk_sized_order(
        wallet_balance=43.61, entry_price=entry, stop_price=stop,
        side=side, contract_size=1.0,
    )
    assert result.margin_cap == pytest.approx(8.722)
    assert result.required_margin <= result.margin_cap
    assert result.risk_budget_usdt == pytest.approx(43.61 * 0.015)
    assert result.estimated_stop_loss <= result.risk_budget_usdt + 1e-9
    assert result.leverage == 20


def test_small_wallet_risk_is_capped_by_percentage():
    from macd_extreme_prototype import calculate_risk_sized_order
    result = calculate_risk_sized_order(
        wallet_balance=15.0, entry_price=100.0, stop_price=99.0,
        side=Side.BUY,
    )
    assert result.risk_budget_usdt == pytest.approx(0.225)
    assert result.estimated_stop_loss <= 0.225 + 1e-9
    assert result.required_margin <= 3.0


def test_wide_structural_stop_reduces_margin_not_stop_distance():
    from macd_extreme_prototype import calculate_risk_sized_order
    result = calculate_risk_sized_order(
        wallet_balance=43.61, entry_price=100.0, stop_price=97.0,
        side=Side.BUY,
    )
    assert result.binding_constraint == "RISK_CAP"
    assert result.required_margin < 8.722
    assert result.estimated_stop_loss <= result.risk_budget_usdt + 1e-9


def test_tight_stop_can_use_margin_cap_without_exceeding_risk():
    from macd_extreme_prototype import calculate_risk_sized_order
    result = calculate_risk_sized_order(
        wallet_balance=43.61, entry_price=100.0, stop_price=99.99,
        side=Side.BUY,
    )
    assert result.binding_constraint == "MARGIN_CAP"
    assert result.required_margin == pytest.approx(8.722)
    assert result.estimated_stop_loss <= result.risk_budget_usdt


def test_exchange_rounded_quantity_rejects_margin_cap_independently():
    from macd_extreme_prototype import validate_rounded_risk_order
    with pytest.raises(ValueError, match="rounded_quantity_exceeds_margin_cap"):
        validate_rounded_risk_order(
            quantity=2.0, entry_price=100.0, stop_price=99.0,
            contract_size=1.0, leverage=20, margin_cap=9.0,
            risk_budget_usdt=5.0, side=Side.BUY,
        )


def test_exchange_rounded_quantity_rejects_stop_risk_cap_independently():
    from macd_extreme_prototype import validate_rounded_risk_order
    with pytest.raises(ValueError, match="rounded_quantity_exceeds_stop_risk_cap"):
        validate_rounded_risk_order(
            quantity=2.0, entry_price=100.0, stop_price=99.0,
            contract_size=1.0, leverage=20, margin_cap=11.0,
            risk_budget_usdt=0.50, side=Side.BUY,
        )


def test_wrong_leverage_is_rejected_by_risk_sizing():
    from macd_extreme_prototype import calculate_risk_sized_order
    with pytest.raises(ValueError, match="20x"):
        calculate_risk_sized_order(
            wallet_balance=43.61, entry_price=100.0, stop_price=99.0,
            side=Side.BUY, leverage=10,
        )


def test_event_age_is_configurable_and_enforced():
    event = _event(timestamp=0)
    result = evaluate_institutional_location(
        event, _zone(), [_retest_candle(timestamp=TF)],
        4 * TF, atr=1.0, timeframe_ms=TF, max_event_age_bars=2,
    )
    assert result.state == SetupState.EXPIRED



def test_risk_budget_compounds_with_equity_without_fixed_dollar_cap():
    from macd_extreme_prototype import calculate_risk_sized_order

    def budget(balance):
        return calculate_risk_sized_order(
            wallet_balance=balance, entry_price=100.0, stop_price=99.0,
            side=Side.BUY,
        ).risk_budget_usdt

    assert budget(15.0) == pytest.approx(0.225)
    assert budget(30.0) == pytest.approx(0.45)
    assert budget(40.0) == pytest.approx(0.60)
    assert budget(50.0) == pytest.approx(0.75)
    assert budget(100.0) == pytest.approx(1.50)


def test_optional_hard_cap_and_target_risk_are_only_experimental_lower_ceilings():
    from macd_extreme_prototype import calculate_risk_sized_order
    result = calculate_risk_sized_order(
        wallet_balance=40.0, entry_price=100.0, stop_price=99.0,
        side=Side.BUY, target_risk_usdt=0.50,
    )
    assert result.risk_budget_usdt == pytest.approx(0.50)
    capped = calculate_risk_sized_order(
        wallet_balance=100.0, entry_price=100.0, stop_price=99.0,
        side=Side.BUY, hard_risk_cap_usdt=0.65,
    )
    assert capped.risk_budget_usdt == pytest.approx(0.65)


def test_invalid_event_age_limit_fails_closed():
    result = evaluate_institutional_location(
        _event(), _zone(), [_retest_candle()], 2 * TF,
        atr=1.0, timeframe_ms=TF, max_event_age_bars=0,
    )
    assert result.state == SetupState.REJECTED
    assert result.reason == "invalid_event_age_limit"


def test_invalid_rounded_order_buffer_is_rejected():
    from macd_extreme_prototype import validate_rounded_risk_order
    with pytest.raises(ValueError, match="invalid_stop_execution_buffer"):
        validate_rounded_risk_order(
            quantity=0.1, entry_price=100.0, stop_price=99.0,
            contract_size=1.0, leverage=20, margin_cap=10.0,
            risk_budget_usdt=0.65, side=Side.BUY,
            stop_execution_buffer_pct=2.0,
        )



def test_standard_macd_cross_above_zero_is_discovered_without_extreme_filter(monkeypatch):
    import macd_extreme_prototype as module

    candles = [
        Candle(i * TF, 100.0, 101.0, 99.0, 100.0, 1000.0)
        for i in range(300)
    ]

    def controlled_ema(values, period):
        if period == 12:
            result = [2.2] * len(values)
            result[-1] = 2.4
            return result
        if period == 26:
            return [2.0] * len(values)
        if period == 9:
            result = [0.25] * len(values)
            result[-1] = 0.3
            return result
        raise AssertionError(f"unexpected EMA period: {period}")

    monkeypatch.setattr(module, "_ema", controlled_ema)
    monkeypatch.setattr(
        module, "_percentile",
        lambda values, percentile: -1_000_000.0 if percentile < 0.5 else 1_000_000.0,
    )

    event = detect_extreme_cross(
        "TEST/USDT:USDT", candles, candles[-1].timestamp + TF,
        MacdConfig(require_extreme=False),
    )
    assert event is not None
    assert event.side == Side.BUY
    assert event.macd_atr > 0
    assert event.extreme_confirmed is False
    assert "historical_extreme_not_confirmed" in event.reasons

    # Legacy/default behavior remains strict when a caller explicitly requires extremes.
    assert detect_extreme_cross(
        "TEST/USDT:USDT", candles, candles[-1].timestamp + TF,
        MacdConfig(require_extreme=True),
    ) is None



def test_macd_cross_is_backfilled_when_scanner_reaches_symbol_after_next_candle(monkeypatch):
    import macd_extreme_prototype as module

    candles = [
        Candle(i * TF, 100.0, 101.0, 99.0, 100.0, 1000.0)
        for i in range(300)
    ]

    def delayed_cross_ema(values, period):
        if period == 12:
            result = [2.2] * len(values)
            result[-2] = 2.4
            result[-1] = 2.35
            return result
        if period == 26:
            return [2.0] * len(values)
        if period == 9:
            result = [0.25] * len(values)
            result[-2] = 0.3
            result[-1] = 0.3
            return result
        raise AssertionError(f"unexpected EMA period: {period}")

    monkeypatch.setattr(module, "_ema", delayed_cross_ema)
    monkeypatch.setattr(
        module, "_percentile",
        lambda values, percentile: -1_000_000.0 if percentile < 0.5 else 1_000_000.0,
    )

    event = detect_extreme_cross(
        "TEST/USDT:USDT", candles, candles[-1].timestamp + TF,
        MacdConfig(require_extreme=False, max_cross_age_bars=4),
    )
    assert event is not None
    assert event.side == Side.BUY
    assert event.cross_timestamp == candles[-2].timestamp
