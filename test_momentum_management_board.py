from ggpbot import TradeManagementBoard, TradeDecisionType
from ggp_profit_brain import RANGE_MODE, STANDARD_MODE


def base_context(**overrides):
    context = {
        "symbol": "BTC/USDT:USDT", "side": "BUY", "entry": 100.0,
        "current_price": 100.0, "atr": 1.0, "roe": 1.0,
        "remaining_qty": 2.0, "initial_qty": 2.0,
        "profit_mode": RANGE_MODE, "tp1_hit": False, "tp2_hit": False,
        "tp1_price": 101.0, "tp2_price": 102.0,
        "synthetic_sl": 95.0, "execution_unresolved": False,
        "close_reconciliation_required": False, "recovery_hold": False,
        "momentum_management_mode": "UNCLASSIFIED",
        "momentum_scalp_target": 0.0,
        "momentum_scalp_net_profit_estimate": 0.0,
        "momentum_scalp_reversal_confirmed": False,
    }
    context.update(overrides)
    return context


def test_late_scalp_target_closes_100_percent_once_without_tp1_tp2():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=101.0, momentum_management_mode="SCALP_MODE_SINGLE_EXIT",
        momentum_scalp_target=101.0, momentum_scalp_net_profit_estimate=1.25,
    ))
    assert decision.action == TradeDecisionType.FULL_CLOSE
    assert decision.params["close_reason"] == "SCALP_MODE_SINGLE_EXIT"
    assert decision.params["close_fraction"] == 1.0
    assert "TP1" not in decision.reason and "TP2" not in decision.reason


def test_macd_warning_or_target_not_reached_does_not_close_scalp():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=100.5, momentum_management_mode="SCALP_MODE_SINGLE_EXIT",
        momentum_scalp_target=101.0, momentum_scalp_net_profit_estimate=0.5,
        momentum_scalp_reversal_confirmed=False,
    ))
    assert decision.action == TradeDecisionType.HOLD


def test_only_profitable_confirmed_reversal_triggers_scalp_exit():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=100.5, momentum_management_mode="SCALP_MODE_SINGLE_EXIT",
        momentum_scalp_target=101.0, momentum_scalp_net_profit_estimate=0.25,
        momentum_scalp_reversal_confirmed=True,
    ))
    assert decision.action == TradeDecisionType.FULL_CLOSE
    assert decision.params["close_reason"] == "SCALP_MODE_CONFIRMED_REVERSAL"


def test_standard_trade_keeps_existing_tp1_half_close():
    decision = TradeManagementBoard().evaluate(base_context(
        current_price=101.0, profit_mode=STANDARD_MODE,
        momentum_management_mode="TREND_MODE",
    ))
    assert decision.action == TradeDecisionType.PARTIAL_CLOSE
    assert decision.params["ratio"] == 0.5
    assert decision.params["target_remaining_qty"] == 1.0
