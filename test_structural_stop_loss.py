"""Regression tests for structural, zone-aware institutional stops."""
import pytest

from roro_institutional import (
    STRUCTURAL_STOP_ATR_BUFFER,
    STRUCTURAL_STOP_MIN_PRICE_BUFFER_PCT,
    StructuralStopLossEngine,
    _include_causal_zone_boundary,
)
from macd_extreme_watchlist import validate_sweep_anchored_stop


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



@pytest.mark.parametrize(
    "side, stop, sweep_extreme, expected",
    [
        ("BUY", 97.70, 98.0, True),
        ("SELL", 102.30, 102.0, True),
        ("BUY", 97.90, 98.0, False),
        ("SELL", 102.10, 102.0, False),
    ],
)
def test_macd_stop_must_clear_actual_sweep_wick_with_atr_buffer(
    side, stop, sweep_extreme, expected
):
    result = validate_sweep_anchored_stop(
        side, stop, 100.0, sweep_extreme, 1_000_000, 1.0,
        cross_timestamp=1_000_000, now_ms=1_900_000,
        timeframe_ms=900_000,
    )
    assert result["valid"] is expected
    assert result["reason"] == (
        "stop_beyond_sweep_extreme" if expected else "stop_not_beyond_sweep_extreme"
    )


def test_macd_sweep_stop_rejects_unclosed_or_unrelated_sweep_candle():
    unclosed = validate_sweep_anchored_stop(
        "BUY", 97.70, 100.0, 98.0, 1_000_000, 1.0,
        cross_timestamp=1_000_000, now_ms=1_899_999,
        timeframe_ms=900_000,
    )
    unrelated = validate_sweep_anchored_stop(
        "BUY", 97.70, 100.0, 98.0, 1_000_000, 1.0,
        cross_timestamp=5_000_000, now_ms=1_900_000,
        timeframe_ms=900_000,
    )
    assert unclosed == {"valid": False, "reason": "sweep_candle_not_closed"}
    assert unrelated == {"valid": False, "reason": "sweep_outside_macd_event_window"}
