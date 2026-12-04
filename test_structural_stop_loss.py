"""Regression tests for structural, zone-aware institutional stops."""
import pytest

from roro_institutional import (
    STRUCTURAL_STOP_ATR_BUFFER,
    STRUCTURAL_STOP_MIN_PRICE_BUFFER_PCT,
    StructuralStopLossEngine,
    validate_liquidity_anchored_stop,
    _include_causal_zone_boundary,
)


@pytest.mark.parametrize("side, extreme, expected", [
    ("BUY", 98.0, 97.75),
    ("SELL", 102.0, 102.25),
])
def test_stop_sits_outside_structural_extreme_with_atr_padding(side, extreme, expected):
    stop, reason = StructuralStopLossEngine.calculate(side, "STRUCTURAL_TEST", 100.0, extreme, 1.0)
    assert stop == pytest.approx(expected)
    assert f"buffer_atr={STRUCTURAL_STOP_ATR_BUFFER:.2f}" in reason


def test_minimum_price_buffer_applies_when_atr_is_very_small():
    stop, _ = StructuralStopLossEngine.calculate("BUY", "LOW_ATR", 100.0, 99.0, 0.00001)
    assert stop == pytest.approx(99.0 - 100.0 * STRUCTURAL_STOP_MIN_PRICE_BUFFER_PCT)


@pytest.mark.parametrize("side, extreme, expected", [
    ("BUY", 98.13, 98.00),
    ("SELL", 101.87, 102.00),
])
def test_tick_rounding_never_rounds_stop_toward_market(side, extreme, expected):
    stop, _ = StructuralStopLossEngine.calculate(side, "TICK_TEST", 100.0, extreme, 0.4, tick_size=0.05)
    assert stop == pytest.approx(expected)


@pytest.mark.parametrize("side, extreme, bounds, expected", [
    ("BUY", 98.0, (97.5, 98.5), 97.25),
    ("SELL", 102.0, (101.5, 102.5), 102.75),
])
def test_zone_aware_stop_sits_beyond_full_retested_zone(side, extreme, bounds, expected):
    stop, _ = StructuralStopLossEngine.calculate(
        side, "ZONE_TEST", 100.0, extreme, 1.0, zone_bounds=bounds
    )
    assert stop == pytest.approx(expected)


def test_zone_boundary_never_moves_stop_toward_market():
    buy_stop, _ = StructuralStopLossEngine.calculate(
        "BUY", "ZONE_TEST", 100.0, 97.0, 1.0, zone_bounds=(97.5, 98.5)
    )
    sell_stop, _ = StructuralStopLossEngine.calculate(
        "SELL", "ZONE_TEST", 100.0, 103.0, 1.0, zone_bounds=(101.5, 102.5)
    )
    assert buy_stop == pytest.approx(96.75)
    assert sell_stop == pytest.approx(103.25)


@pytest.mark.parametrize("side, entry, extreme, atr, kwargs, expected_reason", [
    ("BUY", 100.0, 101.0, 1.0, {}, "stop_wrong_side"),
    ("SELL", 100.0, 99.0, 1.0, {}, "stop_wrong_side"),
    ("BUY", 100.0, 98.0, 1.0, {"max_risk_pct": 1.0}, "structural_risk_exceeds_limit"),
    ("BUY", 100.0, 98.0, 0.0, {}, "invalid_stop_inputs"),
    ("SIDEWAYS", 100.0, 98.0, 1.0, {}, "invalid_stop_inputs"),
])
def test_invalid_geometry_or_risk_is_rejected(side, entry, extreme, atr, kwargs, expected_reason):
    stop, reason = StructuralStopLossEngine.calculate(
        side, "REJECTION_TEST", entry, extreme, atr, **kwargs
    )
    assert stop is None
    assert reason == expected_reason


def test_invalid_tick_or_risk_constraints_fail_closed():
    assert StructuralStopLossEngine.calculate(
        "BUY", "BAD_TICK", 100.0, 98.0, 1.0, tick_size=-0.01
    ) == (None, "invalid_tick_size")
    assert StructuralStopLossEngine.calculate(
        "BUY", "BAD_RISK", 100.0, 98.0, 1.0, max_risk_pct=float("nan")
    ) == (None, "invalid_max_risk_pct")


def test_zone_helper_ignores_malformed_bounds_without_changing_anchor():
    assert _include_causal_zone_boundary("BUY", 98.0, (99.0, 98.0)) == pytest.approx(98.0)


def test_liquidity_anchor_requires_long_stop_below_swept_low_and_demand_floor():
    assert validate_liquidity_anchored_stop("BUY", 96.5, 97.0, (97.0, 98.0)) == (True, "liquidity_anchored_stop_valid")
    assert validate_liquidity_anchored_stop("BUY", 97.2, 97.0, (97.0, 98.0))[0] is False
    assert validate_liquidity_anchored_stop("BUY", 96.9, 97.0, (97.0, 98.0))[0] is False


def test_liquidity_anchor_requires_short_stop_above_swept_high_and_supply_ceiling():
    assert validate_liquidity_anchored_stop("SELL", 103.5, 103.0, (102.0, 103.0)) == (True, "liquidity_anchored_stop_valid")
    assert validate_liquidity_anchored_stop("SELL", 102.8, 103.0, (102.0, 103.0))[0] is False
    assert validate_liquidity_anchored_stop("SELL", 103.1, 103.0, (102.0, 103.0))[0] is False
