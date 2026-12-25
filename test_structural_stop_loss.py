"""Regression tests for structural, zone-aware institutional stops without monetary risk caps."""
import pytest

from roro_institutional import (
    STRUCTURAL_STOP_ATR_BUFFER,
    STRUCTURAL_STOP_MIN_PRICE_BUFFER_PCT,
    StructuralStopLossEngine,
    _include_causal_zone_boundary,
    _continuation_stop_distance_atr,
    MAX_CONTINUATION_STOP_ATR,
    evaluate_ema20_ema50_trend,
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


def test_zone_helper_ignores_malformed_bounds_without_changing_anchor():
    assert _include_causal_zone_boundary("BUY", 98.0, (99.0, 98.0)) == pytest.approx(98.0)



def test_continuation_stop_distance_is_normalized_to_atr():
    assert _continuation_stop_distance_atr(100.0, 98.0, 1.0) == pytest.approx(2.0)
    assert _continuation_stop_distance_atr(100.0, 97.9, 1.0) > MAX_CONTINUATION_STOP_ATR


def test_continuation_stop_distance_fails_closed_on_invalid_inputs():
    assert _continuation_stop_distance_atr(100.0, 98.0, 0.0) == float("inf")
    assert _continuation_stop_distance_atr(float("nan"), 98.0, 1.0) == float("inf")



def _trend_frame(direction="up", bars=90):
    import pandas as pd
    import numpy as np
    close = []
    for i in range(bars):
        close.append(100.0 + (0.12 * i if direction == "up" else -0.12 * i))
    return pd.DataFrame({
        "timestamp": [i * 900_000 for i in range(bars)],
        "open": [v - 0.02 for v in close],
        "high": [v + 0.08 for v in close],
        "low": [v - 0.08 for v in close],
        "close": close,
        "volume": [100.0] * (bars - 1) + [180.0],
    })


def test_ema20_50_quality_is_atr_normalized_and_directional():
    bullish = evaluate_ema20_ema50_trend(_trend_frame("up"), "BUY", 0.5)
    bearish_wrong_side = evaluate_ema20_ema50_trend(_trend_frame("up"), "SELL", 0.5)
    assert bullish["valid"] is True
    assert bullish["aligned"] is True
    assert bullish["score"] > 0
    assert bearish_wrong_side["aligned"] is False


def test_ema20_50_quality_fails_closed_for_invalid_atr_or_short_data():
    assert evaluate_ema20_ema50_trend(_trend_frame(), "BUY", 0.0)["valid"] is False
    assert evaluate_ema20_ema50_trend(_trend_frame().head(20), "BUY", 0.5)["valid"] is False



def test_ema20_50_quality_rejects_opposing_slow_average_slope():
    frame = _trend_frame("up")
    # Keep fast EMA above slow while forcing the slow average to slope against BUY.
    frame.loc[:, "close"] = [130.0 - 0.20 * i for i in range(len(frame))]
    result = evaluate_ema20_ema50_trend(frame, "BUY", 0.5)
    assert result["valid"] is True
    assert result["aligned"] is False
