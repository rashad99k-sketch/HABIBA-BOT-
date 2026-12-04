"""Legacy filename retained for ZIP path compatibility; tests the current 1.5% wallet-risk policy."""
import pytest
from ggp_position_sizing import POLICY_MAX_TRADE_RISK_PCT, calculate_position_size


@pytest.mark.parametrize("classification,allocation", [("TREND", 0.50), ("STRONG", 0.60)])
def test_risk_budget_is_1_5_percent_of_sizing_balance(classification, allocation):
    balance = 34.4755
    r = calculate_position_size(
        classification=classification, available_balance=balance,
        entry_price=1.0, stop_price=0.99, side="BUY", leverage=20,
        max_trade_risk_pct=1.5, stop_execution_buffer_pct=0.0)
    assert r.target_margin == pytest.approx(balance * allocation)
    assert r.max_risk_usdt == pytest.approx(balance * 0.015)
    assert r.estimated_loss_at_stop <= r.max_risk_usdt * 1.000001
    assert r.estimated_risk_pct <= 1.5 + 1e-8


def test_wide_stop_reduces_quantity_against_wallet_risk_cap_once():
    balance = 34.4755
    r = calculate_position_size(
        classification="TREND", available_balance=balance,
        entry_price=1.0, stop_price=0.97, side="BUY", leverage=20,
        max_trade_risk_pct=1.5, stop_execution_buffer_pct=0.0)
    assert r.binding_constraint == "RISK_GATE"
    assert r.max_risk_usdt == pytest.approx(balance * 0.015)
    assert r.estimated_loss_at_stop == pytest.approx(r.max_risk_usdt)
    assert r.margin_required < r.target_margin


def test_risk_budget_is_not_multiplied_by_margin_allocation_again():
    balance = 100.0
    normal = calculate_position_size(
        classification="TREND", available_balance=balance,
        entry_price=100.0, stop_price=95.0, side="BUY", leverage=20,
        max_trade_risk_pct=1.5, stop_execution_buffer_pct=0.0)
    strong = calculate_position_size(
        classification="STRONG", available_balance=balance,
        entry_price=100.0, stop_price=95.0, side="BUY", leverage=20,
        max_trade_risk_pct=1.5, stop_execution_buffer_pct=0.0)
    assert normal.max_risk_usdt == pytest.approx(1.5)
    assert strong.max_risk_usdt == pytest.approx(1.5)
    assert normal.estimated_loss_at_stop == pytest.approx(1.5)
    assert strong.estimated_loss_at_stop == pytest.approx(1.5)
    assert normal.target_margin == pytest.approx(50.0)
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
            leverage=20.9, max_trade_risk_pct=1.5,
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



def test_screenshot_trade_size_respects_fixed_wallet_risk_budget():
    # BingX screenshot: 21.8842 USDT wallet, entry 4.685, SL 4.593, 20x.
    balance = 21.8842
    result = calculate_position_size(
        classification="TREND",
        available_balance=balance,
        entry_price=4.685,
        stop_price=4.593,
        side="BUY",
        leverage=20,
        stop_execution_buffer_pct=0.05,
    )
    assert POLICY_MAX_TRADE_RISK_PCT == pytest.approx(1.5)
    assert result.target_margin == pytest.approx(balance * 0.50)
    assert result.max_risk_usdt == pytest.approx(0.328263)
    assert result.binding_constraint == "RISK_GATE"
    assert result.margin_required == pytest.approx(0.8150685826, rel=1e-8)
    assert result.estimated_loss_at_stop == pytest.approx(0.328263)
    assert result.estimated_risk_pct == pytest.approx(1.5)


def test_screenshot_existing_position_was_below_fixed_risk_ceiling():
    # Existing screenshot: position notional ≈9.56 USDT and leverage=20x.
    # This is ≈0.478 USDT margin and ≈0.88% stop-risk at the displayed SL.
    balance = 21.8842
    entry = 4.685
    stop = 4.593
    observed_notional = 9.56
    buffered_stop_distance = abs(entry - stop) + entry * 0.0005
    observed_loss = (observed_notional / entry) * buffered_stop_distance
    observed_risk_pct = observed_loss / balance * 100.0
    assert observed_notional / 20.0 == pytest.approx(0.478)
    assert observed_risk_pct == pytest.approx(0.87968, abs=0.001)
    expected = calculate_position_size(
        classification="TREND",
        available_balance=balance,
        entry_price=entry,
        stop_price=stop,
        side="BUY",
        leverage=20,
        stop_execution_buffer_pct=0.05,
    )
    assert expected.margin_required > observed_notional / 20.0
    assert expected.estimated_risk_pct <= POLICY_MAX_TRADE_RISK_PCT + 1e-9


def test_fractional_leverage_is_rejected_by_position_sizing():
    with pytest.raises(ValueError, match="exactly 20x"):
        calculate_position_size(
            classification="TREND",
            available_balance=100.0,
            entry_price=100.0,
            stop_price=99.0,
            side="BUY",
            leverage=20.9,
        )
