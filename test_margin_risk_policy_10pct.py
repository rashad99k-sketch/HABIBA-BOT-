"""Allocated-margin risk policy regression: 5% target, 7% hard cap, fixed 20x."""
import pytest
from ggp_position_sizing import calculate_position_size, validate_execution_size


def test_stop_distance_resizes_position_to_1_5_percent_allocated_margin_risk():
    narrow = calculate_position_size(classification="TREND", available_balance=100,
        entry_price=100, stop_price=99.5, side="BUY", leverage=20, stop_execution_buffer_pct=0)
    wide = calculate_position_size(classification="TREND", available_balance=100,
        entry_price=100, stop_price=90, side="BUY", leverage=20, stop_execution_buffer_pct=0)
    assert narrow.estimated_loss_at_stop == pytest.approx(0.60)
    assert wide.estimated_loss_at_stop == pytest.approx(0.60)
    assert wide.quantity < narrow.quantity
    assert wide.risk_pct_of_balance <= 2.0


def test_live_recheck_enforces_account_risk_cap():
    with pytest.raises(ValueError, match="exceeds allocated-margin risk cap"):
        validate_execution_size(side="BUY", quantity=3, price=100, contract_size=1,
            stop_price=99, leverage=20, margin_cap_usdt=50,
            sizing_balance_usdt=100, max_risk_pct=2.0, stop_execution_buffer_pct=0)


def test_live_recheck_checks_margin_and_stop_direction():
    with pytest.raises(ValueError, match="margin"):
        validate_execution_size(side="BUY", quantity=10.1, price=100, contract_size=1,
            stop_price=99, leverage=20, margin_cap_usdt=50, stop_execution_buffer_pct=0)
    with pytest.raises(ValueError, match="below live price"):
        validate_execution_size(side="BUY", quantity=.1, price=100, contract_size=1,
            stop_price=101, leverage=20, margin_cap_usdt=50, stop_execution_buffer_pct=0)
