import numpy as np
import pandas as pd

from trend_momentum_authority import evaluate_loss_reversal, evaluate_trend_momentum_gate


def _frame(direction="up", bars=160):
    x = np.arange(bars, dtype=float)
    drift = 0.0015 if direction == "up" else -0.0015
    phase = 0.0 if direction == "up" else np.pi
    close = 100.0 * np.exp(drift * x + 0.005 * np.sin(x / 2.7 + phase))
    return pd.DataFrame({"close": close})


def test_authority_requires_110_closed_bars():
    result = evaluate_trend_momentum_gate(_frame("up", 109), "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "INSUFFICIENT_M15_CLOSED_HISTORY"


def test_entry_authority_accepts_only_aligned_buy_and_sell():
    assert evaluate_trend_momentum_gate(_frame("up"), "BUY")["status"] == "ACCEPT"
    assert evaluate_trend_momentum_gate(_frame("down"), "SELL")["status"] == "ACCEPT"
    assert evaluate_trend_momentum_gate(_frame("up"), "SELL")["status"] == "REJECT"


def test_loss_reversal_requires_both_indicators():
    frame = _frame("down")
    result = evaluate_loss_reversal(frame, "BUY")
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "MACD_TSI_CONFIRMED_LOSS_REVERSAL"


def test_loss_reversal_is_wait_for_insufficient_or_ambiguous_data():
    assert evaluate_loss_reversal(_frame("down", 80), "BUY")["status"] == "WAIT"
    assert evaluate_loss_reversal(_frame("up"), "BUY")["status"] == "WAIT"
