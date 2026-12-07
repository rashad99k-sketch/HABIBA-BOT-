import numpy as np
import pandas as pd
import pytest

from macd_anti_chase import evaluate_macd_anti_chase


def frame_from_close(close):
    close = np.asarray(close, dtype=float)
    spread = np.full(len(close), 0.002, dtype=float)
    return pd.DataFrame({
        "open": close - spread * 0.15,
        "high": close + spread,
        "low": close - spread,
        "close": close,
        "volume": np.full(len(close), 1000.0),
    })


def rising_market(n=100):
    x = np.arange(n, dtype=float)
    return 100.0 + 0.12 * x + 0.22 * np.sin(x / 3.2)


def falling_market(n=100):
    x = np.arange(n, dtype=float)
    return 120.0 - 0.12 * x + 0.22 * np.sin(x / 3.2)


def test_missing_or_insufficient_closed_candles_waits_fail_safe():
    result = evaluate_macd_anti_chase(frame_from_close(np.linspace(1, 2, 30)), "BUY")
    assert result["decision"] == "WAIT"
    assert result["reason"] == "MACD_INSUFFICIENT_CLOSED_CANDLES"


def test_healthy_bullish_expansion_is_not_blocked():
    result = evaluate_macd_anti_chase(frame_from_close(rising_market()), "BUY")
    assert result["decision"] == "PASS"


def test_recent_bearish_cross_above_zero_blocks_late_buy():
    # Build a mature positive MACD cycle, then force a clean closed-candle
    # bearish MACD/signal crossover while MACD itself remains above zero.
    x = np.arange(200, dtype=float)
    close = 100.0 + 0.02 * x + 0.10 * np.sin(2.0 * np.pi * x / 8.0)
    close[-8:] = close[-9] + np.array([0.90, 0.80, 0.65, 0.45, 0.20, -0.10, -0.45, -0.80])
    result = evaluate_macd_anti_chase(frame_from_close(close), "BUY")
    assert result["decision"] == "BLOCK"
    assert result["reason"] == "MATURE_BULL_CYCLE_BEARISH_CROSS"
    assert result["cross_direction"] == "BEARISH"
    assert result["zero_line_location_at_cross"] == "ABOVE_ZERO"


def test_recent_bullish_cross_below_zero_blocks_late_sell():
    # Symmetric mature negative MACD cycle and bullish crossover below zero.
    x = np.arange(200, dtype=float)
    close = 120.0 - 0.02 * x + 0.10 * np.sin(2.0 * np.pi * x / 8.0)
    close[-8:] = close[-9] - np.array([0.90, 0.80, 0.65, 0.45, 0.20, -0.10, -0.45, -0.80])
    result = evaluate_macd_anti_chase(frame_from_close(close), "SELL")
    assert result["decision"] == "BLOCK"
    assert result["reason"] == "MATURE_BEAR_CYCLE_BULLISH_CROSS"
    assert result["cross_direction"] == "BULLISH"
    assert result["zero_line_location_at_cross"] == "BELOW_ZERO"


def test_opposing_cross_on_wrong_zero_line_side_does_not_trigger_hard_block():
    close = falling_market()
    close[-5:] = close[-6] + np.arange(1, 6, dtype=float) * 0.35
    result = evaluate_macd_anti_chase(frame_from_close(close), "BUY")
    assert result["decision"] != "BLOCK"


def test_filter_is_symmetric_and_never_generates_a_trade_direction():
    for side in ("BUY", "SELL"):
        result = evaluate_macd_anti_chase(frame_from_close(rising_market()), side)
        assert result["decision"] in {"PASS", "WAIT", "BLOCK"}
        assert result["role"] == "ANTI_CHASE_ONLY_NOT_ENTRY_SIGNAL"
        assert "trade_side" not in result


def test_invalid_side_waits():
    result = evaluate_macd_anti_chase(frame_from_close(rising_market()), "LONG")
    assert result["decision"] == "WAIT"
    assert result["reason"] == "INVALID_SIDE"



def test_macd_matches_tv_9_26_12_ema_calculation():
    close = pd.Series(rising_market())
    expected_line = close.ewm(span=9, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    expected_signal = expected_line.ewm(span=12, adjust=False).mean()
    result = evaluate_macd_anti_chase(frame_from_close(close.to_numpy()), "BUY")
    assert result["macd_settings"] == {"fast": 9, "slow": 26, "signal": 12}
    assert result["macd_line"] == pytest.approx(expected_line.iloc[-1])
    assert result["signal_line"] == pytest.approx(expected_signal.iloc[-1])


def test_guard_uses_only_closed_frame_and_never_mutates_input():
    frame = frame_from_close(rising_market())
    before = frame.copy(deep=True)
    evaluate_macd_anti_chase(frame, "BUY")
    pd.testing.assert_frame_equal(frame, before)


def test_opposing_cross_veto_blocks_buy_even_when_cross_is_below_zero():
    x = np.arange(200, dtype=float)
    close = 120.0 - 0.02 * x + 0.10 * np.sin(2.0 * np.pi * x / 8.0)
    close[-8:] = close[-9] + np.array([0.90, 0.80, 0.65, 0.45, 0.20, -0.10, -0.45, -0.80])
    result = evaluate_macd_anti_chase(
        frame_from_close(close), "BUY",
        opposing_cross_only=True, ignore_zero_line=True,
    )
    assert result["decision"] == "BLOCK"
    assert result["cross_direction"] == "BEARISH"
    assert result["zero_line_location_at_cross"] == "BELOW_ZERO"


def test_opposing_cross_veto_blocks_sell_even_when_cross_is_above_zero():
    x = np.arange(200, dtype=float)
    close = 100.0 + 0.02 * x + 0.10 * np.sin(2.0 * np.pi * x / 8.0)
    close[-8:] = close[-9] - np.array([0.90, 0.80, 0.65, 0.45, 0.20, -0.10, -0.45, -0.80])
    result = evaluate_macd_anti_chase(
        frame_from_close(close), "SELL",
        opposing_cross_only=True, ignore_zero_line=True,
    )
    assert result["decision"] == "BLOCK"
    assert result["cross_direction"] == "BULLISH"
    assert result["zero_line_location_at_cross"] == "ABOVE_ZERO"


def test_opposing_cross_only_mode_does_not_apply_soft_exhaustion_wait():
    aligned_rise = np.linspace(100.0, 120.0, 100)
    result = evaluate_macd_anti_chase(
        frame_from_close(aligned_rise), "BUY",
        opposing_cross_only=True, ignore_zero_line=True,
    )
    assert result["decision"] == "PASS"
    assert result["reason"] == "NO_ACTIVE_OPPOSING_MACD_CROSS"


def test_opposing_macd_state_remains_blocked_after_cross_is_older_than_two_bars():
    x = np.arange(200, dtype=float)
    close = 120.0 - 0.02 * x + 0.10 * np.sin(2.0 * np.pi * x / 8.0)
    close[-8:] = close[-9] + np.array([0.90, 0.80, 0.65, 0.45, 0.20, -0.10, -0.45, -0.80])
    close = np.concatenate([close, close[-1] + np.array([-0.2, -0.4, -0.6, -0.8])])
    result = evaluate_macd_anti_chase(
        frame_from_close(close), "BUY",
        opposing_cross_only=True, ignore_zero_line=True,
    )
    assert result["decision"] == "BLOCK"
    assert result["reason"] == "MACD_OPPOSING_STATE_ACTIVE"
