import numpy as np
import pandas as pd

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
    x = np.arange(180, dtype=float)
    close = 100.0 + 0.055 * x + 0.45 * np.sin(x / 8.0)
    close[-8:] = np.array([close[-9] + 0.65, close[-9] + 0.55, close[-9] + 0.38,
                           close[-9] + 0.18, close[-9] - 0.02, close[-9] - 0.25,
                           close[-9] - 0.48, close[-9] - 0.70])
    result = evaluate_macd_anti_chase(frame_from_close(close), "BUY")
    assert result["decision"] == "BLOCK"
    assert result["reason"] == "MATURE_BULL_CYCLE_BEARISH_CROSS"
    assert result["cross_direction"] == "BEARISH"
    assert result["zero_line_location_at_cross"] == "ABOVE_ZERO"


def test_recent_bullish_cross_below_zero_blocks_late_sell():
    # Symmetric mature negative MACD cycle and bullish crossover below zero.
    x = np.arange(180, dtype=float)
    close = 120.0 - 0.055 * x + 0.45 * np.sin(x / 8.0)
    close[-8:] = np.array([close[-9] - 0.65, close[-9] - 0.55, close[-9] - 0.38,
                           close[-9] - 0.18, close[-9] + 0.02, close[-9] + 0.25,
                           close[-9] + 0.48, close[-9] + 0.70])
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
