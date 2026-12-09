import pandas as pd

from ggpbot import TradeManagementBoard, TradeDecisionType
from ggp_profit_brain import STANDARD_MODE


def base_context(**overrides):
    context = {
        "symbol": "BTC/USDT:USDT", "side": "BUY", "entry": 100.0,
        "current_price": 100.0, "atr": 1.0, "roe": 1.0,
        "remaining_qty": 2.0, "initial_qty": 2.0,
        "profit_mode": STANDARD_MODE, "tp1_hit": False, "tp2_hit": False,
        "tp1_price": 101.0, "tp2_price": 102.0,
        "synthetic_sl": 95.0, "execution_unresolved": False,
        "close_reconciliation_required": False, "recovery_hold": False,
        "momentum_management_mode": "SCALP_MODE",
        "momentum_scalp_target": 101.0,
        "momentum_scalp_net_profit_estimate": 0.0,
        "momentum_scalp_reversal_confirmed": False,
        "momentum_profit_protection_active": False,
        "peak_roe": 1.5, "peak_drawdown_roe": 0.0,
    }
    context.update(overrides)
    return context


def test_scalp_target_metadata_never_bypasses_verified_tp1_half_close():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=101.0, momentum_scalp_net_profit_estimate=1.25,
    ))
    assert decision.action == TradeDecisionType.PARTIAL_CLOSE
    assert decision.params["ratio"] == 0.5
    assert decision.params["target_remaining_qty"] == 1.0
    assert decision.params["close_reason"] == "TP1"


def test_single_indicator_warning_does_not_close_or_activate_protection():
    decision = TradeManagementBoard().evaluate(base_context(current_price=100.5))
    assert decision.action == TradeDecisionType.HOLD


def test_confirmed_joint_reversal_uses_board_full_close_decision():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=100.5, momentum_management_mode="PROFIT_PROTECTION_MODE",
        momentum_scalp_net_profit_estimate=0.25,
        momentum_scalp_reversal_confirmed=True,
    ))
    assert decision.action == TradeDecisionType.FULL_CLOSE
    assert decision.params["close_reason"] == "MOMENTUM_PROFIT_PROTECTION_VERIFIED_EXIT"


def test_pre_cross_deterioration_locks_profit_without_bypassing_tp_stages():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=100.5, momentum_management_mode="PROFIT_PROTECTION_MODE",
        momentum_scalp_net_profit_estimate=0.25, peak_drawdown_roe=0.5,
    ))
    assert decision.action == TradeDecisionType.LOCK_PROFITS
    assert decision.params["new_sl"] > 100.0
    assert decision.params["new_sl"] < 100.5


def test_standard_trade_keeps_existing_tp1_half_close():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=101.0, momentum_management_mode="TREND_MODE",
    ))
    assert decision.action == TradeDecisionType.PARTIAL_CLOSE
    assert decision.params["ratio"] == 0.5
    assert decision.params["target_remaining_qty"] == 1.0


def test_tp2_still_closes_the_remaining_runner():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=102.0, remaining_qty=1.0, tp1_hit=True,
        momentum_management_mode="TREND_MODE",
    ))
    assert decision.action == TradeDecisionType.FULL_CLOSE
    assert decision.params["close_reason"] == "TP2"


def test_unresolved_close_prevents_duplicate_exit_decisions():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=105.0, momentum_management_mode="PROFIT_PROTECTION_MODE",
        momentum_scalp_net_profit_estimate=1.0, momentum_scalp_reversal_confirmed=True,
        execution_unresolved=True,
    ))
    assert decision.action == TradeDecisionType.HOLD
    assert decision.reason == "exchange_execution_or_recovery_unresolved"


def test_momentum_modes_transition_trend_to_caution_to_trend():
    from ggp_momentum_management import assess_dynamic_momentum

    healthy = {"valid": True, "macd_supporting": True, "tsi_supporting": True,
               "histogram_expanding": True, "histogram_contracting": False,
               "macd_gap_contracting": False, "tsi_gap_contracting": False,
               "macd_opposite_cross": False, "tsi_opposite_cross": False}
    weakening = {**healthy, "histogram_expanding": False,
                 "macd_supporting": False, "histogram_contracting": True}
    trend = assess_dynamic_momentum(healthy, current_roe=0.5, peak_roe=1,
        peak_drawdown_roe=0.5, price_confirmation=False, estimated_net_profit=1)
    caution = assess_dynamic_momentum(weakening, current_roe=0.5, peak_roe=1,
        peak_drawdown_roe=0.5, price_confirmation=False, estimated_net_profit=1)
    recovered = assess_dynamic_momentum(healthy, current_roe=0.5, peak_roe=1,
        peak_drawdown_roe=0.5, price_confirmation=False, estimated_net_profit=1)
    assert trend["mode"] == "TREND_MODE"
    assert caution["mode"] == "SCALP_MODE"
    assert recovered["mode"] == "TREND_MODE"


def test_management_initialization_uses_confirmed_actual_fill(monkeypatch):
    import ggpbot

    original_state = ggpbot.STATE.copy()
    captured = {}
    frame = pd.DataFrame({"timestamp": [1_800_000_000_000]})
    monkeypatch.setattr(ggpbot, "macd_tsi_snapshot", lambda *_: {
        "valid": True, "macd_dominance": "BULLISH", "tsi_dominance": "SUPPORTING"})

    def capture_quality(snapshot, **kwargs):
        captured.update(kwargs)
        return {"quality": "MID", "score": 0, "evidence": []}

    monkeypatch.setattr(ggpbot, "classify_entry_quality", capture_quality)
    monkeypatch.setattr(ggpbot, "assess_dynamic_momentum", lambda *a, **k: {
        "valid": True, "mode": "TREND_MODE", "stage": "MOMENTUM_HEALTHY",
        "reason": "test", "evidence": []})
    monkeypatch.setattr(ggpbot, "log_execution", lambda *a, **k: None)
    try:
        ggpbot.STATE.clear()
        ggpbot.STATE.update({"trade_id": "fill-test-1"})
        ggpbot._initialize_management_momentum_after_fill(
            "BTC/USDT:USDT", "BUY", 101.25, 3.75, 2.0,
            {"closed_candle_frame": frame,
             "entry_pattern": "PATTERN_B_INSTITUTIONAL_TREND_CONTINUATION"})
        assert captured["entry_price"] == 101.25
        assert ggpbot.STATE["momentum_management_entry_price"] == 101.25
        assert ggpbot.STATE["momentum_management_filled_qty"] == 3.75
        assert ggpbot.STATE["entry_pattern"] == "PATTERN_B_INSTITUTIONAL_TREND_CONTINUATION"
    finally:
        ggpbot.STATE.clear()
        ggpbot.STATE.update(original_state)
