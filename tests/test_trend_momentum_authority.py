import numpy as np
import pandas as pd

from trend_momentum_authority import (
    _cross_age,
    _expanding,
    _expanding_now,
    evaluate_trend_momentum_gate,
)


def _trend_frame(direction: str, bars: int = 160) -> pd.DataFrame:
    x = np.arange(bars, dtype=float)
    drift = 0.0015 if direction == "up" else -0.0015
    phase = 0.0 if direction == "up" else np.pi
    close = 100.0 * np.exp(drift * x + 0.005 * np.sin(x / 2.7 + phase))
    return pd.DataFrame({"close": close})


def test_steady_aligned_buy_is_not_accepted_as_fresh_entry():
    result = evaluate_trend_momentum_gate(_trend_frame("up"), "BUY")
    assert result["trend"] == "ALIGNED"
    assert result["status"] == "WAIT"
    assert result["reason"] in {
        "MOMENTUM_CROSS_NOT_AT_ONSET",
        "MOMENTUM_ONSET_NOT_CONFIRMED",
        "FRESH_MACD_TSI_CROSS_NOT_CONFIRMED",
    }


def test_steady_aligned_sell_is_not_accepted_as_fresh_entry():
    result = evaluate_trend_momentum_gate(_trend_frame("down"), "SELL")
    assert result["trend"] == "ALIGNED"
    assert result["status"] == "WAIT"
    assert result["reason"] in {
        "MOMENTUM_CROSS_NOT_AT_ONSET",
        "MOMENTUM_ONSET_NOT_CONFIRMED",
        "FRESH_MACD_TSI_CROSS_NOT_CONFIRMED",
    }


def test_buy_is_rejected_against_confirmed_bearish_m15_trend():
    result = evaluate_trend_momentum_gate(_trend_frame("down"), "BUY")
    assert result["status"] == "REJECT"
    assert result["reason"] == "M15_PRIMARY_TREND_OPPOSES_ENTRY"


def test_sell_is_rejected_against_confirmed_bullish_m15_trend():
    result = evaluate_trend_momentum_gate(_trend_frame("up"), "SELL")
    assert result["status"] == "REJECT"
    assert result["reason"] == "M15_PRIMARY_TREND_OPPOSES_ENTRY"


def test_insufficient_closed_history_fails_closed_to_wait():
    result = evaluate_trend_momentum_gate(_trend_frame("up", bars=60), "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "INSUFFICIENT_M15_CLOSED_HISTORY"


def test_invalid_side_is_rejected():
    result = evaluate_trend_momentum_gate(_trend_frame("up"), "HOLD")
    assert result["status"] == "REJECT"
    assert result["reason"] == "INVALID_ENTRY_SIDE"


def test_cross_age_is_measured_from_latest_closed_crossover():
    spread = pd.Series([-2.0, -1.0, 0.5, 1.0, 2.0])
    assert _cross_age(spread, 1) == 2
    assert _cross_age(-spread, -1) == 2


def test_expansion_requires_three_consecutive_directional_increases():
    assert _expanding(pd.Series([0.1, 0.2, 0.3]), 1)
    assert _expanding(pd.Series([-0.1, -0.2, -0.3]), -1)
    assert not _expanding(pd.Series([0.1, 0.3, 0.25]), 1)
    assert not _expanding(pd.Series([0.1, 0.2, 0.3]), -1)


def test_onset_expansion_needs_only_one_confirming_closed_bar():
    assert _expanding_now(pd.Series([0.0, 0.01]), 1)
    assert _expanding_now(pd.Series([0.0, -0.01]), -1)
    assert not _expanding_now(pd.Series([0.01, 0.01]), 1)
    assert not _expanding_now(pd.Series([0.01, -0.01]), 1)


def test_fresh_paired_cross_accepts_at_onset(monkeypatch):
    import trend_momentum_authority as authority

    x = np.arange(180, dtype=float)
    close = 100.0 * np.exp(0.00002 * x * x / 180.0)
    frame = pd.DataFrame({"close": close})
    tsi = pd.Series(np.linspace(-2.0, 2.0, len(frame)))
    signal = pd.Series(np.zeros(len(frame)))
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: 0)

    result = evaluate_trend_momentum_gate(frame, "BUY")
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_FRESH_MACD_TSI_CROSS_ONSET"
    assert result["fresh_cross_pair"] is True
    assert result["momentum_onset"] is True


def test_no_closed_data_waits():
    result = evaluate_trend_momentum_gate(None, "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "M15_CLOSED_DATA_UNAVAILABLE"
