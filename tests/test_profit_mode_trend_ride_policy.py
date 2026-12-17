"""Regression tests for adaptive profit-mode transitions and trend momentum exits."""
import numpy as np
import pandas as pd
from ggp_profit_brain import (
    RANGE_MODE, TREND_MODE, STANDARD_MODE,
    advance_profit_mode, classify_profit_mode,
    momentum_reversal_should_exit, range_reversal_should_exit,
    adaptive_trail_multiplier, trend_runner_should_defer_weak_tp2_exit,
)


def _trend_context(side="BUY"):
    return {
        "side": side,
        "regime": "STRONG_TREND",
        "trade_state": "TREND_RIDE",
        "adx": 28.0,
        "adx_slope": 1.2,
        "continuation_probability": 0.82,
        "di_plus": 32.0 if side == "BUY" else 12.0,
        "di_minus": 12.0 if side == "BUY" else 32.0,
        "volume_ratio": 1.35,
        "momentum_strength": 68.0,
        "structure_broken": False,
    }


def _reversal():
    return {"status": "READY", "reversal_confirmed": True,
            "macd_histogram": -0.02, "tsi_spread": -0.1, "rsi": 48.0}


def test_strong_directional_buy_and_sell_are_classified_as_trend_ride():
    assert classify_profit_mode(_trend_context("BUY"))[0] == TREND_MODE
    assert classify_profit_mode(_trend_context("SELL"))[0] == TREND_MODE


def test_unknown_or_incomplete_market_data_is_neutral_not_scalp():
    mode, _, _ = classify_profit_mode({"side": "BUY"})
    assert mode == STANDARD_MODE


def test_trend_mode_requires_two_distinct_closed_candle_confirmations():
    mode, pending, count, changed = advance_profit_mode(
        STANDARD_MODE, TREND_MODE, "", 0
    )
    assert (mode, pending, count, changed) == (STANDARD_MODE, TREND_MODE, 1, False)
    mode, pending, count, changed = advance_profit_mode(
        mode, TREND_MODE, pending, count
    )
    assert (mode, pending, count, changed) == (TREND_MODE, TREND_MODE, 0, True)


def test_unknown_candidate_does_not_demote_trend_to_scalp():
    mode, pending, count, changed = advance_profit_mode(
        TREND_MODE, STANDARD_MODE, "", 0
    )
    assert (mode, pending, count, changed) == (TREND_MODE, STANDARD_MODE, 1, False)


def test_range_mode_requires_explicit_two_candle_confirmation():
    mode, pending, count, changed = advance_profit_mode(
        STANDARD_MODE, RANGE_MODE, "", 0
    )
    assert (mode, pending, count, changed) == (STANDARD_MODE, RANGE_MODE, 1, False)
    mode, pending, count, changed = advance_profit_mode(
        mode, RANGE_MODE, pending, count
    )
    assert (mode, pending, count, changed) == (RANGE_MODE, RANGE_MODE, 0, True)


def test_range_exit_uses_rejection_and_joint_momentum_gate_not_legacy_momentum_only():
    # The legacy helper cannot bypass the dedicated range exit gate.
    assert not momentum_reversal_should_exit(RANGE_MODE, True, _reversal(), 1.0)
    decision, reason = range_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "BUY",
        "favorable_move_pct": 0.60, "reversal_score": 7.0,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": False,
        "adverse_rejection_candle": True, "momentum_reversal_confirmed": True,
    })
    assert decision is True
    assert "confirmed_rejection" in reason


def test_confirmed_macd_tsi_rsi_reversal_keeps_standard_mode_policy():
    assert momentum_reversal_should_exit(STANDARD_MODE, True, _reversal(), 1.0)


def test_ordinary_momentum_reversal_does_not_close_confirmed_trend_ride():
    assert not momentum_reversal_should_exit(TREND_MODE, True, _reversal(), 12.0)


def test_profitable_early_macd_tsi_weakening_exits_before_full_reversal():
    signal = {
        "status": "READY", "early_profit_exit_ready": True,
        "reversal_confirmed": False, "momentum_fading": True,
    }
    assert momentum_reversal_should_exit(TREND_MODE, True, signal, 1.0)


def test_supported_macd_tsi_without_weakening_does_not_exit_early():
    signal = {
        "status": "READY", "early_profit_exit_ready": False,
        "reversal_confirmed": False, "momentum_fading": False,
    }
    assert not momentum_reversal_should_exit(TREND_MODE, True, signal, 1.0)


def test_open_trade_momentum_marks_closed_candle_weakening_before_full_reversal():
    from ggpbot import _evaluate_open_trade_momentum

    tail = [110.0, 110.5, 111.0, 111.5, 112.0, 112.65846846695953,
            112.53204851751431, 112.3509273965632, 112.58709941708777,
            112.37797250234289, 112.60265460407196, 112.30548320625081,
            112.33316023945846, 112.87270564279844, 112.90300172152122,
            113.01976801811743, 113.52135754469985, 113.67375895118576,
            113.56877368275887, 113.53963289506399, 113.97726709778212,
            114.39105058822858, 114.77339385627432, 114.8099620018247,
            114.65418154385137]
    frame = pd.DataFrame({
        "close": np.r_[np.linspace(100.0, 110.0, 120), tail],
        "timestamp": np.arange(145, dtype=np.int64) * 900_000,
    })
    result = _evaluate_open_trade_momentum(frame, "BUY")
    assert result["support"] == "SUPPORTING"
    assert result["momentum_fading"] is True
    assert result["reversal_confirmed"] is False
    assert result["early_profit_exit_ready"] is True


def test_missing_or_unready_momentum_never_triggers_exit():
    assert not momentum_reversal_should_exit(RANGE_MODE, True, {"status": "WAITING"}, 2.0)
    assert not momentum_reversal_should_exit(RANGE_MODE, False, _reversal(), 2.0)


def test_momentum_reversal_requires_existing_profit_threshold():
    assert not momentum_reversal_should_exit(RANGE_MODE, True, _reversal(), 0.25)


def test_confirmed_trend_gets_more_trailing_room_than_weak_conditions():
    trend_mult = adaptive_trail_multiplier(
        1.5, 0.82, 28.0, 10.0, 0, "TREND_RIDE", 0.0, True
    )
    weak_mult = adaptive_trail_multiplier(
        1.5, 0.35, 14.0, 50.0, 3, "UNKNOWN", 0.0, True
    )
    assert trend_mult > weak_mult


def test_trailing_multiplier_remains_bounded():
    assert 0.55 <= adaptive_trail_multiplier(
        1.5, 0.99, 50.0, 0.0, 0, "TREND_RIDE", 0.0, True
    ) <= 3.5



def test_trend_runner_defers_only_soft_continuation_tp2_exit_with_aligned_di():
    assert trend_runner_should_defer_weak_tp2_exit(
        TREND_MODE, "tp2_remote_and_continuation_weak", "BUY", False,
        25.0, 0.40, 30.0, 12.0,
    )


def test_trend_runner_does_not_defer_structural_or_deep_weakness_exit():
    assert not trend_runner_should_defer_weak_tp2_exit(
        TREND_MODE, "tp2_remote_and_continuation_weak", "BUY", True,
        25.0, 0.40, 30.0, 12.0,
    )
    assert not trend_runner_should_defer_weak_tp2_exit(
        TREND_MODE, "tp2_remote_and_continuation_weak", "BUY", False,
        25.0, 0.20, 30.0, 12.0,
    )
    assert not trend_runner_should_defer_weak_tp2_exit(
        TREND_MODE, "tp2_remote_and_structure_lost", "BUY", False,
        30.0, 0.80, 30.0, 12.0,
    )


def test_trend_runner_tp2_grace_requires_directional_di_alignment():
    assert not trend_runner_should_defer_weak_tp2_exit(
        TREND_MODE, "tp2_remote_and_continuation_weak", "BUY", False,
        25.0, 0.40, 10.0, 30.0,
    )
    assert not trend_runner_should_defer_weak_tp2_exit(
        TREND_MODE, "tp2_remote_and_continuation_weak", "SELL", False,
        25.0, 0.40, 30.0, 10.0,
    )



def test_board_range_scalp_closes_full_position_once_at_verified_target():
    import time
    from ggpbot import TradeManagementBoard, TradeDecisionType
    board = TradeManagementBoard()
    decision = board.evaluate({
        "side": "BUY", "entry": 100.0, "current_price": 100.75,
        "remaining_qty": 2.0, "initial_qty": 2.0, "roe": 0.75,
        "profit_mode": RANGE_MODE, "scalp_single_exit_enabled": True,
        "scalp_target_status": "VALID", "scalp_target_price": 100.75,
        "scalp_target_cost_status": "VALID", "scalp_target_expected_net_pct": 0.08,
        "scalp_target_estimated_cost_pct": 0.15,
        "scalp_target_cost_updated_at": time.time(),
        "range_target_price": 100.75, "tp1_hit": False, "tp2_hit": False,
    })
    assert decision.action == TradeDecisionType.FULL_CLOSE
    assert decision.params["close_reason"] == "RANGE_SCALP_TARGET"
    assert decision.params["qty_to_close"] == 2.0


def test_board_range_scalp_does_not_close_without_valid_target_or_positive_profit():
    from ggpbot import TradeManagementBoard, TradeDecisionType
    board = TradeManagementBoard()
    base = {
        "side": "BUY", "entry": 100.0, "current_price": 100.80,
        "remaining_qty": 2.0, "initial_qty": 2.0, "roe": 0.80,
        "profit_mode": RANGE_MODE, "scalp_single_exit_enabled": True,
        "scalp_target_status": "UNKNOWN", "scalp_target_price": 0.0,
        "scalp_target_cost_status": "UNKNOWN", "scalp_target_expected_net_pct": -1.0,
        "range_target_price": 0.0,
    }
    decision = board.evaluate(base)
    assert decision.action == TradeDecisionType.HOLD
    base.update({
        "scalp_target_status": "VALID", "scalp_target_price": 100.75,
        "scalp_target_cost_status": "VALID", "scalp_target_expected_net_pct": 0.08,
        "range_target_price": 100.75, "current_price": 100.75, "roe": -0.10,
    })
    decision = board.evaluate(base)
    assert decision.action == TradeDecisionType.HOLD


def test_board_trend_ride_keeps_two_stage_tp1_tp2_policy():
    from ggpbot import TradeManagementBoard, TradeDecisionType
    board = TradeManagementBoard()
    decision = board.evaluate({
        "side": "BUY", "entry": 100.0, "current_price": 101.0,
        "remaining_qty": 2.0, "initial_qty": 2.0, "roe": 5.0,
        "profit_mode": TREND_MODE, "scalp_single_exit_enabled": False,
        "tp1_hit": False, "tp2_hit": False, "tp1_price": 101.0,
        "tp2_price": 104.0,
        "synthetic_sl": 95.0, "trail_stop": 0.0,
        "thesis_failure_score": 0.0, "thesis_failure_reasons": [],
        "continuation_probability": 0.80, "trade_state": "TREND_RIDE",
        "strategy_momentum_enabled": False,
    })
    assert decision.action == TradeDecisionType.PARTIAL_CLOSE
    assert decision.params["target_remaining_qty"] == 1.0


def test_board_routes_late_entry_mfe_protection_as_single_lock_decision():
    from ggpbot import TradeManagementBoard, TradeDecisionType

    board = TradeManagementBoard()
    snapshot = {
        "valid": True, "market_regime": "TRANSITION",
        "entry_quality": "LATE_ENTRY",
        "favorable_excursion_pct": 0.40, "current_favorable_pct": 0.20,
        "stop_risk_warning": True, "retracement_confirmed": True,
        "rejection_confirmed": False, "momentum_reversal_confirmed": False,
        "reversal_confirmed": False, "reversal_score": 2.0,
        "structure_break": False,
    }
    decision = board.evaluate({
        "side": "BUY", "entry": 100.0, "current_price": 100.20,
        "remaining_qty": 2.0, "initial_qty": 2.0, "roe": 4.0,
        "profit_mode": TREND_MODE, "synthetic_sl": 95.0,
        "strategy_momentum_enabled": False, "tp1_hit": False, "tp2_hit": False,
        "range_live_market_regime": "TRANSITION",
        "range_live_entry_quality": "LATE_ENTRY",
        "adaptive_management": snapshot,
    })
    assert decision.action == TradeDecisionType.LOCK_PROFITS
    assert decision.params["new_sl"] > 100.0
    assert decision.params["new_sl"] < 100.20
    assert decision.params["native_sl_unchanged"] is True


def test_board_does_not_lock_healthy_pullback_in_confirmed_trend():
    from ggpbot import TradeManagementBoard, TradeDecisionType

    board = TradeManagementBoard()
    snapshot = {
        "valid": True, "market_regime": "TREND",
        "entry_quality": "HEALTHY_PULLBACK",
        "favorable_excursion_pct": 1.50, "current_favorable_pct": 0.40,
        "stop_risk_warning": False, "retracement_confirmed": True,
        "rejection_confirmed": False, "momentum_reversal_confirmed": False,
        "reversal_confirmed": False, "reversal_score": 1.0,
        "structure_break": False,
    }
    decision = board.evaluate({
        "side": "SELL", "entry": 100.0, "current_price": 99.60,
        "remaining_qty": 2.0, "initial_qty": 2.0, "roe": 4.0,
        "profit_mode": TREND_MODE, "synthetic_sl": 105.0,
        "strategy_momentum_enabled": False, "tp1_hit": False, "tp2_hit": False,
        "range_live_market_regime": "TREND",
        "range_live_entry_quality": "HEALTHY_PULLBACK",
        "adaptive_management": snapshot,
    })
    assert decision.action != TradeDecisionType.LOCK_PROFITS


def test_range_cost_snapshot_uses_both_taker_sides_and_current_funding(monkeypatch):
    import time
    import ggpbot

    class FakeExchange:
        def fetch_trading_fee(self, symbol):
            return {"taker": 0.0004}
        def fetch_funding_rate(self, symbol):
            return {"fundingRate": -0.0002, "timestamp": time.time() * 1000}

    monkeypatch.setattr(ggpbot, "ex", FakeExchange())
    monkeypatch.setitem(ggpbot.STATE, "entry_spread_pct", 0.04)
    result = ggpbot._range_execution_cost_snapshot("TEST/USDT:USDT")
    assert result["status"] == "VALID"
    assert result["fee_source"] == "ACCOUNT_TAKER_FEE"
    assert result["spread_source"] == "ENTRY_SPREAD_SNAPSHOT"
    assert result["taker_fee_pct"] == 0.04
    assert result["funding_pct"] == 0.02
    assert result["round_trip_cost_pct"] == 0.15


def test_range_cost_snapshot_blocks_missing_or_stale_funding(monkeypatch):
    import time
    import ggpbot

    class MissingFundingExchange:
        def market(self, symbol):
            return {"taker": 0.0005}

    monkeypatch.setattr(ggpbot, "ex", MissingFundingExchange())
    monkeypatch.setitem(ggpbot.STATE, "entry_spread_pct", 0.04)
    missing = ggpbot._range_execution_cost_snapshot("TEST/USDT:USDT")
    assert missing["status"] == "INCOMPLETE"
    assert missing["reason"] == "funding_rate_api_unavailable"

    class StaleFundingExchange:
        def market(self, symbol):
            return {"taker": 0.0005}
        def fetch_funding_rate(self, symbol):
            return {"fundingRate": 0.0001, "timestamp": (time.time() - 48 * 3600) * 1000}

    monkeypatch.setattr(ggpbot, "ex", StaleFundingExchange())
    stale = ggpbot._range_execution_cost_snapshot("TEST/USDT:USDT")
    assert stale["status"] == "INCOMPLETE"
    assert stale["reason"] == "funding_rate_missing_or_stale"


def test_board_range_single_exit_refuses_latched_target_when_cost_snapshot_is_incomplete():
    from ggpbot import TradeManagementBoard, TradeDecisionType

    board = TradeManagementBoard()
    decision = board.evaluate({
        "side": "BUY", "entry": 100.0, "current_price": 100.80,
        "remaining_qty": 2.0, "initial_qty": 2.0, "roe": 16.0,
        "profit_mode": RANGE_MODE, "scalp_single_exit_enabled": True,
        "scalp_target_status": "VALID", "scalp_target_price": 100.75,
        "scalp_target_cost_status": "INCOMPLETE",
        "scalp_target_expected_net_pct": 0.80,
        "range_target_price": 100.75, "tp1_hit": False, "tp2_hit": False,
    })
    assert decision.action == TradeDecisionType.HOLD
    assert decision.reason == "range_scalp_single_exit_waiting_for_verified_target"



def test_range_intrabar_capture_requires_net_profit_after_costs_for_buy_and_sell():
    import time
    from ggpbot import TradeManagementBoard, TradeDecisionType

    board = TradeManagementBoard()
    for side, mark in (("BUY", 100.21), ("SELL", 99.79)):
        decision = board.evaluate({
            "side": side, "entry": 100.0, "current_price": mark,
            "remaining_qty": 2.0, "initial_qty": 2.0, "roe": 4.2,
            "profit_mode": RANGE_MODE, "scalp_single_exit_enabled": True,
            "scalp_target_status": "UNKNOWN", "scalp_target_price": 0.0,
            "scalp_target_cost_status": "VALID",
            "scalp_target_estimated_cost_pct": 0.15,
            "scalp_target_cost_updated_at": time.time(),
            "scalp_target_expected_net_pct": 0.08,
            "range_live_favorable_excursion_pct": 0.60,
            "range_live_current_favorable_pct": 0.21,
            "range_live_retracement_confirmed": True,
            "range_live_liquidity_sweep": True,
            "range_live_rejection_confirmed": True,
            "range_live_momentum_reversal_confirmed": True,
            "range_live_reversal_score": 8.0,
        })
        assert decision.action == TradeDecisionType.FULL_CLOSE
        assert decision.params["qty_to_close"] == 2.0
        assert decision.params["net_profit_pct"] >= 0.05


def test_range_intrabar_capture_refuses_gross_profit_below_round_trip_costs():
    import time
    from ggpbot import TradeManagementBoard, TradeDecisionType

    board = TradeManagementBoard()
    decision = board.evaluate({
        "side": "BUY", "entry": 100.0, "current_price": 100.10,
        "remaining_qty": 2.0, "initial_qty": 2.0, "roe": 2.0,
        "profit_mode": RANGE_MODE, "scalp_single_exit_enabled": True,
        "scalp_target_status": "UNKNOWN", "scalp_target_price": 0.0,
        "scalp_target_cost_status": "VALID",
        "scalp_target_estimated_cost_pct": 0.15,
        "scalp_target_cost_updated_at": time.time(),
        "scalp_target_expected_net_pct": 0.08,
        "range_live_favorable_excursion_pct": 0.60,
        "range_live_current_favorable_pct": 0.10,
        "range_live_retracement_confirmed": True,
        "range_live_liquidity_sweep": True,
        "range_live_rejection_confirmed": True,
        "range_live_momentum_reversal_confirmed": True,
        "range_live_reversal_score": 8.0,
    })
    assert decision.action == TradeDecisionType.HOLD
    assert decision.reason == "range_scalp_single_exit_waiting_for_verified_target"


def test_range_intrabar_capture_refuses_stale_cost_snapshot():
    import time
    from ggpbot import TradeManagementBoard, TradeDecisionType

    board = TradeManagementBoard()
    decision = board.evaluate({
        "side": "SELL", "entry": 100.0, "current_price": 99.70,
        "remaining_qty": 2.0, "initial_qty": 2.0, "roe": 6.0,
        "profit_mode": RANGE_MODE, "scalp_single_exit_enabled": True,
        "scalp_target_status": "UNKNOWN", "scalp_target_price": 0.0,
        "scalp_target_cost_status": "VALID",
        "scalp_target_estimated_cost_pct": 0.10,
        "scalp_target_cost_updated_at": time.time() - 7 * 3600,
        "scalp_target_expected_net_pct": 0.08,
        "range_live_favorable_excursion_pct": 0.60,
        "range_live_current_favorable_pct": 0.30,
        "range_live_retracement_confirmed": True,
        "range_live_liquidity_sweep": True,
        "range_live_rejection_confirmed": True,
        "range_live_momentum_reversal_confirmed": True,
        "range_live_reversal_score": 8.0,
    })
    assert decision.action == TradeDecisionType.HOLD


def test_closed_candle_range_reversal_also_requires_net_profit_after_costs():
    import time
    from ggpbot import TradeManagementBoard, TradeDecisionType

    board = TradeManagementBoard()
    common = {
        "side": "BUY", "entry": 100.0, "remaining_qty": 2.0,
        "initial_qty": 2.0, "roe": 2.0,
        "profit_mode": RANGE_MODE, "scalp_single_exit_enabled": True,
        "scalp_target_status": "UNKNOWN", "scalp_target_price": 0.0,
        "scalp_target_cost_status": "VALID",
        "scalp_target_estimated_cost_pct": 0.15,
        "scalp_target_cost_updated_at": time.time(),
        "scalp_target_expected_net_pct": 0.08,
        "range_favorable_move_pct": 0.50,
        "range_reversal_score": 8.0,
        "range_adverse_closed_candle": True,
        "range_adverse_liquidity_sweep": True,
        "range_adverse_rejection_candle": True,
        "strategy_momentum_enabled": False,
    }
    blocked = board.evaluate({**common, "current_price": 100.10})
    assert blocked.action == TradeDecisionType.HOLD

    allowed = board.evaluate({**common, "current_price": 100.21})
    assert allowed.action == TradeDecisionType.FULL_CLOSE
    assert allowed.params["net_profit_pct"] >= 0.05
