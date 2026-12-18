
import numpy as np
import pandas as pd

from trend_momentum_authority import evaluate_reversal_momentum_confirmation


def _momentum_frame(direction):
    rng = np.random.default_rng(42)
    noise = rng.normal(0.0, 0.01, 150)
    drift = np.linspace(0.0, 1.5, 150) if direction == "BUY" else np.linspace(0.0, -1.5, 150)
    close = 100.0 + drift + noise
    return pd.DataFrame({"close": close})


def test_reversal_momentum_accepts_directional_bullish_confirmation():
    result = evaluate_reversal_momentum_confirmation(_momentum_frame("BUY"), "BUY")
    assert result["status"] == "ACCEPT"
    assert result["macd"] == "SUPPORTING"
    assert result["tsi"] == "SUPPORTING"


def test_reversal_momentum_accepts_directional_bearish_confirmation():
    result = evaluate_reversal_momentum_confirmation(_momentum_frame("SELL"), "SELL")
    assert result["status"] == "ACCEPT"
    assert result["macd"] == "SUPPORTING"
    assert result["tsi"] == "SUPPORTING"


def test_reversal_momentum_waits_for_insufficient_history():
    result = evaluate_reversal_momentum_confirmation(pd.DataFrame({"close": [100.0] * 30}), "BUY")
    assert result["status"] == "WAIT"


def test_reversal_momentum_rejects_invalid_side():
    result = evaluate_reversal_momentum_confirmation(_momentum_frame("BUY"), "HOLD")
    assert result["status"] == "REJECT"
    assert result["reason"] == "INVALID_ENTRY_SIDE"
