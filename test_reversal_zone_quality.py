import numpy as np
import pandas as pd

from roro_institutional import _reversal_zone_quality_score


def _frame():
    count = 60
    ts = 1_700_000_000_000 + np.arange(count) * 900_000
    close = np.full(count, 100.0)
    open_ = np.full(count, 100.0)
    high = np.full(count, 101.0)
    low = np.full(count, 99.0)
    volume = np.full(count, 100.0)

    # A decisive closed-candle displacement followed by a rejecting retest.
    open_[55], close[55], high[55], low[55] = 100.0, 102.0, 102.5, 99.8
    open_[57], close[57], high[57], low[57], volume[57] = 99.5, 100.3, 100.5, 98.5, 150.0
    return pd.DataFrame({
        "timestamp": ts, "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    })


def test_strong_fresh_sweep_zone_with_rejection_scores_high():
    frame = _frame()
    score, parts = _reversal_zone_quality_score(
        frame, "BUY", 55, 57, 98.5, 100.5, "ORDER_BLOCK",
        {"strength": 10.0, "direction": "BULLISH"}, int(frame.timestamp.iloc[-1] - 3 * 900_000), "SWEEP",
    )
    assert score >= 90.0
    assert parts["mss"] == 15.0
    assert parts["zone_quality"] == 20.0
    assert parts["freshness"] == 10.0
    assert parts["retest"] > 15.0


def test_weak_stale_zone_without_sweep_or_volume_scores_low():
    frame = _frame()
    frame.loc[57, "volume"] = 20.0
    score, parts = _reversal_zone_quality_score(
        frame, "BUY", 55, 57, 98.5, 100.5, "ORDER_BLOCK",
        {"strength": 5.0, "direction": "BULLISH"}, int(frame.timestamp.iloc[0]), "FAILED_AUCTION",
    )
    assert score < 75.0
    assert parts["zone_quality"] == 0.0
    assert parts["freshness"] == 0.0
    assert parts["volume"] == 0.0


def test_bearish_retest_is_scored_directionally():
    frame = _frame()
    frame.loc[55, ["open", "close", "high", "low"]] = [100.0, 98.0, 100.2, 97.5]
    frame.loc[57, ["open", "close", "high", "low", "volume"]] = [100.5, 99.7, 101.5, 99.5, 150.0]
    score, parts = _reversal_zone_quality_score(
        frame, "SELL", 55, 57, 99.5, 101.5, "ORDER_BLOCK",
        {"strength": 10.0, "direction": "BEARISH"}, int(frame.timestamp.iloc[-1] - 3 * 900_000), "SWEEP",
    )
    assert score >= 90.0
    assert parts["retest"] > 15.0


def test_invalid_inputs_fail_closed():
    frame = _frame()
    score, parts = _reversal_zone_quality_score(
        frame, "BUY", 999, 57, 98.5, 100.5, "ORDER_BLOCK",
        {"strength": 10.0}, int(frame.timestamp.iloc[-1]), "SWEEP",
    )
    assert score == 0.0
    assert parts == {}


def test_opposite_or_untyped_zone_cannot_earn_zone_quality():
    frame = _frame()
    _, parts = _reversal_zone_quality_score(
        frame, "BUY", 55, 57, 98.5, 100.5, "ORDER_BLOCK",
        {"strength": 10.0, "direction": "BEARISH"},
        int(frame.timestamp.iloc[-1] - 3 * 900_000), "SWEEP",
    )
    assert parts["zone_quality"] == 0.0


def test_support_and_resistance_require_matching_side_type():
    frame = _frame()
    _, buy_parts = _reversal_zone_quality_score(
        frame, "BUY", 55, 57, 98.5, 100.5, "SUPPORT",
        {"strength": 9.0, "type": "SUPPORT"},
        int(frame.timestamp.iloc[-1] - 3 * 900_000), "SWEEP",
    )
    _, sell_parts = _reversal_zone_quality_score(
        frame, "SELL", 55, 57, 99.5, 101.5, "RESISTANCE",
        {"strength": 9.0, "type": "RESISTANCE"},
        int(frame.timestamp.iloc[-1] - 3 * 900_000), "SWEEP",
    )
    assert buy_parts["zone_quality"] > 10.0
    assert sell_parts["zone_quality"] > 10.0
