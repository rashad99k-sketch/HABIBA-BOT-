import numpy as np
import pandas as pd
import pytest

from institutional_momentum_gate import evaluate_institutional_momentum_gate


def _frame(values):
    close = pd.Series(values, dtype=float)
    prior = close.shift(1).fillna(close.iloc[0])
    return pd.DataFrame({
        "timestamp": np.arange(len(close), dtype=np.int64) * 60_000,
        "open": prior,
        "high": pd.concat([close, prior], axis=1).max(axis=1) + 0.5,
        "low": pd.concat([close, prior], axis=1).min(axis=1) - 0.5,
        "close": close,
        "volume": 1000.0,
    })


@pytest.mark.parametrize("side,values", [
    ("BUY", np.linspace(100, 180, 180) + 2 * np.sin(np.arange(180) / 3 + 4.0)),
    ("SELL", np.linspace(180, 100, 180) - 2 * np.sin(np.arange(180) / 3 + 4.0)),
])
def test_directional_macd_tsi_gate_accepts_aligned_closed_candles(side, values):
    result = evaluate_institutional_momentum_gate(
        _frame(values), side, "LIQUIDITY_SWEEP_REVERSAL"
    )
    assert result["valid"] is True
    assert result["allowed"] is True
    assert result["macd_aligned"] is True
    assert result["tsi_aligned"] is True
    assert result["ema_required"] is False
    assert result["closed_candle_only"] is True
    assert result["tsi_signal_period"] == 7


def test_reversal_does_not_inherit_continuation_ema_requirement():
    values = np.linspace(180, 100, 180) - 2 * np.sin(np.arange(180) / 3 + 4.0)
    result = evaluate_institutional_momentum_gate(_frame(values), "SELL", "FAILED_AUCTION_REVERSAL")
    assert result["valid"] and result["allowed"]
    assert result["ema_required"] is False


def test_trend_continuation_requires_ema50_ema100_regime():
    values = np.linspace(100, 180, 180) + 2 * np.sin(np.arange(180) / 3 + 4.0)
    result = evaluate_institutional_momentum_gate(_frame(values), "BUY", "TREND_CONTINUATION_RETEST")
    assert result["valid"] and result["allowed"]
    assert result["ema_required"] is True
    assert result["ema_aligned"] is True


def test_missing_timestamp_or_short_history_fails_closed():
    short = _frame(np.linspace(100, 110, 30))
    assert not evaluate_institutional_momentum_gate(short, "BUY", "LIQUIDITY_SWEEP_REVERSAL")["allowed"]
    assert not evaluate_institutional_momentum_gate(short.drop(columns=["timestamp"]), "BUY", "LIQUIDITY_SWEEP_REVERSAL")["allowed"]


def test_duplicate_timestamps_fail_closed():
    data = _frame(np.linspace(100, 150, 100))
    data.loc[99, "timestamp"] = data.loc[98, "timestamp"]
    result = evaluate_institutional_momentum_gate(data, "BUY", "LIQUIDITY_SWEEP_REVERSAL")
    assert not result["allowed"]
    assert result["reason"] == "timestamps_not_unique_and_ordered"


def test_invalid_side_and_nonfinite_data_fail_closed():
    data = _frame(np.linspace(100, 150, 100))
    assert not evaluate_institutional_momentum_gate(data, "HOLD", "LIQUIDITY_SWEEP_REVERSAL")["allowed"]
    data.loc[99, "close"] = np.nan
    assert not evaluate_institutional_momentum_gate(data, "BUY", "LIQUIDITY_SWEEP_REVERSAL")["allowed"]


def test_adx_below_18_blocks_all_entry_families():
    # Flat, low directional movement must not pass regardless of setup family.
    data = _frame(np.full(140, 100.0))
    for setup in ("LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL",
                  "EXHAUSTION_REVERSAL", "TREND_CONTINUATION_RETEST",
                  "ACCEPTANCE_CONTINUATION"):
        result = evaluate_institutional_momentum_gate(data, "BUY", setup)
        assert not result["allowed"]


def test_all_supported_setup_families_are_classified_explicitly():
    values = np.linspace(100, 180, 180) + 2 * np.sin(np.arange(180) / 3 + 4.0)
    data = _frame(values)
    families = (
        "LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL",
        "EXHAUSTION_REVERSAL", "TREND_CONTINUATION_RETEST",
        "ACCEPTANCE_CONTINUATION",
    )
    for setup in families:
        result = evaluate_institutional_momentum_gate(data, "BUY", setup)
        assert result["valid"], (setup, result)
        assert result["allowed"], (setup, result)
        assert result["ema_required"] is ("CONTINUATION" in setup or "TREND" in setup)
