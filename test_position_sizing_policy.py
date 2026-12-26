"""Risk-first position sizing regression tests for 20x BingX futures."""
import pytest
from ggp_position_sizing import (
    POLICY_LEVERAGE, TARGET_ACCOUNT_RISK_PCT, MAX_ACCOUNT_RISK_PCT,
    allocation_for_classification, calculate_position_size,
    validate_execution_size, effective_sizing_classification,
    extract_leverage_value, is_strong_candidate,
)


def _size(balance=100.0, entry=100.0, stop_pct=1.0, side="BUY", classification="TREND",
          contract_size=1.0, buffer_pct=0.0, risk_balance=None):
    stop = entry * (1 - stop_pct / 100) if side == "BUY" else entry * (1 + stop_pct / 100)
    return calculate_position_size(
        classification=classification, available_balance=balance,
        risk_balance_usdt=risk_balance, entry_price=entry, stop_price=stop,
        side=side, leverage=20, contract_size=contract_size,
        stop_execution_buffer_pct=buffer_pct,
    )


def test_policy_is_fixed_20x_with_1_5_percent_target_and_2_percent_hard_cap():
    assert POLICY_LEVERAGE == 20
    assert TARGET_ACCOUNT_RISK_PCT == pytest.approx(1.5)
    assert MAX_ACCOUNT_RISK_PCT == pytest.approx(0.18)


@pytest.mark.parametrize("classification,allocation", [("TREND", .40), ("SNIPER", .40)])
def test_margin_allocation_is_ceiling_and_stop_risk_is_targeted(classification, allocation):
    r = _size(balance=1000, entry=100, stop_pct=1.0, classification=classification)
    assert r.allocation_pct == pytest.approx(allocation)
    assert r.target_margin == pytest.approx(1000 * allocation)
    assert r.margin_required <= r.target_margin
    assert r.estimated_loss_at_stop == pytest.approx(2.4)
    assert r.risk_pct_of_balance == pytest.approx(1.5)


def test_twelve_usdt_wallet_uses_4_80_margin_cap_and_0_072_target_stop_risk():
    r = _size(balance=12.0, entry=100.0, stop_pct=1.0)
    assert r.target_margin == pytest.approx(4.80)
    assert r.risk_budget_usdt == pytest.approx(0.072)
    assert r.estimated_loss_at_stop == pytest.approx(0.072)
    assert r.estimated_loss_at_stop <= r.target_margin * 0.02


def test_wider_structural_stop_reduces_quantity_with_allocated_margin_risk_budget():
    narrow = _size(balance=100, entry=100, stop_pct=.5)
    wide = _size(balance=100, entry=100, stop_pct=5.0)
    assert wide.quantity < narrow.quantity
    assert wide.estimated_loss_at_stop == pytest.approx(0.18)
    assert narrow.estimated_loss_at_stop == pytest.approx(0.18)
    assert wide.risk_pct_of_balance <= 2.0


def test_total_wallet_balance_is_risk_basis_while_free_balance_caps_margin():
    r = _size(balance=30, risk_balance=100, entry=100, stop_pct=2.0)
    assert r.target_margin == pytest.approx(12.0)
    assert r.risk_budget_usdt == pytest.approx(0.18)
    assert r.estimated_loss_at_stop == pytest.approx(0.18)
    assert r.margin_required <= 15.0


def test_buy_sell_sizing_is_symmetric():
    buy = _size(balance=100, entry=100, stop_pct=1.0, side="BUY")
    sell = _size(balance=100, entry=100, stop_pct=1.0, side="SELL")
    assert buy.quantity == pytest.approx(sell.quantity)
    assert buy.final_notional == pytest.approx(sell.final_notional)


def test_contract_size_is_respected():
    r = _size(balance=100, entry=100, stop_pct=1.0, contract_size=.01)
    assert r.quantity * r.contract_size * 100 == pytest.approx(r.final_notional)


def test_execution_recheck_rejects_rounded_quantity_over_7_percent_allocated_margin_risk():
    with pytest.raises(ValueError, match="exceeds allocated-margin risk cap"):
        validate_execution_size(
            side="BUY", quantity=8.0, price=100, contract_size=1,
            stop_price=99, leverage=20, margin_cap_usdt=50,
            sizing_balance_usdt=100, max_risk_pct=7.0,
            stop_execution_buffer_pct=0,
        )


def test_execution_recheck_accepts_quantity_within_account_risk_and_margin():
    check = validate_execution_size(
        side="BUY", quantity=5.0, price=100, contract_size=1,
        stop_price=99, leverage=20, margin_cap_usdt=50,
        sizing_balance_usdt=100, max_risk_pct=7.0,
        stop_execution_buffer_pct=0,
    )
    assert check.required_margin == pytest.approx(25.0)
    assert check.estimated_stop_loss == pytest.approx(1.5)
    assert check.estimated_risk_pct == pytest.approx(1.5)


def test_invalid_side_stop_and_leverage_fail_closed():
    with pytest.raises(ValueError):
        _size(balance=100, entry=100, stop_pct=-1)
    with pytest.raises(ValueError, match="20x"):
        calculate_position_size(classification="TREND", available_balance=100,
                                entry_price=100, stop_price=99, side="BUY", leverage=10)


def test_margin_allocation_tiers_and_authorization():
    assert allocation_for_classification("TREND")[0] == pytest.approx(.40)
    assert allocation_for_classification("SNIPER")[0] == pytest.approx(.40)
    assert effective_sizing_classification("SNIPER", strong_tier_authorized=False) == "TREND"


def test_strong_candidate_requires_independent_evidence():
    item = {"score": 90, "volume_confirmed": True,
            "market_structure": {"confirmed": True},
            "order_block": {"strength": 6, "distance_atr": 1, "status": "FRESH"},
            "decision_setup_type": "REVERSAL_ENGINE"}
    assert is_strong_candidate(item)
    assert not is_strong_candidate({**item, "volume_confirmed": False})


def test_leverage_readback_parser_is_side_aware():
    assert extract_leverage_value({"longLeverage": 20, "shortLeverage": 20}) == 20
    assert extract_leverage_value({"longLeverage": 20, "shortLeverage": 10}) is None



def test_allocated_margin_is_the_risk_denominator_when_enabled():
    r = calculate_position_size(
        classification="TREND", available_balance=100.0,
        risk_balance_usdt=100.0, risk_on_allocated_margin=True,
        entry_price=100.0, stop_price=99.0, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    assert r.target_margin == pytest.approx(40.0)
    assert r.risk_balance_usdt == pytest.approx(40.0)
    assert r.risk_budget_usdt == pytest.approx(0.18)
    assert r.estimated_loss_at_stop == pytest.approx(0.18)
    assert r.risk_pct_of_balance == pytest.approx(1.5)
    assert r.estimated_loss_at_stop <= r.risk_balance_usdt * 0.02
