"""Compatibility coverage for the shared closed-candle momentum authority."""
from test_unified_macd_tsi_authority import (
    _early_turn, _structural_evidence, _ohlcv,
)
from trend_momentum_authority import evaluate_early_momentum_gate, evaluate_loss_reversal


def test_reversal_and_continuation_use_separate_setup_identity_but_shared_timing_gate():
    frame = _early_turn("BUY")
    reversal = evaluate_early_momentum_gate(
        frame, "BUY", "LIQUIDITY_SWEEP_REVERSAL", _structural_evidence()
    )
    continuation = evaluate_early_momentum_gate(
        frame, "BUY", "TREND_CONTINUATION_RETEST", ["BOS", "displacement", "RETEST:OB", "post_retest_trigger"]
    )
    assert reversal["status"] == continuation["status"] == "ACCEPT"
    assert reversal["setup_type"] != continuation["setup_type"]


def test_reversal_manager_uses_two_candle_macd_tsi_ema9_confirmation():
    import numpy as np
    x = np.arange(160, dtype=float)
    close = 100.0 * np.exp(-0.0015 * x + 0.005 * np.sin(x / 2.7 + np.pi))
    result = evaluate_loss_reversal(_ohlcv(close), "BUY")
    assert result["status"] == "ACCEPT"
    assert result["confirmation_bars"] == 2


def test_no_entry_when_direction_is_invalid():
    result = evaluate_early_momentum_gate(_early_turn(), "UNKNOWN")
    assert result["status"] == "REJECT"
    assert result["reason"] == "INVALID_ENTRY_SIDE"
