"""Regression tests for the active allocation-local risk policy.

The trade margin is allocated first (50% standard, 60% authorized strong).
The stop-loss budget is then 5% of that trade margin, never 5% of the wallet.
"""
import pytest
from ggp_position_sizing import POLICY_MAX_TRADE_RISK_PCT, calculate_position_size


@pytest.mark.parametrize("classification,allocation", [("TREND", 0.50), ("STRONG", 0.60)])
def test_risk_budget_is_five_percent_of_allocated_trade_margin(classification, allocation):
    balance = 34.4755
    result = calculate_position_size(
        classification=classification, available_balance=balance,
        entry_price=1.0, stop_price=0.99, side="BUY", leverage=20,
        max_trade_risk_pct=5.0, stop_execution_buffer_pct=0.0,
    )
    expected_margin = balance * allocation
    expected_risk = expected_margin * 0.05
    assert result.target_margin == pytest.approx(expected_margin)
    assert result.max_risk_usdt == pytest.approx(expected_risk)
    assert result.estimated_loss_at_stop <= expected_risk * 1.000001
    assert result.estimated_risk_pct <= 5.0 + 1e-8


def test_wide_stop_reduces_quantity_against_allocated_margin_risk_cap_once():
    balance = 34.4755
    result = calculate_position_size(
        classification="TREND", available_balance=balance,
        entry_price=1.0, stop_price=0.97, side="BUY", leverage=20,
        max_trade_risk_pct=5.0, stop_execution_buffer_pct=0.0,
    )
    expected_risk = balance * 0.50 * 0.05
    assert result.binding_constraint == "RISK_GATE"
    assert result.max_risk_usdt == pytest.approx(expected_risk)
    assert result.estimated_loss_at_stop == pytest.approx(expected_risk)
    assert result.margin_required < result.target_margin


def test_standard_and_strong_risk_budgets_scale_with_allocated_margin():
    balance = 100.0
    standard = calculate_position_size(
        classification="TREND", available_balance=balance,
        entry_price=100.0, stop_price=95.0, side="BUY", leverage=20,
        max_trade_risk_pct=5.0, stop_execution_buffer_pct=0.0)
    strong = calculate_position_size(
        classification="STRONG", available_balance=balance,
        entry_price=100.0, stop_price=95.0, side="BUY", leverage=20,
        max_trade_risk_pct=5.0, stop_execution_buffer_pct=0.0)
    assert standard.max_risk_usdt == pytest.approx(50.0 * 0.05)
    assert strong.max_risk_usdt == pytest.approx(60.0 * 0.05)
    assert standard.estimated_loss_at_stop == pytest.approx(2.5)
    assert strong.estimated_loss_at_stop == pytest.approx(3.0)
    assert standard.target_margin == pytest.approx(50.0)
    assert strong.target_margin == pytest.approx(60.0)


def test_live_size_recheck_accepts_rounded_quantity_within_both_caps():
    from ggp_position_sizing import validate_execution_size

    check = validate_execution_size(
        side="BUY", quantity=0.25, price=100.0, contract_size=1.0,
        stop_price=98.0, leverage=20, risk_budget_usdt=0.60,
        margin_cap_usdt=8.0, stop_execution_buffer_pct=0.05,
    )
    assert check.required_margin == pytest.approx(1.25)
    assert check.estimated_stop_loss == pytest.approx(0.5125)


def test_live_size_recheck_rejects_price_drift_that_breaks_stop_risk_budget():
    from ggp_position_sizing import validate_execution_size

    with pytest.raises(ValueError, match="stop risk"):
        validate_execution_size(
            side="BUY", quantity=0.25, price=100.0, contract_size=1.0,
            stop_price=97.0, leverage=20, risk_budget_usdt=0.60,
            margin_cap_usdt=8.0, stop_execution_buffer_pct=0.05,
        )


def test_live_size_recheck_rejects_rounded_quantity_over_margin_cap():
    from ggp_position_sizing import validate_execution_size

    with pytest.raises(ValueError, match="margin"):
        validate_execution_size(
            side="BUY", quantity=1.61, price=100.0, contract_size=1.0,
            stop_price=99.0, leverage=20, risk_budget_usdt=2.0,
            margin_cap_usdt=8.0, stop_execution_buffer_pct=0.0,
        )


def test_live_size_recheck_rejects_wrong_side_stop_and_non_policy_leverage():
    from ggp_position_sizing import validate_execution_size

    common = dict(
        quantity=0.1, price=100.0, contract_size=1.0, stop_price=99.0,
        risk_budget_usdt=1.0, margin_cap_usdt=8.0,
    )
    with pytest.raises(ValueError, match="below live price"):
        validate_execution_size(side="BUY", leverage=20, **{**common, "stop_price": 101.0})
    with pytest.raises(ValueError, match="exactly 20x"):
        validate_execution_size(side="BUY", leverage=10, **common)


def test_position_sizing_rejects_fractional_leverage_instead_of_truncating():
    with pytest.raises(ValueError, match="exactly 20x"):
        calculate_position_size(
            classification="TREND", available_balance=100.0,
            entry_price=100.0, stop_price=99.0, side="BUY",
            leverage=20.9, max_trade_risk_pct=5.0,
        )


def test_execution_recheck_accounts_for_contract_size_and_sell_side():
    from ggp_position_sizing import validate_execution_size

    check = validate_execution_size(
        side="SELL", quantity=0.01, price=100.0, contract_size=10.0,
        stop_price=101.0, leverage=20, risk_budget_usdt=0.20,
        margin_cap_usdt=1.0, stop_execution_buffer_pct=0.0,
    )
    assert check.required_margin == pytest.approx(0.5)
    assert check.estimated_stop_loss == pytest.approx(0.1)


def test_screenshot_trade_size_respects_allocated_margin_risk_budget():
    # BingX screenshot: 21.8842 USDT wallet, entry 4.685, SL 4.593, 20x.
    wallet_balance = 21.8842
    target_margin = wallet_balance * 0.50
    result = calculate_position_size(
        classification="TREND", available_balance=wallet_balance,
        entry_price=4.685, stop_price=4.593, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.05,
    )
    expected_budget = target_margin * 0.05
    assert POLICY_MAX_TRADE_RISK_PCT == pytest.approx(5.0)
    assert result.target_margin == pytest.approx(target_margin)
    assert result.max_risk_usdt == pytest.approx(expected_budget)
    assert result.binding_constraint == "RISK_GATE"
    assert result.estimated_loss_at_stop == pytest.approx(expected_budget)
    assert result.estimated_risk_pct == pytest.approx(5.0)


def test_screenshot_existing_position_is_measured_against_allocated_trade_margin():
    wallet_balance = 21.8842
    entry = 4.685
    stop = 4.593
    observed_notional = 9.56
    buffered_stop_distance = abs(entry - stop) + entry * 0.0005
    observed_loss = (observed_notional / entry) * buffered_stop_distance
    assert observed_notional / 20.0 == pytest.approx(0.478)
    expected_budget = wallet_balance * 0.50 * 0.05
    expected = calculate_position_size(
        classification="TREND", available_balance=wallet_balance,
        entry_price=entry, stop_price=stop, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.05,
    )
    assert expected_budget == pytest.approx(wallet_balance * 0.50 * 0.05)
    assert observed_loss / expected.target_margin * 100.0 < POLICY_MAX_TRADE_RISK_PCT
    assert expected.margin_required > observed_notional / 20.0
    assert expected.estimated_risk_pct <= POLICY_MAX_TRADE_RISK_PCT + 1e-9


def test_fractional_leverage_is_rejected_by_position_sizing():
    with pytest.raises(ValueError, match="exactly 20x"):
        calculate_position_size(
            classification="TREND", available_balance=100.0,
            entry_price=100.0, stop_price=99.0, side="BUY",
            leverage=20.9,
        )
