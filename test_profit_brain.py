from ggp_profit_brain import (
    RANGE_MODE, TREND_MODE, STANDARD_MODE,
    classify_profit_mode, advance_profit_mode, range_target_price, target_reached,
    select_range_target_pct, tp2_reassessment,
)
from ggp_market_intelligence import build_scalp_target


def test_unknown_or_missing_data_does_not_trigger_full_close_range_mode():
    mode, reason, _ = classify_profit_mode({"side": "BUY", "regime": "UNKNOWN"})
    assert mode == STANDARD_MODE
    assert "not_proven" in reason


def test_confirmed_trend_selects_trend_ride():
    mode, _, _ = classify_profit_mode({
        "side": "BUY", "regime": "STRONG_TREND", "trade_state": "TREND_RIDE",
        "adx": 30, "adx_slope": 1, "continuation_probability": 0.82,
        "di_plus": 32, "di_minus": 12, "momentum_strength": 78,
    })
    assert mode == TREND_MODE


def test_range_scalp_requires_multiple_weak_market_evidence():
    mode, _, evidence = classify_profit_mode({
        "side": "BUY", "regime": "CHOPPY", "trade_state": "RANGE_CHOP",
        "adx": 15, "adx_slope": -1.0, "continuation_probability": 0.38,
        "di_plus": 18, "di_minus": 17, "volume_ratio": 0.62,
        "momentum_strength": 20,
    })
    assert mode == RANGE_MODE
    assert "low_relative_volume" in evidence


def test_low_volume_alone_does_not_activate_range_scalp():
    mode, _, _ = classify_profit_mode({
        "side": "SELL", "regime": "UNKNOWN", "trade_state": "UNKNOWN",
        "adx": 24, "adx_slope": 1.0, "continuation_probability": 0.66,
        "di_plus": 15, "di_minus": 23, "volume_ratio": 0.60,
        "momentum_strength": 60,
    })
    assert mode == STANDARD_MODE


def test_range_target_is_conservative_when_thin_or_weak():
    target, _ = select_range_target_pct({
        "side": "BUY", "adx": 14, "continuation_probability": 0.30,
        "volume_ratio": 0.50, "thin_liquidity": True,
    })
    assert target == 0.5


def test_range_target_price_and_hit_are_directional():
    assert range_target_price("BUY", 100, 0.5) == 100.5
    assert range_target_price("SELL", 100, 0.5) == 99.5
    assert target_reached("BUY", 100.5, 100.5)
    assert target_reached("SELL", 99.5, 99.5)
    assert not target_reached("BUY", 100, 100.5)


def test_tp2_reassessment_closes_only_when_far_and_weak_or_structure_lost():
    decision, _ = tp2_reassessment("BUY", 100, 110, 2, 0.30, 17, -1, True)
    assert decision == "CLOSE"
    decision, _ = tp2_reassessment("SELL", 100, 90, 2, 0.82, 30, 1, True)
    assert decision == "HOLD"


def test_single_warning_does_not_force_close_losing_trade():
    from ggp_profit_brain import thesis_failure_action
    action, _ = thesis_failure_action("BUY", -1.0, 55, ["strong_reclaim"])
    assert action == "HOLD"


def test_two_independent_severe_signals_force_strict_exit():
    from ggp_profit_brain import thesis_failure_action
    action, reason = thesis_failure_action(
        "BUY", -2.0, 55, ["strong_reclaim", "di_flip_bearish"]
    )
    assert action == "EXIT"
    assert "multi_evidence_thesis_failure" in reason


def test_moderate_thesis_warning_on_positive_trade_requests_protection():
    from ggp_profit_brain import thesis_failure_action
    action, reason = thesis_failure_action("SELL", 3.0, 52, ["low_continuation_pressure"])
    assert action == "PROTECT"
    assert "protect_positive_trade" in reason


def test_structural_invalidation_forces_exit_even_below_score_threshold():
    from ggp_profit_brain import thesis_failure_action
    action, reason = thesis_failure_action("BUY", 4.0, 20, [], structural_invalidation=True)
    assert action == "EXIT"
    assert reason == "structural_invalidation"


def test_adaptive_trail_gives_confirmed_trend_more_room_than_distribution():
    from ggp_profit_brain import adaptive_trail_multiplier
    trend = adaptive_trail_multiplier(1.5, 0.85, 30, 20, 0, "TREND_RIDE", 2, True)
    risk = adaptive_trail_multiplier(1.5, 0.40, 16, 75, 4, "EMA50_BREAK_CONFIRMED", 30, True)
    assert trend > risk
    assert 0.55 <= risk <= 3.5


def test_ema_context_requires_completed_candle_history():
    from ggp_profit_brain import ema_trend_context
    import pandas as pd
    short = pd.DataFrame({"close": [1.0] * 20})
    assert ema_trend_context(short, "BUY")["state"] == "INSUFFICIENT_DATA"


def test_ema_context_classifies_aligned_uptrend():
    from ggp_profit_brain import ema_trend_context
    import pandas as pd
    closes = [100 + i * 0.5 for i in range(70)]
    frame = pd.DataFrame({"close": closes})
    result = ema_trend_context(frame, "BUY")
    assert result["state"] == "TREND_RIDE"
    assert result["trend_aligned"] is True


def test_buy_sell_opposing_liquidity_targets_trigger_in_correct_direction():
    buy = build_scalp_target("BUY", 100.0, 100.90)
    sell = build_scalp_target("SELL", 100.0, 99.10)
    assert buy["status"] == sell["status"] == "VALID"
    assert target_reached("BUY", 100.5, buy["target_price"])
    assert not target_reached("BUY", 100.4, buy["target_price"])
    assert target_reached("SELL", 99.5, sell["target_price"])
    assert not target_reached("SELL", 99.6, sell["target_price"])


def test_opposing_liquidity_scalp_plan_has_two_ordered_50_50_targets():
    buy = build_scalp_target("BUY", 100.0, 100.90)
    sell = build_scalp_target("SELL", 100.0, 99.10)
    assert buy["status"] == sell["status"] == "VALID"
    assert 100.0 < buy["tp1_target_price"] < buy["target_price"] < 100.90
    assert 99.10 < sell["target_price"] < sell["tp1_target_price"] < 100.0
    assert build_scalp_target("BUY", 100.0, 100.20)["status"] == "NO_TARGET"


def test_new_position_starts_scalp_and_requires_two_distinct_candles_for_trend():
    current, pending, count, changed = advance_profit_mode(
        RANGE_MODE, TREND_MODE, "", 0
    )
    assert (current, pending, count, changed) == (RANGE_MODE, TREND_MODE, 1, False)

    # Repeated evaluation of the same candle is prevented by the caller's candle timestamp gate.
    current, pending, count, changed = advance_profit_mode(
        current, TREND_MODE, pending, count
    )
    assert (current, pending, count, changed) == (TREND_MODE, TREND_MODE, 0, True)


def test_missing_or_nontrend_evidence_keeps_position_in_scalp_mode():
    current, pending, count, changed = advance_profit_mode(
        RANGE_MODE, STANDARD_MODE, "", 0
    )
    assert (current, pending, count, changed) == (RANGE_MODE, RANGE_MODE, 0, False)


def test_trend_mode_returns_to_scalp_after_two_closed_candle_confirmations():
    current, pending, count, changed = advance_profit_mode(
        TREND_MODE, RANGE_MODE, "", 0
    )
    assert (current, pending, count, changed) == (TREND_MODE, RANGE_MODE, 1, False)
    current, pending, count, changed = advance_profit_mode(
        current, RANGE_MODE, pending, count
    )
    assert (current, pending, count, changed) == (RANGE_MODE, RANGE_MODE, 0, True)


def test_trade_board_exits_only_after_structure_break_and_keeps_pullback():
    import ggpbot
    board = ggpbot.TradeManagementBoard()
    common = {
        "trade_id": "wide-stop-breakdown",
        "side": "BUY", "entry": 100.0, "current_price": 99.0, "atr": 1.0,
        "roe": -3.0, "remaining_qty": 1.0, "initial_qty": 1.0,
        "risk_advisor": {
            "recommendation": "PROTECT_OR_REASSESS",
            "warning_level": 2,
            "stop_risk_details": {"stop_exposure_risk": "HIGH"},
            "indicator_evidence": {
                "ema9_two_close_break": True,
                "macd_opposed": True,
                "tsi_opposed": True,
                "closed_structure_break": False,
            },
        },
    }
    pullback = board.evaluate(dict(common))
    assert pullback.action not in (
        ggpbot.TradeDecisionType.THESIS_FAILURE_EXIT,
        ggpbot.TradeDecisionType.FULL_CLOSE,
    )

    breakdown = dict(common)
    breakdown["risk_advisor"] = dict(common["risk_advisor"])
    breakdown["risk_advisor"]["indicator_evidence"] = {
        "ema9_two_close_break": True,
        "macd_opposed": True,
        "tsi_opposed": True,
        "closed_structure_break": True,
    }
    decision = board.evaluate(breakdown)
    assert decision.action == ggpbot.TradeDecisionType.THESIS_FAILURE_EXIT



def test_advisor_warning_never_overrides_profitable_trade_management_or_tp1():
    import ggpbot
    board = ggpbot.TradeManagementBoard()
    context = {
        "trade_id": "profitable-tp1",
        "side": "BUY",
        "entry": 100.0,
        "current_price": 102.0,
        "atr": 1.0,
        "roe": 2.0,
        "remaining_qty": 1.0,
        "initial_qty": 1.0,
        "tp1_price": 101.0,
        "tp1_hit": False,
        "tp2_hit": False,
        "risk_advisor": {
            "recommendation": "THESIS_FAILURE_EXIT",
            "warning_level": 3,
            "stop_risk_details": {"stop_exposure_risk": "HIGH"},
            "indicator_evidence": {
                "ema9_two_close_break": True,
                "macd_opposed": True,
                "tsi_opposed": True,
                "structure_break": True,
            },
        },
    }
    decision = board.evaluate(context)
    assert decision.action == ggpbot.TradeDecisionType.PARTIAL_CLOSE
    assert decision.params["ratio"] == 0.5
    assert decision.reason == "TP1_FIXED_50_PERCENT_OF_ORIGINAL_FILLED_QTY"


def test_advisor_requires_exact_structure_evidence_field_from_indicator_engine():
    from ggp_trade_risk_advisor import early_loss_protection_action
    advice = {
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": True,
            "macd_opposed": True,
            "tsi_opposed": True,
            "structure_break": True,
        },
    }
    action, reason = early_loss_protection_action("BUY", -2.0, advice)
    assert action == "EXIT"
    assert reason == "wide_stop_ema9_macd_tsi_and_structure_break"


def test_advisor_never_overrides_profitable_trade_management_or_tp2_runner_exit():
    import ggpbot
    board = ggpbot.TradeManagementBoard()
    context = {
        "trade_id": "profitable-tp2",
        "side": "BUY",
        "entry": 100.0,
        "current_price": 103.0,
        "atr": 1.0,
        "roe": 6.0,
        "remaining_qty": 0.5,
        "initial_qty": 1.0,
        "tp1_hit": True,
        "tp2_hit": False,
        "tp2_price": 102.5,
        "risk_advisor": {
            "recommendation": "THESIS_FAILURE_EXIT",
            "warning_level": 3,
            "stop_risk_details": {"stop_exposure_risk": "HIGH"},
            "indicator_evidence": {
                "ema9_two_close_break": True,
                "macd_opposed": True,
                "tsi_opposed": True,
                "structure_break": True,
            },
        },
    }
    decision = board.evaluate(context)
    assert decision.action == ggpbot.TradeDecisionType.FULL_CLOSE
    assert decision.reason == "TP2_FINAL_50_PERCENT_RUNNER_TARGET"
    assert decision.params["close_reason"] == "TP2"


def test_all_authorized_strategy_setups_share_the_same_tp1_tp2_manager_policy():
    import ggpbot

    setups = (
        "LIQUIDITY_SWEEP_REVERSAL",
        "FAILED_AUCTION_REVERSAL",
        "EXHAUSTION_REVERSAL",
        "TREND_CONTINUATION_RETEST",
        "ACCEPTANCE_CONTINUATION",
    )
    board = ggpbot.TradeManagementBoard()
    warning = {
        "recommendation": "THESIS_FAILURE_EXIT",
        "warning_level": 3,
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": True,
            "macd_opposed": True,
            "tsi_opposed": True,
            "structure_break": True,
        },
    }

    for setup in setups:
        tp1 = board.evaluate({
            "trade_id": f"tp1-{setup}",
            "side": "BUY", "entry": 100.0, "current_price": 102.0,
            "atr": 1.0, "roe": 2.0,
            "remaining_qty": 1.0, "initial_qty": 1.0,
            "tp1_price": 101.0, "tp2_price": 103.0,
            "tp1_hit": False, "tp2_hit": False,
            "strategy_setup_type": setup,
            "management_authority": "UNIFIED_LIVE_TRADE_MANAGER",
            "risk_advisor": warning,
        })
        assert tp1.action == ggpbot.TradeDecisionType.PARTIAL_CLOSE, setup
        assert tp1.reason == "TP1_FIXED_50_PERCENT_OF_ORIGINAL_FILLED_QTY", setup
        assert tp1.params["ratio"] == 0.5

        tp2 = board.evaluate({
            "trade_id": f"tp2-{setup}",
            "side": "BUY", "entry": 100.0, "current_price": 104.0,
            "atr": 1.0, "roe": 4.0,
            "remaining_qty": 0.5, "initial_qty": 1.0,
            "tp1_price": 101.0, "tp2_price": 103.0,
            "tp1_hit": True, "tp2_hit": False,
            "strategy_setup_type": setup,
            "management_authority": "UNIFIED_LIVE_TRADE_MANAGER",
            "risk_advisor": warning,
        })
        assert tp2.action == ggpbot.TradeDecisionType.FULL_CLOSE, setup
        assert tp2.reason == "TP2_FINAL_50_PERCENT_RUNNER_TARGET", setup


def test_all_authorized_strategy_setups_share_loss_only_advisor_overlay():
    import ggpbot

    setups = (
        "LIQUIDITY_SWEEP_REVERSAL",
        "FAILED_AUCTION_REVERSAL",
        "EXHAUSTION_REVERSAL",
        "TREND_CONTINUATION_RETEST",
        "ACCEPTANCE_CONTINUATION",
    )
    board = ggpbot.TradeManagementBoard()
    risk_advice = {
        "recommendation": "PROTECT_OR_REASSESS",
        "warning_level": 2,
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": True,
            "macd_opposed": True,
            "tsi_opposed": True,
            "structure_break": True,
        },
    }
    for setup in setups:
        decision = board.evaluate({
            "trade_id": f"risk-{setup}",
            "side": "BUY", "entry": 100.0, "current_price": 98.0,
            "atr": 1.0, "roe": -2.0,
            "remaining_qty": 1.0, "initial_qty": 1.0,
            "tp1_price": 101.0, "tp2_price": 103.0,
            "tp1_hit": False, "tp2_hit": False,
            "strategy_setup_type": setup,
            "management_authority": "UNIFIED_LIVE_TRADE_MANAGER",
            "risk_advisor": risk_advice,
        })
        assert decision.action == ggpbot.TradeDecisionType.THESIS_FAILURE_EXIT, setup
        assert decision.reason == "wide_stop_ema9_macd_tsi_and_structure_break", setup



def test_pre_cross_loss_exit_is_shared_by_all_authorized_strategy_setups():
    import ggpbot

    setups = (
        "LIQUIDITY_SWEEP_REVERSAL",
        "FAILED_AUCTION_REVERSAL",
        "EXHAUSTION_REVERSAL",
        "TREND_CONTINUATION_RETEST",
        "ACCEPTANCE_CONTINUATION",
    )
    board = ggpbot.TradeManagementBoard()
    warning = {
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": True,
            "macd_opposed": False,
            "tsi_opposed": False,
            "macd_pre_cross_fading": True,
            "tsi_pre_cross_fading": True,
            "closed_structure_break": True,
        },
    }
    for setup in setups:
        decision = board.evaluate({
            "trade_id": f"pre-cross-{setup}",
            "side": "BUY", "entry": 100.0, "current_price": 98.0,
            "atr": 1.0, "roe": -2.0,
            "remaining_qty": 1.0, "initial_qty": 1.0,
            "tp1_price": 101.0, "tp2_price": 103.0,
            "tp1_hit": False, "tp2_hit": False,
            "strategy_setup_type": setup,
            "management_authority": "UNIFIED_LIVE_TRADE_MANAGER",
            "risk_advisor": warning,
        })
        assert decision.action == ggpbot.TradeDecisionType.THESIS_FAILURE_EXIT, setup
        assert decision.reason == "wide_stop_pre_cross_macd_tsi_weakening_and_structure_break", setup
