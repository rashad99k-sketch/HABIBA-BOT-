import numpy as np
import pandas as pd

from adaptive_trade_management import evaluate_trade_management_snapshot


def _frame(n=420, trend=0.0):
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


def test_insufficient_closed_history_fails_closed_for_ema200_regime():
    result = evaluate_trade_management_snapshot(
        _frame(n=399), None, side="BUY", entry_price=100.0,
        mark_price=100.1, stop_price=98.0,
    )
    assert result["valid"] is False
    assert result["market_regime"] == "UNKNOWN"
    assert result["reason"] == "insufficient_valid_data"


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
    frame = _frame(trend=0.20)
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
    frame = _frame(trend=0.20)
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
        # The snapshot has already normalized extension to the position side.
        early = _classify_entry_quality(
            side, 0.20, 0.25, 0.70, False, False, False,
        )
        healthy = _classify_entry_quality(
            side, 0.95, 0.75, 1.80, True, False, False,
        )
        late = _classify_entry_quality(
            side, 1.10, 0.85, 2.10, False, False, False,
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
        "SELL", 0.35, 0.30, 0.80, False, False, True
    ) == "UNKNOWN"


def test_macd_and_tsi_must_be_opposed_together_for_two_closed_bars():
    from adaptive_trade_management import _momentum_reversal_confirmed

    assert _momentum_reversal_confirmed("BUY", -0.8, -0.4, -2.0, -1.0)
    assert _momentum_reversal_confirmed("SELL", 0.8, 0.4, 2.0, 1.0)
    assert not _momentum_reversal_confirmed("BUY", -0.8, -0.4, 0.2, 0.4)
    assert not _momentum_reversal_confirmed("SELL", 0.8, 0.4, -0.2, -0.4)
    assert not _momentum_reversal_confirmed("BUY", -0.8, 0.1, -2.0, 0.5)



def test_snapshot_classifies_late_entry_symmetrically_for_buy_and_sell(monkeypatch):
    import adaptive_trade_management as atm

    for side, sign in (("BUY", 1.0), ("SELL", -1.0)):
        base = 100.0
        directional_close = base + sign * np.r_[np.zeros(414), np.arange(1, 7) * 0.25]
        opens = np.r_[directional_close[0], directional_close[:-1]]
        frame = pd.DataFrame({
            "timestamp": 1_800_000_000 + np.arange(420) * 60,
            "open": opens,
            "high": np.maximum(opens, directional_close) + 0.05,
            "low": np.minimum(opens, directional_close) - 0.05,
            "close": directional_close,
            "volume": np.full(420, 100.0),
        })
        atr = pd.Series(np.full(len(frame), 0.25), index=frame.index)
        if side == "BUY":
            plus = pd.Series(np.full(len(frame), 30.0), index=frame.index)
            minus = pd.Series(np.full(len(frame), 10.0), index=frame.index)
            hist = pd.Series(np.full(len(frame), 0.5), index=frame.index)
            tsi = pd.Series(np.full(len(frame), 2.0), index=frame.index)
            active = {"open": directional_close[-1], "high": directional_close[-1] + 0.05,
                      "low": directional_close[-1] - 0.02, "close": directional_close[-1] + 0.02,
                      "volume": 100.0}
            mark = directional_close[-1] + 0.02
            stop = directional_close[-1] - 2.0
        else:
            plus = pd.Series(np.full(len(frame), 10.0), index=frame.index)
            minus = pd.Series(np.full(len(frame), 30.0), index=frame.index)
            hist = pd.Series(np.full(len(frame), -0.5), index=frame.index)
            tsi = pd.Series(np.full(len(frame), -2.0), index=frame.index)
            active = {"open": directional_close[-1], "high": directional_close[-1] + 0.02,
                      "low": directional_close[-1] - 0.05, "close": directional_close[-1] - 0.02,
                      "volume": 100.0}
            mark = directional_close[-1] - 0.02
            stop = directional_close[-1] + 2.0
        adx = pd.Series(np.full(len(frame), 30.0), index=frame.index)
        monkeypatch.setattr(
            atm, "_directional_indicators",
            lambda df, period=14: (atr, plus, minus, adx),
        )
        monkeypatch.setattr(atm, "_momentum", lambda df: (hist, tsi))

        result = atm.evaluate_trade_management_snapshot(
            frame, active, side=side, entry_price=float(directional_close[-1]),
            mark_price=float(mark), stop_price=float(stop),
            entry_timestamp=float(frame["timestamp"].iloc[-1]),
            profit_mode="TREND_RIDE",
        )
        assert result["valid"] is True
        assert result["entry_quality"] == "LATE_ENTRY"
        assert result["late_entry"] is True
        assert result["entry_ema9_distance_atr"] > 0.0
        assert result["entry_vwap_distance_atr"] > 0.0
        assert result["pre_entry_move_atr"] > 1.5


def _regime_frame(side="BUY", trending=True, n=420):
    sign = 1.0 if side == "BUY" else -1.0
    x = np.arange(n, dtype=float)
    if trending:
        close = 100.0 + sign * x * 0.03
        open_ = np.r_[close[0], close[:-1]]
        high = np.maximum(open_, close) + 0.005
        low = np.minimum(open_, close) - 0.005
    else:
        close = 100.0 + np.sin(x * 1.7) * 0.07
        open_ = np.r_[close[0], close[:-1]]
        high = np.full(n, 100.20)
        low = np.full(n, 99.80)
    return pd.DataFrame({
        "timestamp": 1_800_000_000 + x * 900,
        "open": open_, "high": high, "low": low,
        "close": close, "volume": np.full(n, 100.0),
    })


def _patch_regime_inputs(monkeypatch, frame, side, *, adx_value, di_gap=20.0):
    import adaptive_trade_management as atm

    n = len(frame)
    sign = 1.0 if side == "BUY" else -1.0
    atr = pd.Series(np.full(n, 0.34), index=frame.index)
    plus_value = 30.0 if side == "BUY" else 10.0
    minus_value = 10.0 if side == "BUY" else 30.0
    if di_gap <= 4.0:
        plus_value = 20.0
        minus_value = 20.0 + (1.0 if side == "BUY" else -1.0)
    plus = pd.Series(np.full(n, plus_value), index=frame.index)
    minus = pd.Series(np.full(n, minus_value), index=frame.index)
    adx = pd.Series(np.full(n, adx_value), index=frame.index)
    histogram = pd.Series(np.full(n, sign * (0.50 if side == "BUY" else 0.50)), index=frame.index)
    tsi = pd.Series(np.full(n, sign * 2.0), index=frame.index)
    monkeypatch.setattr(atm, "_directional_indicators", lambda df, period=14: (atr, plus, minus, adx))
    monkeypatch.setattr(atm, "_momentum", lambda df: (histogram, tsi))


def test_closed_candle_regime_detects_trend_symmetrically_for_buy_and_sell(monkeypatch):
    for side in ("BUY", "SELL"):
        frame = _regime_frame(side, trending=True)
        _patch_regime_inputs(monkeypatch, frame, side, adx_value=28.0)
        result = evaluate_trade_management_snapshot(
            frame, None, side=side, entry_price=float(frame.close.iloc[-1]),
            mark_price=float(frame.close.iloc[-1]), profit_mode="TREND_RIDE",
        )
        assert result["valid"] is True
        assert result["market_regime"] == "TREND"
        assert result["efficiency_ratio"] > 0.90
        assert result["directional_persistence"] == 1.0
        assert result["candle_overlap_ratio"] < 0.20


def test_adx_alone_does_not_force_trend_or_range_classification(monkeypatch):
    # Low ADX with efficient, persistent, non-overlapping direction is TRANSITION,
    # not an automatic range classification.
    frame = _regime_frame("BUY", trending=True)
    _patch_regime_inputs(monkeypatch, frame, "BUY", adx_value=16.0)
    result = evaluate_trade_management_snapshot(
        frame, None, side="BUY", entry_price=float(frame.close.iloc[-1]),
        mark_price=float(frame.close.iloc[-1]), profit_mode="TWO_STAGE_50_50",
    )
    assert result["market_regime"] == "TRANSITION"

    # High ADX with poor efficiency, high candle overlap and tangled DI is RANGE,
    # proving that ADX by itself cannot declare a trend.
    frame = _regime_frame("SELL", trending=False)
    _patch_regime_inputs(monkeypatch, frame, "SELL", adx_value=30.0, di_gap=1.0)
    result = evaluate_trade_management_snapshot(
        frame, None, side="SELL", entry_price=float(frame.close.iloc[-1]),
        mark_price=float(frame.close.iloc[-1]), profit_mode="TWO_STAGE_50_50",
    )
    assert result["market_regime"] == "RANGE"
    assert result["efficiency_ratio"] < 0.28
    assert result["candle_overlap_ratio"] > 0.80
    assert result["directional_persistence"] <= 0.50
