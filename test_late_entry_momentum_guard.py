import pandas as pd
import numpy as np

from late_entry_momentum_guard import indicator_snapshot


def candles(n=180, trend=1.0, noise=0.02):
    rng = np.random.default_rng(42)
    returns = np.full(n, trend * 0.0005) + rng.normal(0, noise * 0.001, n)
    close = 100 * np.exp(np.cumsum(returns))
    return pd.DataFrame({"close": close})


def test_insufficient_data_is_fail_safe():
    result = indicator_snapshot(candles(20), "BUY")
    assert result["valid"] is False
    assert result["late_entry"] is False


def test_invalid_side_is_not_classified():
    result = indicator_snapshot(candles(), "HOLD")
    assert result["valid"] is False
    assert result["late_entry"] is False


def test_indicator_snapshot_has_both_touch_channels():
    result = indicator_snapshot(candles(), "BUY")
    assert result["valid"] is True
    assert isinstance(result["macd_touch"], bool)
    assert isinstance(result["tsi_touch"], bool)
    assert isinstance(result["evidence"], list)


def test_proximity_alone_is_not_late_entry():
    # A modest directional market can show an isolated line touch without
    # satisfying the multi-factor adverse-momentum classification.
    frame = candles()
    result = indicator_snapshot(frame, "BUY")
    assert result["valid"] is True
    assert result["late_entry"] is False



def test_both_oscillators_opposing_with_convergence_arms_late_entry():
    rising = 100 * np.exp(np.cumsum(np.full(130, 0.001)))
    reversal = np.linspace(rising[-1], rising[-1] * 0.94, 50)
    frame = pd.DataFrame({"close": np.concatenate([rising, reversal])})
    result = indicator_snapshot(frame, "BUY")
    assert result["valid"] is True
    assert result["late_entry"] is True
    assert "macd_opposes_trade" in result["evidence"]
    assert "tsi_opposes_trade" in result["evidence"]
