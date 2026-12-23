from ggp_profit_brain import (
    loss_only_momentum_exit_decision,
    loss_only_macd_tsi_reversal,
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
