import numpy as np
import pandas as pd
import pytest
import trend_momentum_authority as authority

from trend_momentum_authority import (
    MIN_CLOSED_BARS,
    calculate_authority_indicators,
    classify_ema9_context,
    evaluate_early_momentum_gate,
    evaluate_loss_reversal,
)


def _ohlcv(close, wick=0.20):
    close = np.asarray(close, dtype=float)
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({
        "timestamp": np.arange(len(close), dtype=np.int64) * 900_000,
        "open": open_,
        "high": np.maximum(open_, close) + wick,
        "low": np.minimum(open_, close) - wick,
        "close": close,
        "volume": np.full(len(close), 100.0),
    })


def _early_turn(direction="BUY", ramp_bars=6):
    x = np.arange(100, dtype=float)
    base = 100.0 - 0.005 * x + 0.04 * np.sin(x / 3.0)
    close = base.copy()
    ramp = np.linspace(0.005, ramp_bars * 0.005, ramp_bars)
    close[-ramp_bars:] = close[-ramp_bars - 1] + ramp
    if direction == "SELL":
        close = 200.0 - close
    return _ohlcv(close)


def _structural_evidence():
    return ["sweep", "reclaim", "closed_mss", "post_mss_retest:OB", "directional_trigger"]


def test_minimum_history_is_80_closed_candles():
    result = evaluate_early_momentum_gate(_early_turn().iloc[: MIN_CLOSED_BARS - 1], "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "INSUFFICIENT_CLOSED_HISTORY"
    assert result["required"] == MIN_CLOSED_BARS


def test_buy_accepts_early_macd_tsi_alignment_before_full_expansion():
    result = evaluate_early_momentum_gate(
        _early_turn("BUY"), "BUY", "LIQUIDITY_SWEEP_REVERSAL", _structural_evidence()
    )
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "EARLY_MACD_TSI_ALIGNMENT"
    assert result["macd"] in {"EARLY", "SUPPORTING"}
    assert result["tsi"] in {"EARLY", "SUPPORTING"}
    assert result["ema9"] == "CONFIRMED"
    assert result["tsi_parameters"] == "25,13,13"
    assert result["macd_parameters"] == "12,26,9"
    assert result["momentum_alignment_age_bars"] <= 5


def test_sell_uses_the_mirrored_early_alignment_logic():
    result = evaluate_early_momentum_gate(
        _early_turn("SELL"), "SELL", "LIQUIDITY_SWEEP_REVERSAL", _structural_evidence()
    )
    assert result["status"] == "ACCEPT"
    assert result["macd"] in {"EARLY", "SUPPORTING"}
    assert result["tsi"] in {"EARLY", "SUPPORTING"}
    assert result["ema9"] == "CONFIRMED"


def test_mature_alignment_is_not_chased_without_a_new_retest():
    result = evaluate_early_momentum_gate(
        _early_turn("BUY", ramp_bars=12), "BUY", "", []
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "MACD_TSI_ALIGNMENT_ALREADY_MATURE"
    assert result["momentum_alignment_age_bars"] > 5


def test_valid_retest_can_restart_an_established_alignment_without_chasing():
    result = evaluate_early_momentum_gate(
        _early_turn("BUY", ramp_bars=12),
        "BUY",
        "TREND_CONTINUATION_RETEST",
        ["BOS", "displacement", "RETEST:OB", "post_retest_trigger"],
    )
    assert result["status"] == "ACCEPT"
    assert result["momentum_alignment_age_bars"] > 5
    assert result["fresh_retest_evidence"] is True
    assert result["ema9_distance_atr"] <= result["entry_extension_limit_atr"]


@pytest.mark.parametrize("direction", ["BUY", "SELL"])
def test_ema9_extension_does_not_veto_aligned_macd_tsi_entry(direction):
    frame = _early_turn(direction, ramp_bars=6)
    signed_extension = 0.75 if direction == "BUY" else -0.75
    frame.loc[frame.index[-1], "close"] += signed_extension
    if direction == "BUY":
        frame.loc[frame.index[-1], "high"] = max(
            frame.loc[frame.index[-1], "high"], frame.loc[frame.index[-1], "close"] + 0.01
        )
    else:
        frame.loc[frame.index[-1], "low"] = min(
            frame.loc[frame.index[-1], "low"], frame.loc[frame.index[-1], "close"] - 0.01
        )

    result = evaluate_early_momentum_gate(
        frame, direction, "LIQUIDITY_SWEEP_REVERSAL", _structural_evidence()
    )
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "EARLY_MACD_TSI_ALIGNMENT"
    assert result["macd"] in {"EARLY", "SUPPORTING"}
    assert result["tsi"] in {"EARLY", "SUPPORTING"}
    assert result["ema9_distance_atr"] > result["entry_extension_limit_atr"]
    assert result["ema9_role"] == "ADVISORY_ONLY"
    assert result["ema9_extension_state"] == "EXTENDED"
    assert result["ema9_advisory"] == "EXTENDED_MONITOR_FOR_PULLBACK"


@pytest.mark.parametrize(
    "direction,values",
    [
        ("BUY", dict(close=102.0, previous_close=101.0, open_price=101.0, high=102.2, low=99.9, ema9=100.0, previous_ema9=99.8)),
        ("SELL", dict(close=98.0, previous_close=99.0, open_price=99.0, high=100.1, low=97.8, ema9=100.0, previous_ema9=100.2)),
    ],
)
def test_ema9_pullback_reclaim_is_reported_as_advice_for_both_sides(direction, values):
    result = classify_ema9_context(
        direction, **values, atr=1.0, extension_limit_atr=1.10
    )
    assert result["ema9_role"] == "ADVISORY_ONLY"
    assert result["ema9_pullback_state"] == "RECLAIMED"
    assert result["ema9_advisory"] == "PULLBACK_RECLAIM_CONFIRMED"


def test_ema9_pullback_testing_and_lost_states_are_diagnostic_only():
    testing = classify_ema9_context(
        "BUY", close=100.05, previous_close=101.0, open_price=100.0,
        high=100.2, low=99.95, ema9=100.0, previous_ema9=99.8,
        atr=1.0, extension_limit_atr=1.10,
    )
    lost = classify_ema9_context(
        "BUY", close=99.70, previous_close=101.0, open_price=100.0,
        high=100.1, low=99.5, ema9=100.0, previous_ema9=99.8,
        atr=1.0, extension_limit_atr=1.10,
    )
    assert testing["ema9_pullback_state"] == "TESTING"
    assert lost["ema9_pullback_state"] == "LOST"
    assert testing["ema9_role"] == lost["ema9_role"] == "ADVISORY_ONLY"


def test_unconfirmed_ema9_is_advisory_and_does_not_veto_aligned_entry(monkeypatch):
    original_calculate = authority.calculate_authority_indicators

    def adverse_ema_context(frame):
        result = original_calculate(frame)
        if result.get("status") == "OK":
            result["ema9"] = result["close"] + 0.10
        return result

    monkeypatch.setattr(authority, "calculate_authority_indicators", adverse_ema_context)
    result = authority.evaluate_early_momentum_gate(
        _early_turn("BUY"), "BUY", "LIQUIDITY_SWEEP_REVERSAL", _structural_evidence()
    )
    assert result["status"] == "ACCEPT"
    assert result["ema9"] == "WAITING"
    assert result["ema9_role"] == "ADVISORY_ONLY"
    assert result["ema9_price_side"] == "COUNTER_SIDE"


def test_tsi_uses_signal_length_13_not_7():
    frame = _early_turn("BUY")
    close = frame["close"]
    momentum = close.diff()
    smoothed = momentum.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    smoothed_abs = momentum.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100.0 * smoothed / smoothed_abs.replace(0.0, np.nan)
    expected_signal = tsi.ewm(span=13, adjust=False).mean().iloc[-1]
    actual = calculate_authority_indicators(frame)
    assert actual["status"] == "OK"
    assert actual["tsi_signal"] == pytest.approx(expected_signal)


def test_loss_reversal_requires_macd_tsi_and_ema9_for_two_closed_bars():
    x = np.arange(160, dtype=float)
    close = 100.0 * np.exp(-0.0015 * x + 0.005 * np.sin(x / 2.7 + np.pi))
    result = evaluate_loss_reversal(_ohlcv(close), "BUY")
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "MACD_TSI_EMA9_CONFIRMED_LOSS_REVERSAL"
    assert result["macd"] == "REVERSING"
    assert result["tsi"] == "REVERSING"
    assert result["ema9"] == "REVERSING"
    assert result["confirmation_bars"] == 2


def test_loss_reversal_waits_when_tsi_or_ema9_does_not_confirm():
    x = np.arange(160, dtype=float)
    close = 100.0 * np.exp(-0.0015 * x + 0.005 * np.sin(x / 2.7 + np.pi))
    close[-2:] = close[-3] + np.array([0.08 * 0.4, 0.08])
    result = evaluate_loss_reversal(_ohlcv(close), "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "MACD_TSI_EMA9_REVERSAL_NOT_CONFIRMED"
    assert result["macd"] == "REVERSING"
    assert result["tsi"] == "NOT_CONFIRMED"


def test_invalid_side_is_rejected():
    result = evaluate_early_momentum_gate(_early_turn(), "HOLD")
    assert result["status"] == "REJECT"
    assert result["reason"] == "INVALID_ENTRY_SIDE"

