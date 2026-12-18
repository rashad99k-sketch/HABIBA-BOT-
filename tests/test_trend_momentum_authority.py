import numpy as np
import pandas as pd

from trend_momentum_authority import evaluate_trend_momentum_gate


def _trend_frame(direction: str, bars: int = 160) -> pd.DataFrame:
    # Build a directional regime with a late, accelerating impulse so the
    # final closed bars have aligned MACD/TSI and an expanding histogram.
    n_tail = min(14, max(8, bars // 12))
    base = np.linspace(100.0, 120.0, bars - n_tail)
    increments = np.linspace(0.1, 1.0, n_tail)
    if direction == "up":
        close = np.concatenate([base, base[-1] + np.cumsum(increments)])
    else:
        down_base = np.linspace(120.0, 100.0, bars - n_tail)
        close = np.concatenate([down_base, down_base[-1] - np.cumsum(increments)])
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



def test_reversal_can_confirm_macd_tsi_before_lagging_ema50_100_regime_flips():
    # Long bearish regime followed by an accelerating bullish reversal leg.
    # MACD/TSI have turned up while EMA50 remains below EMA100.
    tail = 100.0 + np.cumsum(np.linspace(0.5, 4.0, 14))
    close = np.concatenate([np.linspace(200.0, 100.0, 130), tail])
    frame = pd.DataFrame({"close": close})
    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="LIQUIDITY_SWEEP_REVERSAL"
    )
    assert result["status"] == "ACCEPT"
    assert result["trend_required"] is False
    assert result["ema50"] < result["ema100"]
    assert result["macd"] == "SUPPORTING"
    assert result["tsi"] == "SUPPORTING"
    assert result["macd_histogram_expanding"] is True


def test_sell_reversal_can_confirm_before_bearish_ema_regime_flips():
    tail = 100.0 - np.cumsum(np.linspace(0.5, 4.0, 14))
    close = np.concatenate([np.linspace(100.0, 200.0, 130), tail])
    frame = pd.DataFrame({"close": close})
    result = evaluate_trend_momentum_gate(
        frame, "SELL", setup_type="EXHAUSTION_REVERSAL"
    )
    assert result["status"] == "ACCEPT"
    assert result["trend_required"] is False
    assert result["ema50"] > result["ema100"]
    assert result["macd"] == "SUPPORTING"
    assert result["tsi"] == "SUPPORTING"
    assert result["macd_histogram_expanding"] is True


def test_continuation_still_requires_primary_ema_trend_alignment():
    result = evaluate_trend_momentum_gate(
        _trend_frame("down"), "BUY", setup_type="TREND_CONTINUATION_RETEST"
    )
    assert result["status"] == "REJECT"
    assert result["reason"] == "M15_PRIMARY_TREND_OPPOSES_ENTRY"
    assert result["trend_required"] is True
