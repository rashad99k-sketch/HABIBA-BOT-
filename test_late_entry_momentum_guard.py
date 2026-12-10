import pandas as pd
import numpy as np

from late_entry_momentum_guard import indicator_snapshot, entry_risk_decision, _has_sustained_opposition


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



def test_sell_entry_is_blocked_when_downtrend_reverses_up_at_authorization():
    falling = 100 * np.exp(np.cumsum(np.full(130, -0.001)))
    reversal = np.linspace(falling[-1], falling[-1] * 1.06, 50)
    frame = pd.DataFrame({"close": np.concatenate([falling, reversal])})
    decision = entry_risk_decision(frame, "SELL")
    assert decision["blocked"] is True
    assert decision["reason"] == "late_entry_opposing_momentum_at_authorization"
    assert "macd_opposes_trade" in decision["snapshot"]["evidence"]
    assert "tsi_opposes_trade" in decision["snapshot"]["evidence"]
    assert decision["snapshot"]["late_entry"] is True


def test_buy_entry_is_blocked_when_uptrend_reverses_down_at_authorization():
    rising = 100 * np.exp(np.cumsum(np.full(130, 0.001)))
    reversal = np.linspace(rising[-1], rising[-1] * 0.94, 50)
    frame = pd.DataFrame({"close": np.concatenate([rising, reversal])})
    decision = entry_risk_decision(frame, "BUY")
    assert decision["blocked"] is True
    assert decision["reason"] == "late_entry_opposing_momentum_at_authorization"


def test_entry_gate_allows_supportive_momentum():
    decision = entry_risk_decision(candles(180, trend=-1.0, noise=0.02), "SELL")
    assert decision["blocked"] is False
    assert decision["snapshot"]["late_entry"] is False


def test_small_indicator_values_around_zero_do_not_veto_supportive_setup():
    decision = entry_risk_decision(candles(180, trend=-1.0, noise=0.02), "SELL")
    assert decision["blocked"] is False
    assert abs(decision["snapshot"]["tsi_gap"]) <= 1.0


def test_single_oscillator_opposition_without_cross_is_not_a_confirmed_reversal():
    # A small pullback inside a sustained SELL move may pull one oscillator
    # against the position; without a confirmed cross in both channels it waits.
    falling = 100 * np.exp(np.cumsum(np.full(150, -0.0007)))
    pullback = np.linspace(falling[-1], falling[-1] * 1.003, 5)
    resumed = np.linspace(pullback[-1], pullback[-1] * 0.998, 25)
    frame = pd.DataFrame({"close": np.concatenate([falling, pullback, resumed])})
    snapshot = indicator_snapshot(frame, "SELL")
    assert snapshot["valid"] is True
    assert snapshot["late_entry"] is False


def test_single_oscillator_persistent_but_improving_momentum_does_not_veto():
    # A steady opposing MACD histogram is not a fresh reversal without TSI support.
    frame = candles(180, trend=-1.0, noise=0.0)
    snapshot = indicator_snapshot(frame, "BUY")
    assert snapshot["valid"] is True
    assert snapshot["late_entry"] is False


def test_entry_gate_fails_closed_when_momentum_data_is_unavailable():
    decision = entry_risk_decision(candles(20), "SELL")
    assert decision["blocked"] is True
    assert decision["reason"] == "entry_momentum_data_unavailable"



def test_sustained_macd_opposition_blocks_only_when_persistent_and_material():
    assert _has_sustained_opposition([0.02, 0.03, 0.01], 1.0, 0.008) is True
    assert _has_sustained_opposition([-0.02, -0.03, -0.01], -1.0, 0.008) is True
    # One adverse bar is not enough; nor are tiny numerical fluctuations.
    assert _has_sustained_opposition([0.02, -0.03, -0.01], 1.0, 0.008) is False
    assert _has_sustained_opposition([0.0001, 0.0002, -0.0001], 1.0, 0.008) is False
