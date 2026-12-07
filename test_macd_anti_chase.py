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


def bearish_cross_close(base=100.0, slope=0.02):
    x = np.arange(200, dtype=float)
    close = base + slope * x + 0.10 * np.sin(2.0 * np.pi * x / 8.0)
    close[-8:] = close[-9] + np.array([0.90, 0.80, 0.65, 0.45, 0.20, -0.10, -0.45, -0.80])
    return close


def bullish_cross_close(base=120.0, slope=-0.02):
    x = np.arange(200, dtype=float)
    close = base + slope * x + 0.10 * np.sin(2.0 * np.pi * x / 8.0)
    close[-8:] = close[-9] - np.array([0.90, 0.80, 0.65, 0.45, 0.20, -0.10, -0.45, -0.80])
    return close


def test_missing_or_insufficient_closed_candles_waits_fail_safe():
    result = evaluate_macd_anti_chase(frame_from_close(np.linspace(1, 2, 30)), "BUY")
    assert result["decision"] == "WAIT"
    assert result["reason"] == "MACD_INSUFFICIENT_CLOSED_CANDLES"


def test_healthy_bullish_expansion_is_not_blocked():
    result = evaluate_macd_anti_chase(frame_from_close(rising_market()), "BUY")
    assert result["decision"] == "PASS"


def test_buy_rejects_recent_bearish_cross_above_zero():
    result = evaluate_macd_anti_chase(frame_from_close(bearish_cross_close()), "BUY")
    assert result["decision"] == "BLOCK"
    assert result["reason"] == "OPPOSING_MACD_CROSS_CONFIRMED"
    assert result["cross_direction"] == "BEARISH"
    assert result["zero_line_location_at_cross"] == "ABOVE_ZERO"
    assert result["cross_age_bars"] <= 2


def test_sell_rejects_recent_bullish_cross_below_zero():
    result = evaluate_macd_anti_chase(frame_from_close(bullish_cross_close()), "SELL")
    assert result["decision"] == "BLOCK"
    assert result["reason"] == "OPPOSING_MACD_CROSS_CONFIRMED"
    assert result["cross_direction"] == "BULLISH"
    assert result["zero_line_location_at_cross"] == "BELOW_ZERO"
    assert result["cross_age_bars"] <= 2


def test_buy_rejects_bearish_cross_even_when_macd_is_below_zero():
    result = evaluate_macd_anti_chase(
        frame_from_close(bearish_cross_close(base=120.0, slope=-0.02)), "BUY"
    )
    assert result["decision"] == "BLOCK"
    assert result["zero_line_location_at_cross"] == "BELOW_ZERO"


def test_sell_rejects_bullish_cross_even_when_macd_is_above_zero():
    result = evaluate_macd_anti_chase(
        frame_from_close(bullish_cross_close(base=100.0, slope=0.02)), "SELL"
    )
    assert result["decision"] == "BLOCK"
    assert result["zero_line_location_at_cross"] == "ABOVE_ZERO"


def test_both_observed_tradingview_macd_profiles_are_checked():
    result = evaluate_macd_anti_chase(frame_from_close(bearish_cross_close()), "BUY")
    assert {item["name"] for item in result["macd_profiles"]} == {
        "TV_STANDARD", "CUSTOM_9_26_12"
    }
    assert {item["profile"] for item in result["opposing_crosses"]} == {
        "TV_STANDARD", "CUSTOM_9_26_12"
    }


def test_healthy_trend_is_not_blocked_by_macd_sign_alone():
    for side in ("BUY", "SELL"):
        result = evaluate_macd_anti_chase(frame_from_close(rising_market()), side)
        assert result["decision"] in {"PASS", "WAIT"}
        assert result["role"] == "ANTI_CHASE_ONLY_NOT_ENTRY_SIGNAL"


def test_invalid_side_waits():
    result = evaluate_macd_anti_chase(frame_from_close(rising_market()), "LONG")
    assert result["decision"] == "WAIT"
    assert result["reason"] == "INVALID_SIDE"


def test_standard_macd_matches_tradingview_12_26_9_ema_calculation():
    close = pd.Series(rising_market())
    expected_line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    expected_signal = expected_line.ewm(span=9, adjust=False).mean()
    result = evaluate_macd_anti_chase(frame_from_close(close.to_numpy()), "BUY")
    assert result["macd_settings"] == {"fast": 12, "slow": 26, "signal": 9}
    assert result["macd_line"] == pytest.approx(expected_line.iloc[-1])
    assert result["signal_line"] == pytest.approx(expected_signal.iloc[-1])


def test_guard_uses_only_closed_frame_and_never_mutates_input():
    frame = frame_from_close(rising_market())
    before = frame.copy(deep=True)
    evaluate_macd_anti_chase(frame, "BUY")
    pd.testing.assert_frame_equal(frame, before)
