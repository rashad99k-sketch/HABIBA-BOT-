import numpy as np
import pandas as pd
import pytest

from ggp_momentum_management import (
    EARLY, MID, LATE, TREND, NORMAL, SCALP,
    adaptive_single_target, classify_entry_quality, estimate_net_profit,
    macd_tsi_snapshot, profitable_reversal, rejection_candle,
)


def frame_from_close(close):
    close = np.asarray(close, dtype=float)
    return pd.DataFrame({
        "timestamp": np.arange(len(close), dtype=float) * 60_000,
        "open": close * 0.999, "high": close * 1.002,
        "low": close * 0.998, "close": close,
        "volume": np.full(len(close), 100.0),
    })


def test_macd_and_tsi_use_closed_timestamped_ohlcv_and_produce_values():
    f = frame_from_close(np.linspace(100, 120, 100))
    out = macd_tsi_snapshot(f, "BUY")
    assert out["valid"] is True
    assert out["macd"] > 0
    assert out["tsi"] > 0
    assert out["closed_candle_ts"] == f.timestamp.iloc[-1]


def test_missing_timestamp_and_short_history_fail_closed():
    f = frame_from_close(np.linspace(100, 120, 100))
    assert macd_tsi_snapshot(f.drop(columns="timestamp"), "BUY")["valid"] is False
    assert macd_tsi_snapshot(f.iloc[-20:], "BUY")["valid"] is False


def test_tsi_uses_tradingview_25_13_13_parameters():
    f = frame_from_close(np.linspace(100, 120, 100))
    out = macd_tsi_snapshot(f, "BUY")
    delta = f["close"].diff()
    numerator = delta.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    denominator = delta.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    expected_tsi = 100.0 * numerator / denominator.replace(0, np.nan)
    expected_signal = expected_tsi.ewm(span=13, adjust=False).mean()
    assert out["tsi"] == pytest.approx(float(expected_tsi.iloc[-1]))
    assert out["tsi_signal"] == pytest.approx(float(expected_signal.iloc[-1]))

def test_entry_tsi_signal_period_can_match_tradingview_25_13_7_without_changing_management_default():
    f = frame_from_close(np.linspace(100, 120, 100) + np.sin(np.arange(100) / 3))
    management = macd_tsi_snapshot(f, "BUY")
    entry = macd_tsi_snapshot(f, "BUY", tsi_signal_period=7)
    delta = f["close"].diff()
    numerator = delta.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    denominator = delta.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    expected_tsi = 100.0 * numerator / denominator.replace(0, np.nan)
    expected_entry_signal = expected_tsi.ewm(span=7, adjust=False).mean()
    expected_management_signal = expected_tsi.ewm(span=13, adjust=False).mean()
    assert entry["tsi_signal_period"] == 7
    assert management["tsi_signal_period"] == 13
    assert entry["tsi_signal"] == pytest.approx(float(expected_entry_signal.iloc[-1]))
    assert management["tsi_signal"] == pytest.approx(float(expected_management_signal.iloc[-1]))


def test_early_entry_requires_aligned_expanding_momentum():
    snap = {"valid": True, "macd_supporting": True, "tsi_supporting": True,
            "histogram_expanding": True}
    result = classify_entry_quality(snap, side="BUY", entry_price=100,
                                    current_price=100.2, atr=1)
    assert (result["quality"], result["mode"]) == (EARLY, TREND)


def test_late_entry_needs_multiple_independent_evidence_not_one_signal():
    base = {"valid": True, "macd_supporting": True, "tsi_supporting": True,
            "histogram_expanding": True, "histogram_contracting": False}
    only_distance = classify_entry_quality(base, side="BUY", entry_price=100,
                                           current_price=102, atr=1)
    assert only_distance["quality"] == MID
    late = classify_entry_quality({**base, "macd_supporting": False,
                                   "histogram_contracting": True},
                                  side="BUY", entry_price=100, current_price=102,
                                  atr=1, adverse_rejection=True,
                                  near_opposing_liquidity=True)
    assert late["quality"] == LATE
    assert late["mode"] == SCALP


def test_missing_indicators_never_force_late():
    result = classify_entry_quality({"valid": False}, side="SELL",
                                    entry_price=100, current_price=110, atr=1)
    assert result["quality"] == MID
    assert result["mode"] == NORMAL


@pytest.mark.parametrize("side,entry,pool,expected_sign", [
    ("BUY", 100, 103, 1), ("SELL", 100, 97, -1),
])
def test_adaptive_single_target_respects_side_atr_pool_and_costs(side, entry, pool, expected_sign):
    plan = adaptive_single_target(side=side, entry_price=entry, atr=1,
                                  opposing_level=pool, remaining_qty=2,
                                  taker_fee_rate=0.0005, slippage_rate=0.0002)
    assert plan["valid"] is True
    assert (plan["target_price"] - entry) * expected_sign > 0
    assert plan["estimated_net_profit_usdt"] > 0
    assert abs(plan["target_price"] - entry) <= 1.35
    assert (pool - plan["target_price"]) * expected_sign >= 0


def test_close_pool_or_costs_too_high_yields_no_target():
    plan = adaptive_single_target(side="BUY", entry_price=100, atr=0.1,
                                  opposing_level=100.2, remaining_qty=1,
                                  taker_fee_rate=0.01, slippage_rate=0.01)
    assert plan["valid"] is False


def test_reversal_needs_two_indicator_evidence_rejection_and_net_profit():
    snap = {"valid": True, "macd_opposite_cross": True,
            "tsi_opposite_cross": True}
    assert profitable_reversal(snap, rejection=True, estimated_net_profit=1)
    assert not profitable_reversal(snap, rejection=False, estimated_net_profit=1)
    assert not profitable_reversal(snap, rejection=True, estimated_net_profit=-1)
    assert not profitable_reversal({"valid": True, "macd_opposite_cross": True},
                                   rejection=True, estimated_net_profit=1)


def test_joint_pre_cross_weakening_can_protect_profit_before_opposite_cross():
    snap = {
        "valid": True, "pre_cross": True,
        "macd_supporting": True, "tsi_supporting": True,
        "macd_opposite_cross": False, "tsi_opposite_cross": False,
    }
    assert profitable_reversal(snap, rejection=True, estimated_net_profit=0.25)
    assert not profitable_reversal(snap, rejection=False, estimated_net_profit=0.25)
    assert not profitable_reversal(snap, rejection=True, estimated_net_profit=0.0)


def test_rejection_candle_uses_closed_bar_and_mirrored_directions():
    buy_frame = pd.DataFrame([
        {"open": 101.0, "high": 101.2, "low": 100.8, "close": 101.0, "volume": 100},
        {"open": 100.1, "high": 102.0, "low": 99.0, "close": 99.5, "volume": 100},
    ])
    sell_frame = buy_frame.copy()
    sell_frame.iloc[-1] = {"open": 99.9, "high": 101.0, "low": 98.0, "close": 100.5, "volume": 100}
    assert rejection_candle(buy_frame, "BUY", 1.0)
    assert rejection_candle(sell_frame, "SELL", 1.0)


def test_net_profit_costs_reduce_gross_gain():
    assert estimate_net_profit(side="BUY", entry_price=100, exit_price=101,
                               quantity=1, taker_fee_rate=0.001,
                               slippage_rate=0.001) < 1.0
