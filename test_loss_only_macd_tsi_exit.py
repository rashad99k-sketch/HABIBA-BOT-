from ggp_profit_brain import (
    loss_only_momentum_exit_decision,
    loss_only_macd_tsi_reversal,
    loss_only_exit_context_decision,
)


def test_losing_position_with_both_opposite_crosses_exits():
    should_exit, reason = loss_only_momentum_exit_decision(-1.25, True, True, True)
    assert should_exit is True
    assert reason == "loss_only_macd_tsi_confirmed_reversal"


def test_losing_position_with_macd_only_does_not_exit():
    should_exit, _ = loss_only_momentum_exit_decision(-1.25, True, False, True)
    assert should_exit is False


def test_losing_position_with_tsi_only_does_not_exit():
    should_exit, _ = loss_only_momentum_exit_decision(-1.25, False, True, True)
    assert should_exit is False


def test_profitable_position_never_uses_loss_only_exit_even_if_both_reverse():
    should_exit, reason = loss_only_momentum_exit_decision(0.01, True, True, True)
    assert should_exit is False
    assert reason == "loss_gate_inactive"


def test_break_even_position_never_uses_loss_only_exit():
    should_exit, _ = loss_only_momentum_exit_decision(0.0, True, True, True)
    assert should_exit is False


def test_incomplete_candle_never_triggers_exit():
    should_exit, reason = loss_only_momentum_exit_decision(-2.0, True, True, False)
    assert should_exit is False
    assert reason == "closed_candle_not_confirmed"


def test_missing_or_insufficient_indicator_data_fails_closed():
    import pandas as pd
    should_exit, reason, _ = loss_only_macd_tsi_reversal(
        pd.DataFrame({"close": [100.0] * 30}), "BUY", -2.0,
        closed_candle_confirmed=True,
    )
    assert should_exit is False
    assert reason == "insufficient_closed_candles"


def test_non_losing_position_does_not_calculate_exit_signal():
    import pandas as pd
    should_exit, reason, _ = loss_only_macd_tsi_reversal(
        pd.DataFrame({"close": [100.0] * 80}), "BUY", 0.5,
        closed_candle_confirmed=True,
    )
    assert should_exit is False
    assert reason == "loss_gate_inactive"


def _context(**overrides):
    values = {
        "roe_pct": -3.0,
        "macd_reversed": True,
        "tsi_reversed": True,
        "closed_candle_confirmed": True,
        "ema_state": "EMA50_BREAK_CONFIRMED",
        "pullback_type": "REVERSAL",
        "continuation_probability": 0.30,
        "hold_quality": "WEAK",
        "counter_pressure": 75.0,
        "reclaim_risk": 70.0,
        "structural_invalidation": True,
        "stop_price": 95.0,
        "current_price": 98.0,
        "atr": 2.0,
        "side": "BUY",
    }
    values.update(overrides)
    return values


def test_context_guard_exits_only_after_momentum_and_price_thesis_failure():
    should_exit, reason, diag = loss_only_exit_context_decision(**_context())
    assert should_exit is True
    assert reason == "loss_only_context_confirmed_thesis_failure"
    assert diag["active_stop_distance_atr"] == 1.5


def test_context_guard_holds_during_ema9_micro_pullback_even_with_both_crosses():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(
        ema_state="EMA9_MICRO_PULLBACK",
        pullback_type="STRONG_PULLBACK",
        structural_invalidation=False,
    ))
    assert should_exit is False
    assert reason == "healthy_pullback_or_trend_continuation"


def test_context_guard_holds_during_weak_pullback():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(
        ema_state="TREND_RIDE",
        pullback_type="WEAK_PULLBACK",
        structural_invalidation=False,
    ))
    assert should_exit is False
    assert reason == "healthy_pullback_or_trend_continuation"


def test_context_guard_does_not_exit_on_momentum_only_without_price_failure():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(
        ema_state="EMA20_PULLBACK",
        pullback_type="STRONG_PULLBACK",
        structural_invalidation=False,
        counter_pressure=40.0,
        reclaim_risk=35.0,
    ))
    assert should_exit is False
    assert reason == "healthy_pullback_or_trend_continuation"


def test_context_guard_requires_both_macd_and_tsi():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(tsi_reversed=False))
    assert should_exit is False
    assert reason == "both_momentum_crossovers_not_confirmed"


def test_context_guard_requires_known_protective_stop_geometry():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(stop_price=0.0))
    assert should_exit is False
    assert reason == "protective_stop_or_price_context_unavailable"


def test_context_guard_rejects_stop_on_wrong_side_for_buy():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(stop_price=99.0))
    assert should_exit is False
    assert reason == "protective_stop_geometry_invalid_or_already_breached"


def test_context_guard_sell_uses_correct_stop_geometry():
    should_exit, reason, diag = loss_only_exit_context_decision(**_context(
        side="SELL", current_price=102.0, stop_price=105.0,
    ))
    assert should_exit is True
    assert diag["active_stop_distance_atr"] == 1.5


def test_context_guard_does_not_override_positive_or_flat_roe():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(roe_pct=0.1))
    assert should_exit is False
    assert reason == "loss_gate_inactive"


def test_context_guard_waits_for_closed_candle():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(closed_candle_confirmed=False))
    assert should_exit is False
    assert reason == "closed_candle_not_confirmed"


def test_structural_invalidation_overrides_healthy_pullback_label():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(
        ema_state="EMA9_MICRO_PULLBACK",
        pullback_type="WEAK_PULLBACK",
        structural_invalidation=True,
    ))
    assert should_exit is True
    assert reason == "loss_only_context_confirmed_thesis_failure"


def test_continuation_score_cannot_override_structural_invalidation():
    should_exit, reason, _ = loss_only_exit_context_decision(**_context(
        ema_state="TREND_RIDE",
        pullback_type="WEAK_PULLBACK",
        continuation_probability=0.95,
        hold_quality="STRONG",
        structural_invalidation=True,
    ))
    assert should_exit is True
    assert reason == "loss_only_context_confirmed_thesis_failure"
