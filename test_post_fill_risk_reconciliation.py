import math
import pytest

from ggp_position_sizing import (
    POLICY_LEVERAGE,
    TRADE_ALLOCATION_PCT,
    calculate_position_size,
    calculate_stop_risk,
    select_conservative_execution_prices,
    size_for_conservative_execution,
    validate_execution_size,
)


def test_shared_stop_risk_formula_applies_execution_buffer_once():
    result = calculate_stop_risk(
        side="BUY", entry_price=100.0, stop_price=99.0, quantity=2.0,
        contract_size=1.0, risk_basis_usdt=40.0,
        stop_execution_buffer_pct=0.10,
    )
    assert result.stop_distance == pytest.approx(1.0)
    assert result.execution_buffer == pytest.approx(0.1)
    assert result.effective_stop_distance == pytest.approx(1.1)
    assert result.estimated_loss_usdt == pytest.approx(2.2)
    assert result.risk_pct == pytest.approx(5.5)


@pytest.mark.parametrize(
    "side,entry,stop,qty,expected",
    [
        ("BUY", 100.0, 99.0, 2.0, 2.2),
        ("SELL", 100.0, 101.0, 2.0, 2.2),
    ],
)
def test_same_stop_risk_formula_is_direction_symmetric(side, entry, stop, qty, expected):
    result = calculate_stop_risk(
        side=side, entry_price=entry, stop_price=stop, quantity=qty,
        contract_size=1.0, risk_basis_usdt=100.0,
        stop_execution_buffer_pct=0.10,
    )
    assert result.estimated_loss_usdt == pytest.approx(expected)


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(side="BUY", entry_price=100, stop_price=100, quantity=1, contract_size=1, risk_basis_usdt=10),
        dict(side="SELL", entry_price=100, stop_price=99, quantity=1, contract_size=1, risk_basis_usdt=10),
        dict(side="BUY", entry_price=float("nan"), stop_price=99, quantity=1, contract_size=1, risk_basis_usdt=10),
        dict(side="BUY", entry_price=100, stop_price=99, quantity=0, contract_size=1, risk_basis_usdt=10),
    ],
)
def test_stop_risk_helper_fails_closed_for_invalid_inputs(kwargs):
    with pytest.raises(ValueError):
        calculate_stop_risk(**kwargs)


def test_conservative_prices_are_side_aware_and_margin_uses_highest_price():
    buy_risk, buy_margin = select_conservative_execution_prices(
        side="BUY", reference_price=100, simulated_vwap=100.4, worst_consumed_price=101
    )
    sell_risk, sell_margin = select_conservative_execution_prices(
        side="SELL", reference_price=100, simulated_vwap=99.6, worst_consumed_price=99
    )
    assert buy_risk == pytest.approx(101)
    assert buy_margin == pytest.approx(101)
    assert sell_risk == pytest.approx(99)
    assert sell_margin == pytest.approx(100)


@pytest.mark.parametrize(
    "side,reference,vwap,worst,stop",
    [
        ("BUY", 4.884, 4.887, 4.890, 4.800),
        ("SELL", 4.884, 4.881, 4.878, 4.970),
    ],
)
def test_conservative_sizer_caps_quantity_for_adverse_consumed_price(side, reference, vwap, worst, stop):
    initial = calculate_position_size(
        classification="TREND", available_balance=12.0, entry_price=reference,
        stop_price=stop, side=side, leverage=POLICY_LEVERAGE,
        contract_size=1.0, stop_execution_buffer_pct=0.05,
        risk_on_allocated_margin=True, target_risk_pct=5.0, max_risk_pct=5.0,
    )
    adjusted = size_for_conservative_execution(
        classification="TREND", available_balance=12.0, current_quantity=initial.quantity,
        reference_price=reference, simulated_vwap=vwap, worst_consumed_price=worst,
        stop_price=stop, side=side, leverage=POLICY_LEVERAGE, contract_size=1.0,
        stop_execution_buffer_pct=0.05, target_risk_pct=5.0, max_risk_pct=5.0,
        risk_tier="RISK_5", risk_tier_reason="regression",
    )
    assert adjusted.max_quantity <= initial.quantity + 1e-12
    assert adjusted.risk_metrics.risk_pct <= 5.0 + 1e-8
    assert adjusted.required_margin <= 12.0 * TRADE_ALLOCATION_PCT + 1e-8


def test_etc_like_adverse_fill_that_would_breach_is_sized_down_before_submission():
    # The original event did not include its stop/quantity; this is a synthetic,
    # explicit regression fixture using the reported 4.884 reference price.
    reference = 4.884
    stop = 4.800
    balance = 12.0
    initial = calculate_position_size(
        classification="TREND", available_balance=balance, entry_price=reference,
        stop_price=stop, side="BUY", leverage=POLICY_LEVERAGE, contract_size=1.0,
        stop_execution_buffer_pct=0.05, risk_on_allocated_margin=True,
        target_risk_pct=5.0, max_risk_pct=5.0,
    )
    adverse_fill = 4.890
    would_breach = calculate_stop_risk(
        side="BUY", entry_price=adverse_fill, stop_price=stop,
        quantity=initial.quantity, contract_size=1.0,
        risk_basis_usdt=initial.target_margin, stop_execution_buffer_pct=0.05,
    )
    assert would_breach.risk_pct > 5.0

    adjusted = size_for_conservative_execution(
        classification="TREND", available_balance=balance, current_quantity=initial.quantity,
        reference_price=reference, simulated_vwap=4.887,
        worst_consumed_price=adverse_fill, stop_price=stop, side="BUY",
        leverage=POLICY_LEVERAGE, contract_size=1.0,
        stop_execution_buffer_pct=0.05, target_risk_pct=5.0, max_risk_pct=5.0,
        risk_tier="RISK_5", risk_tier_reason="etc-adverse-fill-regression",
    )
    assert adjusted.max_quantity < initial.quantity
    assert adjusted.risk_metrics.risk_pct <= 5.0 + 1e-8


def test_execution_size_check_uses_same_canonical_stop_risk():
    args = dict(
        side="BUY", quantity=2.0, price=100.0, contract_size=1.0,
        stop_price=99.0, leverage=POLICY_LEVERAGE, margin_cap_usdt=20.0,
        stop_execution_buffer_pct=0.10, sizing_balance_usdt=40.0,
        max_risk_pct=7.0,
    )
    checked = validate_execution_size(**args)
    expected = calculate_stop_risk(
        side="BUY", entry_price=100.0, stop_price=99.0, quantity=2.0,
        contract_size=1.0, risk_basis_usdt=40.0,
        stop_execution_buffer_pct=0.10,
    )
    assert checked.estimated_stop_loss == pytest.approx(expected.estimated_loss_usdt)
    assert checked.estimated_risk_pct == pytest.approx(expected.risk_pct)


def test_conservative_sizer_rejects_worst_price_through_structural_stop():
    with pytest.raises(ValueError):
        size_for_conservative_execution(
            classification="TREND", available_balance=100.0, current_quantity=1.0,
            reference_price=97.0, simulated_vwap=96.95, worst_consumed_price=96.9,
            stop_price=98.0, side="BUY", leverage=POLICY_LEVERAGE, contract_size=1.0,
            stop_execution_buffer_pct=0.05, target_risk_pct=5.0, max_risk_pct=5.0,
            risk_tier="RISK_5", risk_tier_reason="invalid-stop-geometry",
        )



def test_post_fill_risk_can_be_measured_even_after_stop_geometry_is_crossed():
    # A fill beyond the structural stop is not a valid new entry geometry,
    # but post-fill diagnostics must still calculate exposure so safety close can run.
    with pytest.raises(ValueError):
        calculate_stop_risk(
            side="BUY", entry_price=97.0, stop_price=98.0, quantity=1.0,
            contract_size=1.0, risk_basis_usdt=40.0,
        )
    measured = calculate_stop_risk(
        side="BUY", entry_price=97.0, stop_price=98.0, quantity=1.0,
        contract_size=1.0, risk_basis_usdt=40.0,
        validate_geometry=False,
    )
    assert measured.estimated_loss_usdt > 0
    assert measured.risk_pct > 0
