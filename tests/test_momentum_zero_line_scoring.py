import numpy as np
import pandas as pd

import institutional_entry_system as ies


def _component(current, cross="NONE", age=None, zero="UNKNOWN", available=True):
    return {
        "macd_direction": current,
        "macd_cross_direction": cross,
        "macd_cross_age_bars": age,
        "macd_zero_position": zero,
        "macd_zero_cross_direction": "NONE",
        "macd_zero_cross_age_bars": None,
        "macd_available": available,
        "tsi_direction": "NEUTRAL",
        "tsi_cross_direction": "NONE",
        "tsi_cross_age_bars": None,
        "tsi_zero_position": "UNKNOWN",
        "tsi_zero_cross_direction": "NONE",
        "tsi_zero_cross_age_bars": None,
        "tsi_available": False,
    }


def test_buy_bullish_cross_below_zero_is_early_and_highest_quality():
    assessment = ies.build_momentum_assessment({
        **_component("BULLISH", "BULLISH", 0, "BELOW_ZERO"),
        "tsi_direction": "BULLISH", "tsi_available": True,
    }, "BUY")
    assert assessment["components"]["macd"]["points"] == 10
    assert assessment["components"]["macd"]["early_cross"] is True
    assert assessment["recommendation"] == "EARLY_OPPORTUNITY"


def test_sell_bearish_cross_above_zero_is_early_and_highest_quality():
    assessment = ies.build_momentum_assessment({
        **_component("BEARISH", "BEARISH", 1, "ABOVE_ZERO"),
        "tsi_direction": "BEARISH", "tsi_available": True,
    }, "SELL")
    assert assessment["components"]["macd"]["points"] == 10
    assert assessment["components"]["macd"]["early_cross"] is True


def test_aligned_cross_on_trend_side_of_zero_is_supportive_but_not_early():
    assessment = ies.build_momentum_assessment({
        **_component("BULLISH", "BULLISH", 0, "ABOVE_ZERO"),
    }, "BUY")
    assert assessment["components"]["macd"]["points"] == 7
    assert assessment["components"]["macd"]["early_cross"] is False


def test_one_supportive_and_one_opposing_indicator_is_moderate_not_blocked():
    assessment = ies.build_momentum_assessment({
        **_component("BULLISH", "BULLISH", 0, "BELOW_ZERO"),
        "tsi_direction": "BEARISH", "tsi_cross_direction": "BEARISH",
        "tsi_cross_age_bars": 0, "tsi_zero_position": "ABOVE_ZERO",
        "tsi_available": True,
    }, "BUY")
    assert assessment["score"] == 12
    assert assessment["grade"] == "MODERATE"
    assert assessment["signal"] == "MIXED"
    assert assessment["entry_blocking"] is False


def test_both_opposing_indicators_reduce_rank_without_veto():
    assessment = ies.build_momentum_assessment({
        **_component("BEARISH", "BEARISH", 0, "ABOVE_ZERO"),
        "tsi_direction": "BEARISH", "tsi_cross_direction": "BEARISH",
        "tsi_cross_age_bars": 0, "tsi_zero_position": "ABOVE_ZERO",
        "tsi_available": True,
    }, "BUY")
    assert assessment["grade"] == "WEAK"
    assert assessment["signal"] == "OPPOSING"
    assert assessment["entry_blocking"] is False


def test_missing_indicator_data_is_neutral_not_opposing():
    assessment = ies.build_momentum_assessment({}, "BUY")
    assert assessment["score"] == 10
    assert assessment["grade"] == "NEUTRAL"
    assert assessment["signal"] == "UNAVAILABLE"
    assert assessment["entry_blocking"] is False


def test_signal_cross_records_its_position_relative_to_zero_line():
    below = ies._last_signal_cross(
        pd.Series([-2.0, -1.0, -0.5]),
        pd.Series([-1.5, -1.2, -1.1]),
    )
    above = ies._last_signal_cross(
        pd.Series([-0.2, 0.1, 0.5]),
        pd.Series([-0.1, 0.0, 0.1]),
    )
    assert below["cross_direction"] == "BULLISH"
    assert below["zero_position"] == "BELOW_ZERO"
    assert below["cross_age_bars"] == 1
    assert above["cross_direction"] == "BULLISH"
    assert above["zero_position"] == "ABOVE_ZERO"



def test_recent_indicator_zero_line_cross_adds_directional_confirmation():
    assessment = ies.build_momentum_assessment({
        **_component("BULLISH", "NONE", None, "ABOVE_ZERO"),
        "macd_zero_cross_direction": "BULLISH",
        "macd_zero_cross_age_bars": 0,
    }, "BUY")
    assert assessment["components"]["macd"]["points"] == 8
    assert assessment["components"]["macd"]["zero_line_confirmation"] is True
    assert assessment["grade"] == "MODERATE"


def test_zero_line_cross_is_detected_as_its_own_event():
    bullish = ies._last_zero_cross(pd.Series([-1.0, -0.2, 0.1, 0.4]))
    bearish = ies._last_zero_cross(pd.Series([1.0, 0.2, -0.1, -0.4]))
    assert bullish == {"direction": "BULLISH", "age_bars": 1}
    assert bearish == {"direction": "BEARISH", "age_bars": 1}


def test_signal_cross_at_zero_line_gets_near_maximum_score():
    assessment = ies.build_momentum_assessment({
        **_component("BULLISH", "BULLISH", 0, "AT_ZERO"),
    }, "BUY")
    assert assessment["components"]["macd"]["points"] == 9
    assert assessment["components"]["macd"]["early_cross"] is False
