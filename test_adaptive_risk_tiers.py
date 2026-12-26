import pytest

from ggp_position_sizing import (
    POLICY_LEVERAGE, MAX_ACCOUNT_RISK_PCT, TRADE_ALLOCATION_PCT,
    select_risk_tier, calculate_position_size, validate_execution_size,
)


def _context():
    return {
        "side": "BUY", "data_quality": "VALID_CLOSED_CANDLES",
        "market_structure": {"confirmed": True, "direction": "BULLISH"},
        "order_block": {"strength": 6.0, "distance_atr": 0.7, "status": "FRESH"},
        "volume_confirmed": True, "volume_expansion_confirmed": True,
        "liquidity": {"confidence": 75.0, "direction": "BULLISH"},
        "pullback_type": "retest", "evidence": ["post_mss_retest:confirmed"],
        "score": 88.0, "entry_behavior_confidence": 86.0,
        "ema_alignment": {"aligned": True, "direction": "BULLISH", "source": "TRUSTED_CLOSED_CANDLE_CALCULATION"},
        "golden_zone": {"state": "GOLDEN_CONFLUENCE", "score": 88.0},
        "momentum_decision": {"status": "CONFIRMED_EXPANSION", "expansion_state": "CONFIRMED_EXPANSION",
            "data_quality": "VALID_CLOSED_CANDLES", "side": "BUY", "opposing": False},
    }


def test_default_is_five_percent_and_allocation_is_forty_percent():
    r = calculate_position_size(classification="TREND", available_balance=100,
        entry_price=100, stop_price=99, side="BUY", leverage=POLICY_LEVERAGE)
    assert r.selected_risk_pct == pytest.approx(5.0)
    assert r.risk_tier == "RISK_5"
    assert TRADE_ALLOCATION_PCT == pytest.approx(0.40)
    assert MAX_ACCOUNT_RISK_PCT == pytest.approx(7.0)


def test_missing_evidence_and_score_alone_default_to_five_percent():
    assert select_risk_tier({"side": "BUY"}).selected_risk_pct == pytest.approx(5.0)
    assert select_risk_tier({"side": "BUY", "classification": "SNIPER", "score": 100,
        "high_confidence": True}).selected_risk_pct == pytest.approx(5.0)


@pytest.mark.parametrize("missing", [
    "volume_confirmed", "liquidity", "pullback_type", "ema_alignment", "momentum_decision",
])
def test_six_percent_requires_every_quality_evidence(missing):
    ctx = _context()
    ctx["golden_zone"] = {"state": "VALUE_ZONE_CONFLUENCE", "score": 50}
    ctx.pop(missing)
    if missing == "pullback_type":
        ctx["evidence"] = []
    assert select_risk_tier(ctx).selected_risk_pct == pytest.approx(5.0)


def test_structure_and_zone_alone_never_select_six_percent():
    ctx = _context()
    ctx["golden_zone"] = {"state": "VALUE_ZONE_CONFLUENCE", "score": 50}
    for key in ("volume_confirmed", "liquidity", "pullback_type", "ema_alignment", "momentum_decision"):
        ctx.pop(key, None)
    assert select_risk_tier(ctx).selected_risk_pct == pytest.approx(5.0)


def test_high_quality_confluence_selects_six_percent():
    ctx = _context()
    ctx["golden_zone"] = {"state": "VALUE_ZONE_CONFLUENCE", "score": 50}
    ctx["volume_expansion_confirmed"] = False
    assert select_risk_tier(ctx).selected_risk_pct == pytest.approx(6.0)


def test_exceptional_confluence_selects_seven_percent():
    assert select_risk_tier(_context()).selected_risk_pct == pytest.approx(7.0)


def test_seven_percent_requires_exceptional_volume_and_confirmed_momentum():
    ctx = _context()
    ctx["volume_expansion_confirmed"] = False
    assert select_risk_tier(ctx).selected_risk_pct == pytest.approx(6.0)
    ctx = _context()
    ctx["momentum_decision"]["expansion_state"] = "EARLY_EXPANSION"
    assert select_risk_tier(ctx).selected_risk_pct == pytest.approx(6.0)


def test_wrong_momentum_side_or_untrusted_ema_cannot_raise_risk():
    ctx = _context()
    ctx["ema_alignment"] = {"aligned": True, "direction": "BULLISH"}
    assert select_risk_tier(ctx).selected_risk_pct == pytest.approx(5.0)
    ctx = _context()
    ctx["momentum_decision"]["side"] = "SELL"
    assert select_risk_tier(ctx).selected_risk_pct == pytest.approx(5.0)


def test_extended_entry_cannot_select_six_percent():
    ctx = _context()
    ctx["price_extended"] = True
    ctx["golden_zone"] = {"state": "VALUE_ZONE_CONFLUENCE", "score": 50}
    assert select_risk_tier(ctx).selected_risk_pct == pytest.approx(5.0)


def test_wider_structural_stop_reduces_quantity_and_caps_risk():
    narrow = calculate_position_size(classification="TREND", available_balance=100,
        entry_price=100, stop_price=99.5, side="BUY", leverage=20,
        target_risk_pct=6, max_risk_pct=6, risk_on_allocated_margin=True,
        stop_execution_buffer_pct=0)
    wide = calculate_position_size(classification="TREND", available_balance=100,
        entry_price=100, stop_price=95, side="BUY", leverage=20,
        target_risk_pct=6, max_risk_pct=6, risk_on_allocated_margin=True,
        stop_execution_buffer_pct=0)
    assert wide.quantity < narrow.quantity
    assert wide.estimated_loss_at_stop == pytest.approx(2.4)


def test_live_recheck_enforces_the_selected_tier_not_global_seven_percent():
    with pytest.raises(ValueError, match="exceeds allocated-margin risk cap"):
        validate_execution_size(side="BUY", quantity=6, price=100, contract_size=1,
            stop_price=99, leverage=POLICY_LEVERAGE, margin_cap_usdt=40, sizing_balance_usdt=40,
            max_risk_pct=5, stop_execution_buffer_pct=0)


def test_reference_wallet_allocation_math():
    r = calculate_position_size(classification="TREND", available_balance=12.1176,
        entry_price=1, stop_price=0.999, side="BUY", leverage=20, target_risk_pct=5,
        max_risk_pct=5, risk_on_allocated_margin=True, stop_execution_buffer_pct=0)
    assert r.target_margin == pytest.approx(4.84704)
    assert r.target_notional == pytest.approx(96.9408)
    assert r.risk_budget_usdt == pytest.approx(0.242352)
