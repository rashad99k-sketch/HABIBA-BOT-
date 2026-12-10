"""Focused tests for strict live-margin quantity reconciliation."""
import pytest

from ggp_position_sizing import (
    POLICY_LEVERAGE,
    STRONG_TRADE_ALLOCATION_PCT,
    TRADE_ALLOCATION_PCT,
    reconcile_execution_quantity,
)


def precision_2(value):
    return f"{value:.2f}"


def test_live_price_rise_reduces_quantity_to_approved_margin_cap():
    qty, margin = reconcile_execution_quantity(
        quantity=10.0, price=100.02, contract_size=1.0, leverage=20,
        margin_cap_usdt=50.0, amount_to_precision=precision_2,
    )
    assert qty == pytest.approx(9.99)
    assert margin <= 50.0


def test_live_price_fall_keeps_original_quantity():
    qty, margin = reconcile_execution_quantity(
        quantity=10.0, price=99.90, contract_size=1.0, leverage=20,
        margin_cap_usdt=50.0, amount_to_precision=precision_2,
    )
    assert qty == pytest.approx(10.0)
    assert margin == pytest.approx(49.95)


def test_precision_rounding_up_is_stepped_down_until_strictly_under_cap():
    qty, margin = reconcile_execution_quantity(
        quantity=10.01, price=100.01, contract_size=1.0, leverage=20,
        margin_cap_usdt=50.0, amount_to_precision=precision_2,
    )
    assert qty == pytest.approx(9.99)
    assert margin <= 50.0


def test_contract_size_is_included_in_margin_calculation():
    qty, margin = reconcile_execution_quantity(
        quantity=2.0, price=100.0, contract_size=5.0, leverage=20,
        margin_cap_usdt=50.0, amount_to_precision=precision_2,
    )
    assert qty == pytest.approx(2.0)
    assert margin == pytest.approx(50.0)


def test_rejects_quantity_below_exchange_minimum_amount():
    with pytest.raises(ValueError, match="minimum amount"):
        reconcile_execution_quantity(
            quantity=10.0, price=100.02, contract_size=1.0, leverage=20,
            margin_cap_usdt=49.0, amount_to_precision=precision_2,
            min_amount=9.9,
        )


def test_rejects_quantity_below_exchange_minimum_cost():
    with pytest.raises(ValueError, match="minimum cost"):
        reconcile_execution_quantity(
            quantity=1.0, price=100.0, contract_size=1.0, leverage=20,
            margin_cap_usdt=4.0, amount_to_precision=precision_2,
            min_cost=100.0,
        )


@pytest.mark.parametrize("kwargs", [
    {"price": float("nan")},
    {"contract_size": 0.0},
    {"margin_cap_usdt": float("inf")},
    {"min_amount": -1.0},
    {"min_cost": float("nan")},
])
def test_invalid_values_or_exchange_metadata_fail_closed(kwargs):
    args = dict(
        quantity=1.0, price=100.0, contract_size=1.0, leverage=20,
        margin_cap_usdt=10.0, amount_to_precision=precision_2,
    )
    args.update(kwargs)
    with pytest.raises(ValueError):
        reconcile_execution_quantity(**args)


def test_allocation_and_leverage_policy_are_unchanged():
    assert POLICY_LEVERAGE == 20
    assert TRADE_ALLOCATION_PCT == 0.50
    assert STRONG_TRADE_ALLOCATION_PCT == 0.60
