"""Regression tests for zone-aware structural stops with a maximum ATR distance."""
import pytest

from roro_institutional import (
    STRUCTURAL_STOP_ATR_BUFFER,
    STRUCTURAL_STOP_MAX_DISTANCE_ATR,
    STRUCTURAL_STOP_MIN_PRICE_BUFFER_PCT,
    StructuralStopLossEngine,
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


def test_minimum_price_buffer_applies_when_atr_buffer_is_smaller_than_price_floor():
    stop, _ = StructuralStopLossEngine.calculate("BUY", "LOW_ATR", 100.0, 99.9999, 0.02)
    assert stop == pytest.approx(99.9999 - 100.0 * STRUCTURAL_STOP_MIN_PRICE_BUFFER_PCT)


@pytest.mark.parametrize("side, extreme, expected", [
    ("BUY", 98.13, 98.00),
    ("SELL", 101.87, 102.00),
])
def test_tick_rounding_never_rounds_stop_toward_market(side, extreme, expected):
    stop, _ = StructuralStopLossEngine.calculate(side, "TICK_TEST", 100.0, extreme, 0.5, tick_size=0.05)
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


@pytest.mark.parametrize("side, entry, extreme, atr, expected_reason", [
    ("BUY", 100.0, 101.0, 1.0, "stop_wrong_side"),
    ("SELL", 100.0, 99.0, 1.0, "stop_wrong_side"),
    ("BUY", 100.0, 98.0, 0.0, "invalid_stop_inputs"),
    ("SIDEWAYS", 100.0, 98.0, 1.0, "invalid_stop_inputs"),
])
def test_invalid_stop_geometry_is_rejected(side, entry, extreme, atr, expected_reason):
    stop, reason = StructuralStopLossEngine.calculate(
        side, "REJECTION_TEST", entry, extreme, atr
    )
    assert stop is None
    assert reason == expected_reason


def test_invalid_tick_fails_closed():
    assert StructuralStopLossEngine.calculate(
        "BUY", "BAD_TICK", 100.0, 98.0, 1.0, tick_size=-0.01
    ) == (None, "invalid_tick_size")


def test_wide_sweep_stop_is_preserved_instead_of_rejected_by_percent_risk():
    stop, reason = StructuralStopLossEngine.calculate(
        "BUY", "SWEEP", 100.0, 98.0, 1.0
    )
    assert stop == pytest.approx(97.75)
    assert "structural_stop:SWEEP" in reason


def test_stop_beyond_four_atr_is_rejected_instead_of_opening_wide_risk():
    stop, reason = StructuralStopLossEngine.calculate(
        "SELL", "SWEEP", 100.0, 105.0, 1.0
    )
    assert stop is None
    assert "structural_stop_exceeds_max_atr:SWEEP" in reason
    assert f"max_atr={STRUCTURAL_STOP_MAX_DISTANCE_ATR:.2f}" in reason

@pytest.mark.parametrize("setup_type", [
    "TREND_CONTINUATION_RETEST",
    "LIQUIDITY_SWEEP_REVERSAL",
])
def test_wide_stop_is_rejected_for_each_live_institutional_setup(setup_type):
    stop, reason = StructuralStopLossEngine.calculate(
        "SELL", setup_type, 100.0, 105.0, 1.0
    )
    assert stop is None
    assert f"structural_stop_exceeds_max_atr:{setup_type}" in reason


def test_zone_expansion_is_included_before_four_atr_stop_rejection():
    stop, reason = StructuralStopLossEngine.calculate(
        "BUY", "TREND_CONTINUATION_RETEST", 100.0, 98.0, 1.0,
        zone_bounds=(94.0, 98.5),
    )
    assert stop is None
    assert "structural_stop_exceeds_max_atr:TREND_CONTINUATION_RETEST" in reason


def test_zone_helper_ignores_malformed_bounds_without_changing_anchor():
    assert _include_causal_zone_boundary("BUY", 98.0, (99.0, 98.0)) == pytest.approx(98.0)
