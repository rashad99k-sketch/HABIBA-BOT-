import numpy as np
import pandas as pd

from trend_momentum_authority import evaluate_trend_momentum_gate


def _trend_frame(direction: str, bars: int = 160) -> pd.DataFrame:
    x = np.arange(bars, dtype=float)
    drift = 0.0015 if direction == "up" else -0.0015
    # Small deterministic oscillation preserves a realistic non-flat series
    # while keeping the terminal trend and momentum unambiguous.
    phase = 0.0 if direction == "up" else np.pi
    close = 100.0 * np.exp(drift * x + 0.005 * np.sin(x / 2.7 + phase))
    return pd.DataFrame({"close": close})


def test_buy_requires_m15_bullish_trend_and_both_momentum_indicators():
    result = evaluate_trend_momentum_gate(_trend_frame("up"), "BUY")
    assert result["status"] == "ACCEPT"
    assert result["trend"] == "ALIGNED"
    assert result["macd"] == "SUPPORTING"
    assert result["tsi"] == "SUPPORTING"


def test_sell_requires_m15_bearish_trend_and_both_momentum_indicators():
    result = evaluate_trend_momentum_gate(_trend_frame("down"), "SELL")
    assert result["status"] == "ACCEPT"
    assert result["trend"] == "ALIGNED"
    assert result["macd"] == "SUPPORTING"
    assert result["tsi"] == "SUPPORTING"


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
