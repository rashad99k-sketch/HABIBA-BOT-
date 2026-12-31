"""Regression tests: unchanged allocation sizing plus post-entry-only 9% loss cap."""
import pytest
from ggp_position_sizing import calculate_position_size, validate_execution_size


@pytest.mark.parametrize("classification,allocation", [("TREND", 0.50), ("STRONG", 0.60)])
def test_stop_loss_is_reported_without_fixed_percentage_cap(classification, allocation):
    result = calculate_position_size(
        classification=classification, available_balance=100.0,
        entry_price=100.0, stop_price=90.0 if classification == "TREND" else 85.0,
        side="BUY", leverage=20, stop_execution_buffer_pct=0.0,
    )
    assert result.target_margin == pytest.approx(100.0 * allocation)
    assert result.target_notional == pytest.approx(result.target_margin * 20.0)
    assert result.final_notional == pytest.approx(result.target_notional)
    assert result.margin_required == pytest.approx(result.target_margin)
    assert result.estimated_loss_at_stop > result.target_margin * 0.05


def test_stop_distance_changes_reported_loss_linearly_without_changing_size():
    narrow = calculate_position_size(
        classification="TREND", available_balance=100.0,
        entry_price=100.0, stop_price=99.0, side="BUY",
        leverage=20, stop_execution_buffer_pct=0.0)
    wide = calculate_position_size(
        classification="TREND", available_balance=100.0,
        entry_price=100.0, stop_price=98.0, side="BUY",
        leverage=20, stop_execution_buffer_pct=0.0)
    assert narrow.quantity == pytest.approx(wide.quantity)
    assert wide.estimated_loss_at_stop == pytest.approx(narrow.estimated_loss_at_stop * 2)


def test_live_recheck_reports_over_nine_percent_stop_risk_without_rejecting():
    result = validate_execution_size(
        side="BUY", quantity=10.0, price=100.0, contract_size=1.0,
        stop_price=90.0, leverage=20, margin_cap_usdt=50.0,
        stop_execution_buffer_pct=0.0)
    assert result.required_margin == pytest.approx(50.0)
    assert result.estimated_loss_pct_of_margin > 9.0


def test_live_recheck_rejects_margin_over_cap():
    with pytest.raises(ValueError, match="margin"):
        validate_execution_size(
            side="BUY", quantity=10.1, price=100.0, contract_size=1.0,
            stop_price=99.0, leverage=20, margin_cap_usdt=50.0,
            stop_execution_buffer_pct=0.0)


def test_live_recheck_rejects_wrong_side_stop_and_non_policy_leverage():
    common = dict(quantity=0.1, price=100.0, contract_size=1.0,
                  stop_price=99.0, margin_cap_usdt=8.0)
    with pytest.raises(ValueError, match="below live price"):
        validate_execution_size(side="BUY", leverage=20, **{**common, "stop_price": 101.0})
    with pytest.raises(ValueError, match="exactly 20x"):
        validate_execution_size(side="BUY", leverage=10, **common)


def test_sell_side_and_contract_size_are_accounted_for():
    check = validate_execution_size(
        side="SELL", quantity=0.01, price=100.0, contract_size=10.0,
        stop_price=100.1, leverage=20, margin_cap_usdt=1.0,
        stop_execution_buffer_pct=0.0)
    assert check.required_margin == pytest.approx(0.5)
    assert check.estimated_stop_loss > 0.01  # includes round-trip fees and slippage


def test_invalid_stop_geometry_is_rejected():
    with pytest.raises(ValueError, match="below entry"):
        calculate_position_size(
            classification="TREND", available_balance=100.0,
            entry_price=100.0, stop_price=100.0, side="BUY", leverage=20)
