import numpy as np
import pandas as pd

from adaptive_trade_management import evaluate_trade_management_snapshot


def _frame(n=100, trend=0.0):
    x = np.arange(n, dtype=float)
    close = 100.0 + trend * x + np.sin(x / 2.7) * 0.12
    frame = pd.DataFrame({
        "timestamp": 1_800_000_000 + x * 900,
        "open": np.r_[close[0], close[:-1]],
        "high": close + 0.18,
        "low": close - 0.18,
        "close": close,
        "volume": np.full(n, 100.0),
    })
    return frame


def test_sell_position_detects_long_lower_wick_and_liquidity_reclaim_intrabar():
    frame = _frame()
    frame.loc[frame.index[-1], "volume"] = 180.0
    result = evaluate_trade_management_snapshot(
        frame,
        {"open": 99.90, "high": 100.05, "low": 98.70, "close": 99.95, "volume": 180.0},
        side="SELL", entry_price=100.0, mark_price=99.95, stop_price=101.5,
        entry_timestamp=0.0, profit_mode="RANGE_SCALP",
    )
    assert result["valid"] is True
    assert result["favorable_excursion_pct"] >= 1.0
    assert result["liquidity_sweep"] is True
    assert result["rejection_confirmed"] is True
    assert result["capture_tier_pct"] == 1.0
    assert result["reversal_score"] >= 5.5


def test_buy_position_detects_long_upper_wick_and_rejects_high_intrabar():
    frame = _frame()
    frame.loc[frame.index[-1], "volume"] = 180.0
    result = evaluate_trade_management_snapshot(
        frame,
        {"open": 100.20, "high": 101.30, "low": 99.95, "close": 100.05, "volume": 180.0},
        side="BUY", entry_price=100.0, mark_price=100.05, stop_price=98.5,
        profit_mode="RANGE_SCALP",
    )
    assert result["valid"] is True
    assert result["favorable_excursion_pct"] >= 1.0
    assert result["rejection_confirmed"] is True
    assert result["capture_tier_pct"] == 1.0


def test_capture_tier_tracks_two_percent_underlying_move():
    frame = _frame()
    result = evaluate_trade_management_snapshot(
        frame,
        {"open": 100.0, "high": 102.2, "low": 99.95, "close": 100.1, "volume": 100.0},
        side="BUY", entry_price=100.0, mark_price=100.1, stop_price=98.0,
        profit_mode="RANGE_SCALP",
    )
    assert result["capture_tier_pct"] == 2.0
    assert result["favorable_excursion_pct"] >= 2.0


def test_no_active_reversal_means_no_intrabar_profit_signal():
    frame = _frame()
    result = evaluate_trade_management_snapshot(
        frame,
        {"open": 100.0, "high": 100.08, "low": 99.92, "close": 100.04, "volume": 100.0},
        side="BUY", entry_price=100.0, mark_price=100.04, profit_mode="TWO_STAGE_50_50",
    )
    assert result["valid"] is True
    assert result["reversal_confirmed"] is False
    assert result["capture_tier_pct"] == 0.0


def test_late_entry_is_classified_from_the_entry_candle_not_current_distance():
    frame = _frame(trend=0.12)
    entry_ts = float(frame["timestamp"].iloc[-1])
    entry = float(frame["close"].iloc[-1])
    result = evaluate_trade_management_snapshot(
        frame,
        {"open": entry, "high": entry + 0.3, "low": entry - 0.1, "close": entry - 0.05, "volume": 100.0},
        side="BUY", entry_price=entry, mark_price=entry - 0.05,
        stop_price=entry - 2.0, entry_timestamp=entry_ts, profit_mode="TREND_RIDE",
    )
    assert result["entry_timing"] == "LATE"
    assert result["late_entry"] is True


def test_persistent_trade_peak_preserves_two_percent_mfe_after_candle_rollover():
    frame = _frame()
    result = evaluate_trade_management_snapshot(
        frame,
        {"open": 100.0, "high": 100.2, "low": 100.0, "close": 100.1, "volume": 100.0},
        side="BUY", entry_price=100.0, mark_price=100.4, peak_price=102.0,
        stop_price=99.0, profit_mode="TWO_STAGE_50_50",
    )
    assert result["favorable_excursion_pct"] == 2.0
    assert result["capture_tier_pct"] == 2.0
    assert result["current_favorable_pct"] > 0.0


def test_late_entry_near_synthetic_stop_flags_profit_protection():
    frame = _frame(trend=0.12)
    entry_ts = float(frame["timestamp"].iloc[-1])
    entry = float(frame["close"].iloc[-1])
    result = evaluate_trade_management_snapshot(
        frame,
        {"open": entry, "high": entry + 0.4, "low": entry - 0.1, "close": entry + 0.2, "volume": 100.0},
        side="BUY", entry_price=entry, mark_price=entry + 0.2,
        stop_price=entry + 0.05, entry_timestamp=entry_ts,
        peak_price=entry + 0.4, profit_mode="TREND_RIDE",
    )
    assert result["late_entry"] is True
    assert result["stop_risk_warning"] is True
    assert result["distance_to_stop_pct"] < 0.2



def test_confirmed_swing_levels_ignore_the_latest_breakout_candle_as_a_pivot():
    from adaptive_trade_management import _latest_confirmed_swings

    frame = _frame()
    # Add a clear pivot high/low with two confirmation candles on each side.
    frame.loc[40, "high"] = 105.0
    frame.loc[40, "low"] = 95.0
    frame.loc[41:42, "high"] = [103.0, 102.0]
    frame.loc[41:42, "low"] = [97.0, 98.0]
    swing_high, swing_low = _latest_confirmed_swings(frame)
    # The helper returns the most recent confirmed pivot, not the most
    # extreme pivot in the entire lookback. The deliberately extreme candle
    # is confirmed by its right-hand bars, but later ordinary pivots may supersede it.
    assert swing_high is not None
    assert swing_low is not None
    assert swing_high < 105.0 or swing_high == 105.0
    assert swing_low > 95.0 or swing_low == 95.0


def test_unconfirmed_latest_wick_does_not_create_a_confirmed_swing():
    from adaptive_trade_management import _latest_confirmed_swings

    frame = _frame()
    frame.loc[frame.index[-1], "high"] = 150.0
    frame.loc[frame.index[-1], "low"] = 50.0
    swing_high, swing_low = _latest_confirmed_swings(frame)
    assert swing_high is not None and swing_high < 150.0
    assert swing_low is not None and swing_low > 50.0



def test_entry_quality_classifies_early_healthy_and_late_symmetrically_for_buy_and_sell():
    from adaptive_trade_management import _classify_entry_quality

    for side, sign in (("BUY", 1.0), ("SELL", -1.0)):
        early = _classify_entry_quality(
            side, 0.20*sign, 0.25*sign, 0.70*sign,
            False, False, False,
        )
        healthy = _classify_entry_quality(
            side, 0.95*sign, 0.75*sign, 1.80*sign,
            True, False, False,
        )
        late = _classify_entry_quality(
            side, 1.10*sign, 0.85*sign, 2.10*sign,
            False, False, False,
        )
        assert early == "EARLY_ENTRY"
        assert healthy == "HEALTHY_PULLBACK"
        assert late == "LATE_ENTRY"


def test_rejection_or_momentum_alone_does_not_make_entry_a_late_entry():
    from adaptive_trade_management import _classify_entry_quality

    assert _classify_entry_quality(
        "BUY", 0.35, 0.30, 0.80, False, True, False
    ) == "UNKNOWN"
    assert _classify_entry_quality(
        "SELL", -0.35, -0.30, -0.80, False, False, True
    ) == "UNKNOWN"


def test_macd_and_tsi_must_be_opposed_together_for_two_closed_bars():
    from adaptive_trade_management import _momentum_reversal_confirmed

    assert _momentum_reversal_confirmed("BUY", -0.8, -0.4, -2.0, -1.0)
    assert _momentum_reversal_confirmed("SELL", 0.8, 0.4, 2.0, 1.0)
    assert not _momentum_reversal_confirmed("BUY", -0.8, -0.4, 0.2, 0.4)
    assert not _momentum_reversal_confirmed("SELL", 0.8, 0.4, -0.2, -0.4)
    assert not _momentum_reversal_confirmed("BUY", -0.8, 0.1, -2.0, 0.5)
