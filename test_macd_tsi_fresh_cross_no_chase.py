import numpy as np
import pandas as pd

from macd_tsi_early_expansion_gate import (
    _cross_age,
    _price_extension_metrics,
    evaluate_early_expansion_gate,
)


def _frame(closes):
    close = np.asarray(closes, dtype=float)
    # Candle range scales with the instrument price so ATR ratios remain invariant.
    candle_range = np.maximum(np.abs(close) * 0.005, 1e-8)
    return pd.DataFrame({
        "high": close + candle_range,
        "low": close - candle_range,
        "close": close,
    })


def test_cross_age_detects_only_recent_directional_closed_bar_cross():
    main = pd.Series([-2.0, -1.0, 0.2, 0.5, 0.8])
    signal = pd.Series([0.0, 0.0, 0.0, 0.1, 0.2])
    assert _cross_age(main, signal, "BUY") is None  # cross is older than the allowed window

    fresh_main = pd.Series([-1.0, -0.2, 0.2, 0.5])
    fresh_signal = pd.Series([0.0, 0.0, 0.0, 0.1])
    assert _cross_age(fresh_main, fresh_signal, "BUY") == 1
    assert _cross_age(fresh_main, fresh_signal, "SELL") is None


def test_price_extension_is_atr_normalized_and_directional():
    closes = [100.0 + i * 0.05 for i in range(80)]
    frame = _frame(closes)
    buy = _price_extension_metrics(frame, "BUY", first_cross_age=1)
    sell = _price_extension_metrics(frame, "SELL", first_cross_age=1)
    assert buy is not None and sell is not None
    assert buy["move_from_cross_atr"] > 0
    assert sell["move_from_cross_atr"] < 0
    assert buy["ema9_extension_atr"] > 0
    assert sell["ema9_extension_atr"] < 0


def test_price_extension_is_scale_independent():
    closes = [100.0 + i * 0.05 for i in range(80)]
    base = _price_extension_metrics(_frame(closes), "BUY", 1)
    scaled = _price_extension_metrics(_frame([value * 100 for value in closes]), "BUY", 1)
    assert base is not None and scaled is not None
    assert abs(base["move_from_cross_atr"] - scaled["move_from_cross_atr"]) < 1e-8
    assert abs(base["ema9_extension_atr"] - scaled["ema9_extension_atr"]) < 1e-8


def test_flat_market_waits_instead_of_fabricating_fresh_cross():
    result = evaluate_early_expansion_gate(_frame([100.0] * 90), "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] in {
        "INDICATOR_WARMUP_OR_INVALID",
        "FRESH_MACD_AND_TSI_CROSSES_REQUIRED",
    }


def test_invalid_or_incomplete_candles_fail_closed():
    frame = _frame([100.0 + i * 0.1 for i in range(70)])
    frame.loc[69, "high"] = np.nan
    result = evaluate_early_expansion_gate(frame, "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "INSUFFICIENT_VALID_CLOSED_HISTORY"
