import pytest

from ggp_position_sizing import (
    parse_maintenance_margin_tier,
    estimate_isolated_liquidation_price,
    validate_liquidation_safety,
    extract_margin_mode,
)


def test_parse_bingx_maintenance_tier_selects_notional_band():
    payload = {"data": {"tiers": [
        {"minPosition": 0, "maxPosition": 1000, "maintMarginRate": 0.005, "maintAmount": 0},
        {"minPosition": 1000, "maxPosition": 5000, "maintMarginRate": 0.01, "maintAmount": 5},
    ]}}
    tier = parse_maintenance_margin_tier(payload, 1500)
    assert tier.min_notional == 1000
    assert tier.max_notional == 5000
    assert tier.maintenance_margin_rate == pytest.approx(0.01)
    assert tier.maintenance_amount == pytest.approx(5)


def test_missing_maintenance_tier_fails_closed():
    with pytest.raises(ValueError, match="BINGX_MAINTENANCE_TIERS_UNAVAILABLE"):
        parse_maintenance_margin_tier({"data": {}}, 100)


def test_isolated_liquidation_estimate_is_directionally_correct():
    long_liq = estimate_isolated_liquidation_price(
        side="BUY", entry_price=100, quantity=1, contract_size=1, leverage=20,
        maintenance_margin_rate=0.005, maintenance_amount=0,
        opening_fee_rate=0.001, closing_fee_rate=0.001,
    )
    short_liq = estimate_isolated_liquidation_price(
        side="SELL", entry_price=100, quantity=1, contract_size=1, leverage=20,
        maintenance_margin_rate=0.005, maintenance_amount=0,
        opening_fee_rate=0.001, closing_fee_rate=0.001,
    )
    assert 0 < long_liq < 100
    assert short_liq > 100


def test_liquidation_guard_requires_stop_to_trigger_well_before_liquidation():
    check = validate_liquidation_safety(
        side="BUY", entry_price=100, stop_price=96, liquidation_price=94,
        min_buffer_ratio=0.20,
    )
    assert check.buffer_ratio == pytest.approx((96 - 94) / (100 - 94))
    with pytest.raises(ValueError, match="INSUFFICIENT_BUFFER"):
        validate_liquidation_safety(
            side="BUY", entry_price=100, stop_price=95, liquidation_price=94,
            min_buffer_ratio=0.20,
        )


def test_margin_mode_parser_does_not_guess_unknown_mode():
    assert extract_margin_mode({"data": {"marginType": "ISOLATED"}}) == "ISOLATED"
    assert extract_margin_mode({"data": {"mode": "ISOLATED"}}) is None
