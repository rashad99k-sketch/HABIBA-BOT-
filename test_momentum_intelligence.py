import numpy as np
import pandas as pd

from ggpbot import TradeDecisionType, TradeManagementBoard

from momentum_intelligence import (
    MomentumAssessment,
    MomentumExhaustionEngine,
    compute_tsi_details,
    indicator_state,
)


def candles(values):
    values = np.asarray(values, dtype=float)
    return pd.DataFrame({
        "timestamp": 1_700_000_000_000 + np.arange(len(values), dtype=float) * 900_000,
        "open": values,
        "high": values + 0.25,
        "low": values - 0.25,
        "close": values,
        "volume": np.full(len(values), 100.0),
    })


def test_tsi_is_true_strength_index_and_has_expected_bounded_output():
    frame = candles(np.linspace(100, 130, 100))
    result = compute_tsi_details(frame)
    assert result["valid"] is True
    assert len(result["line"]) == len(frame)
    assert -100.0 <= float(result["line"].iloc[-1]) <= 100.0
    assert float(result["line"].iloc[-1]) > 90.0


def test_healthy_buy_continuation_is_not_rejected_for_large_positive_momentum():
    values = np.linspace(100, 140, 100) + np.sin(np.arange(100) / 4.0) * 0.15
    result = MomentumExhaustionEngine().assess(
        candles(values), "BUY", atr=1.0,
        context={"reference_price": values[-1], "continuation_supported": True},
    )
    assert result.valid is True
    assert result.assessment != MomentumAssessment.LATE_ENTRY_REJECT.value


def test_late_buy_with_joint_momentum_deterioration_is_rejected():
    values = list(np.linspace(100, 150, 80)) + [150.8, 151.2, 151.5, 151.7, 151.8, 151.85, 151.87, 151.88]
    result = MomentumExhaustionEngine().assess(
        candles(values), "BUY", atr=0.5,
        context={"reference_price": values[-1], "entry_zone_low": 149.0, "entry_zone_high": 150.0},
    )
    assert result.valid is True
    assert result.macd_deterioration is True
    assert result.tsi_deterioration is True
    assert result.assessment == MomentumAssessment.LATE_ENTRY_REJECT.value


def test_single_weak_observation_does_not_create_a_rejection():
    values = list(np.linspace(100, 140, 97)) + [139.8, 140.2, 140.0]
    result = MomentumExhaustionEngine().assess(candles(values), "BUY", atr=1.0)
    assert result.valid is True
    assert result.assessment != MomentumAssessment.LATE_ENTRY_REJECT.value


def test_missing_or_insufficient_data_is_unknown_not_exhaustion():
    result = MomentumExhaustionEngine().assess(candles([100, 101, 102]), "BUY", atr=1.0)
    assert result.valid is False
    assert result.assessment == MomentumAssessment.UNKNOWN.value
    assert result.exhaustion_score == 0.0


def test_indicator_state_uses_completed_candle_timestamp():
    frame = candles(np.linspace(100, 125, 100))
    state = indicator_state(frame)
    assert state is not None
    assert state.candle_timestamp == frame["timestamp"].iloc[-1] / 1000.0


def _board_context(**updates):
    context = {
        "symbol": "BTC/USDT", "side": "BUY", "entry": 100.0, "current_price": 103.0,
        "atr": 1.0, "roe": 3.0, "remaining_qty": 1.0, "initial_qty": 1.0,
        "tp1_hit": False, "tp2_hit": False, "tp1_price": 105.0, "tp2_price": 110.0,
        "synthetic_sl": 95.0, "trail_active": False, "trail_stop": 0.0,
        "be_done": False, "profit_mode": "TWO_STAGE_50_50", "continuation_probability": 0.7,
        "peak_drawdown_roe": 0.0,
    }
    context.update(updates)
    return context


def test_board_healthy_momentum_holds():
    result = TradeManagementBoard().evaluate(_board_context(momentum_intelligence={"assessment": "SUPPORTING", "stage": "HOLD", "exhaustion_score": 0}))
    assert result.action == TradeDecisionType.HOLD


def test_board_profitable_confirmed_exhaustion_requests_breakeven_before_close():
    result = TradeManagementBoard().evaluate(_board_context(momentum_intelligence={"assessment": "EXHAUSTION_WARNING", "stage": "PROFIT_PROTECTION", "exhaustion_score": 70}))
    assert result.action == TradeDecisionType.BREAKEVEN
    assert result.reason == "momentum_exhaustion_protect_positive_trade"


def test_board_keeps_verified_tp1_50_50_priority_over_momentum_close():
    result = TradeManagementBoard().evaluate(_board_context(
        current_price=105.0,
        momentum_intelligence={"assessment": "EXHAUSTION_WARNING", "stage": "PROFIT_PROTECTION", "exhaustion_score": 95},
        peak_drawdown_roe=2.0,
    ))
    assert result.action == TradeDecisionType.PARTIAL_CLOSE
    assert result.params["close_reason"] == "TP1"
