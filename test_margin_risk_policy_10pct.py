"""Regression tests for the fixed 1.5% balance-based stop-risk budget."""
import pytest
from ggp_position_sizing import (
    POLICY_MAX_TRADE_RISK_PCT,
    calculate_position_size,
    validate_execution_size,
)


@pytest.mark.parametrize("classification", ["TREND", "STRONG"])
def test_wide_stop_is_sized_to_fixed_balance_risk_budget(classification):
    result = calculate_position_size(
        classification=classification, available_balance=100.0,
        entry_price=100.0, stop_price=90.0,
        side="BUY", leverage=20, stop_execution_buffer_pct=0.0,
    )
    assert POLICY_MAX_TRADE_RISK_PCT == pytest.approx(1.5)
    assert result.risk_budget_usdt == pytest.approx(1.5)
    assert result.estimated_loss_at_stop == pytest.approx(1.5)
    assert result.final_notional < result.target_notional
    assert result.margin_required < result.target_margin
    assert result.binding_constraint == "RISK_BUDGET"


def test_wider_stop_reduces_notional_but_preserves_the_same_cash_risk():
    narrow = calculate_position_size(
        classification="TREND", available_balance=100.0,
        entry_price=100.0, stop_price=99.0, side="BUY",
        leverage=20, stop_execution_buffer_pct=0.0)
    wide = calculate_position_size(
        classification="TREND", available_balance=100.0,
        entry_price=100.0, stop_price=98.0, side="BUY",
        leverage=20, stop_execution_buffer_pct=0.0)
    assert wide.quantity < narrow.quantity
    assert wide.estimated_loss_at_stop == pytest.approx(narrow.estimated_loss_at_stop)
    assert wide.estimated_loss_at_stop <= wide.risk_budget_usdt * 1.000001


def test_live_recheck_rejects_stop_loss_above_approved_budget():
    with pytest.raises(ValueError, match="risk budget"):
        validate_execution_size(
            side="BUY", quantity=10.0, price=100.0, contract_size=1.0,
            stop_price=90.0, leverage=20, margin_cap_usdt=50.0,
            stop_execution_buffer_pct=0.0, risk_budget_usdt=1.5,
        )


def test_live_recheck_accepts_quantity_within_both_risk_and_margin_caps():
    check = validate_execution_size(
        side="BUY", quantity=0.15, price=100.0, contract_size=1.0,
        stop_price=90.0, leverage=20, margin_cap_usdt=50.0,
        stop_execution_buffer_pct=0.0, risk_budget_usdt=1.5,
    )
    assert check.required_margin == pytest.approx(0.75)
    assert check.estimated_stop_loss == pytest.approx(1.5)


def test_live_recheck_rejects_margin_over_cap():
    with pytest.raises(ValueError, match="margin"):
        validate_execution_size(
            side="BUY", quantity=10.1, price=100.0, contract_size=1.0,
            stop_price=99.0, leverage=20, margin_cap_usdt=50.0,
            stop_execution_buffer_pct=0.0, risk_budget_usdt=100.0)


def test_live_recheck_rejects_wrong_side_stop_and_non_policy_leverage():
    common = dict(quantity=0.1, price=100.0, contract_size=1.0,
                  stop_price=99.0, margin_cap_usdt=8.0, risk_budget_usdt=1.5)
    with pytest.raises(ValueError, match="below live price"):
        validate_execution_size(side="BUY", leverage=20, **{**common, "stop_price": 101.0})
    with pytest.raises(ValueError, match="exactly 20x"):
        validate_execution_size(side="BUY", leverage=10, **common)


def test_sell_side_and_contract_size_are_accounted_for():
    check = validate_execution_size(
        side="SELL", quantity=0.01, price=100.0, contract_size=10.0,
        stop_price=101.0, leverage=20, margin_cap_usdt=1.0,
        stop_execution_buffer_pct=0.0, risk_budget_usdt=1.5)
    assert check.required_margin == pytest.approx(0.5)
    assert check.estimated_stop_loss == pytest.approx(0.1)


def test_invalid_stop_geometry_is_rejected():
    with pytest.raises(ValueError, match="below entry"):
        calculate_position_size(
            classification="TREND", available_balance=100.0,
            entry_price=100.0, stop_price=100.0, side="BUY", leverage=20)
