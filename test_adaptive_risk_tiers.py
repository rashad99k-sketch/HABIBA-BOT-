import pytest

from ggp_position_sizing import (
    POLICY_LEVERAGE,
    MAX_ACCOUNT_RISK_PCT,
    TRADE_ALLOCATION_PCT,
    select_risk_tier,
    calculate_position_size,
    validate_execution_size,
)
)


def _context():
    return {
        "side": "BUY",
        "data_quality": "VALID_CLOSED_CANDLES",
        "market_structure": {"confirmed": True, "direction": "BULLISH"},
        "order_block": {"strength": 6.0, "distance_atr": 0.7, "status": "FRESH"},
        "volume_confirmed": True,
        "liquidity": {"confidence": 68.0, "direction": "BULLISH"},
        "pullback_type": "retest",
        "evidence": ["post_mss_retest:confirmed"],
        "score": 88.0,
        "entry_behavior_confidence": 86.0,
        "golden_zone": {"state": "GOLDEN_CONFLUENCE", "score": 88.0},
        "market_intelligence": {"macd_tsi_aligned": True},
    }


def test_direct_sizing_result_defaults_to_risk_tier_three_percent():
    result = calculate_position_size(
        classification="TREND", available_balance=100.0,
        entry_price=100.0, stop_price=99.0, side="BUY", leverage=POLICY_LEVERAGE,
        stop_execution_buffer_pct=0.0,
    )
    assert result.selected_risk_pct == pytest.approx(3.0)
    assert result.risk_tier == "RISK_3"


def test_default_risk_tier_is_three_percent_when_evidence_is_missing():
    decision = select_risk_tier({"side": "BUY"})
    assert decision.selected_risk_pct == pytest.approx(3.0)
    assert decision.tier == "RISK_3"


def test_structure_and_zone_unlock_four_percent_but_score_alone_does_not():
    ctx = _context()
    ctx.update({
        "volume_confirmed": False, "liquidity": {},
        "pullback_type": None, "evidence": [], "score": 99,
    })
    decision = select_risk_tier(ctx)
    assert decision.selected_risk_pct == pytest.approx(4.0)


def test_confirmed_volume_liquidity_and_retest_unlock_five_percent():
    ctx = _context()
    ctx["golden_zone"] = {"state": "VALUE_ZONE_CONFLUENCE", "score": 50}
    ctx["market_intelligence"] = {}
    decision = select_risk_tier(ctx)
    assert decision.selected_risk_pct == pytest.approx(5.0)


def test_six_percent_remains_blocked_until_trusted_indicator_provenance_exists():
    ctx = _context()
    # User/caller supplied flags are not trusted evidence and cannot unlock 6%.
    ctx["macd_tsi_aligned"] = True
    assert select_risk_tier(ctx).selected_risk_pct == pytest.approx(5.0)


def test_wider_structural_stop_reduces_quantity_without_moving_the_stop():
    narrow = calculate_position_size(
        classification="TREND", available_balance=100.0,
        entry_price=100.0, stop_price=99.5, side="BUY", leverage=20,
        target_risk_pct=4.0, max_risk_pct=4.0,
        risk_on_allocated_margin=True,
    )
    wide = calculate_position_size(
        classification="TREND", available_balance=100.0,
        entry_price=100.0, stop_price=95.0, side="BUY", leverage=20,
        target_risk_pct=4.0, max_risk_pct=4.0,
        risk_on_allocated_margin=True,
    )
    assert wide.quantity < narrow.quantity
    assert wide.estimated_loss_at_stop == pytest.approx(1.6)
    assert narrow.estimated_loss_at_stop == pytest.approx(1.6)
    assert MAX_ACCOUNT_RISK_PCT == pytest.approx(6.0)


def test_wallet_equity_twelve_means_four_eighty_margin_cap_and_ninety_six_notional():
    assert TRADE_ALLOCATION_PCT == pytest.approx(0.40)
    r = calculate_position_size(
        classification="TREND", available_balance=12.0,
        entry_price=1.0, stop_price=0.999, side="BUY", leverage=POLICY_LEVERAGE,
        stop_execution_buffer_pct=0.0, target_risk_pct=3.0,
        max_risk_pct=3.0, risk_on_allocated_margin=True,
    )
    assert r.target_margin == pytest.approx(4.80)
    assert r.target_notional == pytest.approx(96.0)
    assert r.risk_budget_usdt == pytest.approx(0.144)


def test_live_recheck_enforces_selected_tier_at_live_price():
    with pytest.raises(ValueError, match="exceeds allocated-margin risk cap"):
        validate_execution_size(
            side="BUY", quantity=4.0, price=100.0, contract_size=1.0,
            stop_price=99.0, leverage=POLICY_LEVERAGE,
            margin_cap_usdt=4.0, sizing_balance_usdt=4.0,
            max_risk_pct=3.0, stop_execution_buffer_pct=0.0,
        )
