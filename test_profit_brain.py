from ggp_profit_brain import (
    RANGE_MODE, TREND_MODE, STANDARD_MODE, range_intrabar_reversal_should_exit,
    classify_profit_mode, advance_profit_mode, range_target_price, target_reached,
    select_range_target_pct, tp2_reassessment, range_reversal_should_exit,
    classify_entry_management_profile,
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


def test_new_position_starts_neutral_and_requires_two_distinct_candles_for_trend():
    current, pending, count, changed = advance_profit_mode(
        STANDARD_MODE, TREND_MODE, "", 0
    )
    assert (current, pending, count, changed) == (STANDARD_MODE, TREND_MODE, 1, False)

    # The caller only invokes this transition once per distinct closed candle.
    current, pending, count, changed = advance_profit_mode(
        current, TREND_MODE, pending, count
    )
    assert (current, pending, count, changed) == (TREND_MODE, TREND_MODE, 0, True)


def test_missing_or_nontrend_evidence_keeps_neutral_policy_until_regime_is_proven():
    current, pending, count, changed = advance_profit_mode(
        STANDARD_MODE, STANDARD_MODE, "", 0
    )
    assert (current, pending, count, changed) == (STANDARD_MODE, STANDARD_MODE, 0, False)

    # A previously confirmed range regime is not discarded by one missing-data candle.
    current, pending, count, changed = advance_profit_mode(
        RANGE_MODE, STANDARD_MODE, "", 0
    )
    assert (current, pending, count, changed) == (RANGE_MODE, STANDARD_MODE, 1, False)


def test_trend_mode_returns_to_scalp_after_two_closed_candle_confirmations():
    current, pending, count, changed = advance_profit_mode(
        TREND_MODE, RANGE_MODE, "", 0
    )
    assert (current, pending, count, changed) == (TREND_MODE, RANGE_MODE, 1, False)
    current, pending, count, changed = advance_profit_mode(
        current, RANGE_MODE, pending, count
    )
    assert (current, pending, count, changed) == (RANGE_MODE, RANGE_MODE, 0, True)



def test_confirmed_weak_volume_and_liquidity_classifies_as_range_scalp():
    mode, reason, evidence = classify_profit_mode({
        "side": "BUY", "regime": "UNKNOWN", "trade_state": "UNKNOWN",
        "adx": 16.0, "adx_slope": -0.5,
        "continuation_probability": 0.40,
        "di_plus": 18.0, "di_minus": 17.0,
        "volume_ratio": 0.55, "momentum_strength": 28.0,
        "liquidity_quality": "THIN",
        "spread_pct": 0.20, "orderbook_depth_usdt": 500.0,
        "min_orderbook_depth_usdt": 2000.0,
    })
    assert mode == RANGE_MODE
    assert "low_relative_volume" in evidence
    assert "thin_liquidity_evidence" in evidence
    assert "confirmed" in reason


def test_strong_trend_with_healthy_volume_and_aligned_di_is_not_scalp():
    mode, _, _ = classify_profit_mode({
        "side": "SELL", "regime": "STRONG_TREND", "trade_state": "TREND_RIDE",
        "adx": 31.0, "adx_slope": 1.0,
        "continuation_probability": 0.84,
        "di_plus": 12.0, "di_minus": 34.0,
        "volume_ratio": 1.45, "momentum_strength": 72.0,
        "liquidity_quality": "HEALTHY", "structure_broken": False,
    })
    assert mode == TREND_MODE


def test_trend_can_demote_to_scalp_only_after_two_confirmed_closed_candles():
    current = TREND_MODE
    pending = ""
    count = 0

    current, pending, count, changed = advance_profit_mode(
        current, RANGE_MODE, pending, count
    )
    assert (current, pending, count, changed) == (TREND_MODE, RANGE_MODE, 1, False)

    current, pending, count, changed = advance_profit_mode(
        current, RANGE_MODE, pending, count
    )
    assert (current, pending, count, changed) == (RANGE_MODE, RANGE_MODE, 0, True)


def test_tp1_and_tp2_price_reach_policy_remains_directional_and_distinct():
    assert range_target_price("BUY", 100.0, 0.5) == 100.5
    assert range_target_price("BUY", 100.0, 1.0) == 101.0
    assert range_target_price("SELL", 100.0, 0.5) == 99.5
    assert range_target_price("SELL", 100.0, 1.0) == 99.0



def test_range_reversal_profit_capture_rejects_missing_sweep_or_insufficient_move():
    base = {
        "profit_mode": RANGE_MODE, "side": "BUY",
        "favorable_move_pct": 0.25, "reversal_score": 6,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": True,
    }
    assert range_reversal_should_exit(base)[0] is True
    base["adverse_liquidity_sweep"] = False
    assert range_reversal_should_exit(base) == (
        False, "no_sweep_and_no_confirmed_rejection_candle"
    )
    base["adverse_liquidity_sweep"] = True
    base["favorable_move_pct"] = 0.20
    assert range_reversal_should_exit(base) == (
        False, "favorable_price_move_below_0_25_pct"
    )


def test_range_reversal_profit_capture_does_not_close_trend_or_weak_reversal():
    trend = {
        "profit_mode": TREND_MODE, "side": "BUY",
        "favorable_move_pct": 0.50, "reversal_score": 9,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": True,
    }
    weak = {
        "profit_mode": RANGE_MODE, "side": "SELL",
        "favorable_move_pct": 0.50, "reversal_score": 2,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": True,
    }
    assert range_reversal_should_exit(trend)[0] is False
    assert range_reversal_should_exit(weak) == (
        False, "reversal_evidence_below_threshold"
    )


def test_range_reversal_profit_capture_requires_valid_side():
    assert range_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "HOLD",
        "favorable_move_pct": 0.50, "reversal_score": 9,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": True,
    }) == (False, "invalid_side")


def test_range_profit_capture_uses_price_move_threshold_not_roe():
    from ggp_profit_brain import range_reversal_should_exit
    base = {
        "profit_mode": RANGE_MODE, "side": "BUY",
        "favorable_move_pct": 0.25, "reversal_score": 6,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": True,
    }
    assert range_reversal_should_exit(base) == (
        True, "range_scalp_0_25_price_move_sweep_profit_capture"
    )
    base["favorable_move_pct"] = 0.50
    assert range_reversal_should_exit(base) == (
        True, "range_scalp_0_50_price_move_sweep_profit_capture"
    )


def test_range_profit_capture_rejects_move_below_quarter_percent():
    from ggp_profit_brain import range_reversal_should_exit
    ctx = {
        "profit_mode": RANGE_MODE, "side": "SELL",
        "favorable_move_pct": 0.249, "reversal_score": 10,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": True,
    }
    assert range_reversal_should_exit(ctx) == (
        False, "favorable_price_move_below_0_25_pct"
    )


def test_range_profit_capture_requires_actual_adverse_liquidity_sweep():
    from ggp_profit_brain import range_reversal_should_exit
    ctx = {
        "profit_mode": RANGE_MODE, "side": "SELL",
        "favorable_move_pct": 0.50, "reversal_score": 10,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": False,
    }
    assert range_reversal_should_exit(ctx) == (
        False, "no_sweep_and_no_confirmed_rejection_candle"
    )


def test_range_profit_capture_is_suppressed_outside_range_mode():
    from ggp_profit_brain import range_reversal_should_exit
    ctx = {
        "profit_mode": TREND_MODE, "side": "BUY",
        "favorable_move_pct": 0.50, "reversal_score": 10,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": True,
    }
    assert range_reversal_should_exit(ctx) == (False, "not_range_scalp_mode")


def test_range_profit_capture_allows_confirmed_rejection_without_liquidity_sweep():
    base = {
        "profit_mode": RANGE_MODE, "side": "BUY",
        "favorable_move_pct": 0.25, "reversal_score": 7,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": False,
        "adverse_rejection_candle": True, "momentum_reversal_confirmed": True,
    }
    assert range_reversal_should_exit(base) == (
        True, "range_scalp_0_25_price_move_confirmed_rejection_profit_capture"
    )
    base["side"] = "SELL"
    base["favorable_move_pct"] = 0.50
    assert range_reversal_should_exit(base) == (
        True, "range_scalp_0_50_price_move_confirmed_rejection_profit_capture"
    )


def test_no_sweep_fallback_requires_all_independent_confirmations():
    base = {
        "profit_mode": RANGE_MODE, "side": "BUY",
        "favorable_move_pct": 0.50, "reversal_score": 7,
        "adverse_closed_candle": True, "adverse_liquidity_sweep": False,
        "adverse_rejection_candle": True, "momentum_reversal_confirmed": False,
    }
    assert range_reversal_should_exit(base) == (
        False, "no_sweep_momentum_reversal_not_confirmed"
    )
    base["momentum_reversal_confirmed"] = True
    base["adverse_rejection_candle"] = False
    assert range_reversal_should_exit(base) == (
        False, "no_sweep_and_no_confirmed_rejection_candle"
    )
    base["adverse_rejection_candle"] = True
    base["reversal_score"] = 6.9
    assert range_reversal_should_exit(base) == (
        False, "no_sweep_reversal_score_below_strict_threshold"
    )


def test_explicit_sideways_regime_can_confirm_with_one_missing_indicator():
    mode, _, evidence = classify_profit_mode({
        "side": "BUY", "regime": "SIDEWAYS", "trade_state": "UNKNOWN",
        "adx": 15.0, "adx_slope": -1.0, "continuation_probability": None,
        "volume_ratio": 0.60, "momentum_strength": 25.0,
    })
    assert mode == RANGE_MODE
    assert "range_or_chop_regime" in evidence

def test_range_single_exit_accepts_quarter_percent_without_changing_two_stage_policy():
    buy = build_scalp_target("BUY", 100.0, 100.40, candidates=(0.25, 0.5, 1.0), single_exit=True)
    sell = build_scalp_target("SELL", 100.0, 99.60, candidates=(0.25, 0.5, 1.0), single_exit=True)
    assert buy["status"] == sell["status"] == "VALID"
    assert buy["target_pct"] == sell["target_pct"] == 0.25
    assert buy["tp1_target_price"] == sell["tp1_target_price"] == 0.0
    assert buy["target_price"] == 100.25
    assert sell["target_price"] == 99.75


def test_range_single_exit_selects_largest_target_that_fits_before_opposing_pool():
    plan = build_scalp_target("BUY", 100.0, 100.70, candidates=(0.25, 0.5, 1.0), single_exit=True)
    assert plan["status"] == "VALID"
    assert plan["target_pct"] == 0.5
    assert plan["target_price"] == 100.5
    assert plan["tp1_target_price"] == 0.0


def test_single_exit_does_not_weaken_existing_two_stage_minimum():
    plan = build_scalp_target("BUY", 100.0, 100.40)
    assert plan["status"] == "NO_TARGET"
    assert plan["reason"] == "insufficient_room_for_two_stage_50_50_scalp_target"


def test_single_exit_rejects_pool_without_minimum_target_room():
    # 0.20% room is below the 0.25% minimum target plus 0.05% pool buffer.
    plan = build_scalp_target("SELL", 100.0, 99.80, candidates=(0.25, 0.5, 1.0), single_exit=True)
    assert plan["status"] == "NO_TARGET"
    assert plan["target_price"] == 0.0

def test_intrabar_range_capture_closes_buy_on_live_rejection_after_each_mfe_tier():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    for mfe, expected in ((0.25, "0.25%"), (0.50, "0.50%"), (1.00, "1.00%")):
        decision, reason, tier = range_intrabar_reversal_should_exit({
            "profit_mode": RANGE_MODE, "side": "BUY",
            "favorable_excursion_pct": mfe, "current_favorable_pct": 0.10,
            "live_retracement_confirmed": True, "live_liquidity_sweep": True,
            "live_rejection_confirmed": True, "momentum_reversal_confirmed": True,
            "reversal_score": 6.0,
        })
        assert decision is True
        assert tier == expected
        assert "intrabar" in reason


def test_intrabar_range_capture_handles_sell_rejection_without_waiting_for_close():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    decision, reason, tier = range_intrabar_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "SELL",
        "favorable_excursion_pct": 0.55, "current_favorable_pct": 0.20,
        "live_retracement_confirmed": True, "live_liquidity_sweep": False,
        "live_rejection_confirmed": True, "reversal_score": 7.0,
        "momentum_reversal_confirmed": True,
    })
    assert decision is True
    assert tier == "0.50%"
    assert "intrabar" in reason


def test_intrabar_range_capture_does_not_close_on_favorable_move_without_reversal():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    decision, reason, tier = range_intrabar_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "BUY",
        "favorable_excursion_pct": 1.0, "current_favorable_pct": 0.8,
        "live_retracement_confirmed": False, "live_liquidity_sweep": False,
        "live_rejection_confirmed": False, "reversal_score": 10.0,
    })
    assert decision is False
    assert reason == "no_live_intrabar_retracement"
    assert tier == ""


def test_intrabar_range_capture_never_overrides_confirmed_trend_ride():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    decision, reason, tier = range_intrabar_reversal_should_exit({
        "profit_mode": TREND_MODE, "side": "BUY",
        "favorable_excursion_pct": 1.2, "current_favorable_pct": 1.0,
        "live_retracement_confirmed": True, "live_liquidity_sweep": True,
        "reversal_score": 10.0,
    })
    assert decision is False
    assert reason == "trend_or_unsupported_mode"
    assert tier == ""


def test_intrabar_reversal_capture_is_available_in_standard_mode():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    decision, _, tier = range_intrabar_reversal_should_exit({
        "profit_mode": STANDARD_MODE, "side": "BUY",
        "favorable_excursion_pct": 0.30, "current_favorable_pct": 0.12,
        "live_retracement_confirmed": True, "live_liquidity_sweep": True,
        "live_rejection_confirmed": True, "momentum_reversal_confirmed": True,
        "reversal_score": 6.0,
    })
    assert decision is True
    assert tier == "0.25%"


def test_intrabar_range_capture_requires_valid_side_and_reversal_confirmation():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    invalid = range_intrabar_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "FLAT",
        "favorable_excursion_pct": 0.5, "current_favorable_pct": 0.2,
        "live_retracement_confirmed": True, "live_liquidity_sweep": True,
        "reversal_score": 10,
    })
    weak = range_intrabar_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "SELL",
        "favorable_excursion_pct": 0.5, "current_favorable_pct": 0.2,
        "live_retracement_confirmed": True, "live_liquidity_sweep": False,
        "live_rejection_confirmed": True, "reversal_score": 8,
        "momentum_reversal_confirmed": False,
    })
    assert invalid == (False, "invalid_side", "")
    assert weak == (False, "live_rejection_momentum_not_confirmed", "")


def test_range_scalp_capture_caps_single_target_at_one_percent():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    decision, _, tier = range_intrabar_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "BUY",
        "favorable_excursion_pct": 2.1, "current_favorable_pct": 1.4,
        "live_retracement_confirmed": True, "live_liquidity_sweep": True,
        "live_rejection_confirmed": True, "momentum_reversal_confirmed": True,
        "reversal_score": 8.0,
    })
    assert decision is True
    assert tier == "1.00%"


def test_intrabar_capture_never_closes_a_reversal_after_profit_has_been_lost():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    decision, reason, tier = range_intrabar_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "SELL",
        "favorable_excursion_pct": 0.8, "current_favorable_pct": -0.05,
        "live_retracement_confirmed": True, "live_liquidity_sweep": True,
        "reversal_score": 10.0,
    })
    assert decision is False
    assert reason == "no_positive_live_profit_to_capture"
    assert tier == ""


def test_late_entry_can_be_managed_as_scalp_even_during_trend_regime():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    decision, _, tier = range_intrabar_reversal_should_exit({
        "profit_mode": TREND_MODE, "side": "BUY",
        "favorable_excursion_pct": 0.30, "current_favorable_pct": 0.12,
        "live_retracement_confirmed": True, "live_liquidity_sweep": True,
        "live_rejection_confirmed": True, "momentum_reversal_confirmed": True,
        "reversal_score": 6.5, "late_entry": True, "entry_quality": "LATE_ENTRY",
    })
    assert decision is True
    assert tier == "0.25%"



def test_stop_risk_warning_alone_never_closes_a_profitable_trend_position():
    from ggp_profit_brain import range_intrabar_reversal_should_exit

    decision, reason, tier = range_intrabar_reversal_should_exit({
        "profit_mode": TREND_MODE, "side": "BUY",
        "entry_quality": "LATE_ENTRY", "late_entry": True,
        "favorable_excursion_pct": 0.80, "current_favorable_pct": 0.55,
        "stop_risk_warning": True,
        "live_retracement_confirmed": False,
        "live_rejection_confirmed": False,
        "live_liquidity_sweep": False,
        "momentum_reversal_confirmed": False,
        "reversal_score": 10.0,
    })
    assert decision is False
    assert reason == "no_live_intrabar_retracement"
    assert tier == ""


def test_early_entry_and_healthy_pullback_preserve_trend_even_with_reversal_noise():
    from ggp_profit_brain import range_intrabar_reversal_should_exit

    for quality in ("EARLY_ENTRY", "HEALTHY_PULLBACK"):
        decision, reason, tier = range_intrabar_reversal_should_exit({
            "profit_mode": TREND_MODE, "side": "SELL",
            "entry_quality": quality, "late_entry": False,
            "favorable_excursion_pct": 0.90, "current_favorable_pct": 0.40,
            "stop_risk_warning": True,
            "live_retracement_confirmed": True,
            "live_rejection_confirmed": True,
            "live_liquidity_sweep": True,
            "momentum_reversal_confirmed": True,
            "reversal_score": 10.0,
        })
        assert decision is False
        assert reason == "trend_entry_quality_protected"
        assert tier == ""


def test_late_entry_trend_exit_requires_rejection_retracement_and_joint_momentum():
    from ggp_profit_brain import range_intrabar_reversal_should_exit

    for side in ("BUY", "SELL"):
        decision, reason, tier = range_intrabar_reversal_should_exit({
            "profit_mode": TREND_MODE, "side": side,
            "entry_quality": "LATE_ENTRY", "late_entry": True,
            "favorable_excursion_pct": 0.60, "current_favorable_pct": 0.22,
            "live_retracement_confirmed": True,
            "live_rejection_confirmed": True,
            "live_liquidity_sweep": False,
            "momentum_reversal_confirmed": True,
            "reversal_score": 7.5,
        })
        assert decision is True
        assert tier == "0.50%"
        assert "late_entry_profit_lock" in reason



def test_entry_quality_protects_early_and_healthy_positions_from_legacy_momentum_exit():
    from ggp_profit_brain import momentum_reversal_should_exit

    signal = {"status": "READY", "reversal_confirmed": True}
    for quality in ("EARLY_ENTRY", "HEALTHY_PULLBACK"):
        assert not momentum_reversal_should_exit(
            STANDARD_MODE, True, signal, 12.0, entry_quality=quality
        )


def test_late_entry_uses_adaptive_confluence_instead_of_legacy_momentum_exit():
    from ggp_profit_brain import momentum_reversal_should_exit

    signal = {"status": "READY", "reversal_confirmed": True}
    assert not momentum_reversal_should_exit(
        STANDARD_MODE, True, signal, 12.0, entry_quality="LATE_ENTRY"
    )


def test_range_scalp_cannot_bypass_its_dedicated_reversal_gate():
    from ggp_profit_brain import momentum_reversal_should_exit

    signal = {"status": "READY", "reversal_confirmed": True}
    assert not momentum_reversal_should_exit(
        RANGE_MODE, True, signal, 1.0, entry_quality="EARLY_ENTRY"
    )



def test_liquidity_sweep_without_actual_adverse_rejection_never_closes():
    from ggp_profit_brain import range_intrabar_reversal_should_exit

    decision, reason, tier = range_intrabar_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "BUY",
        "favorable_excursion_pct": 0.80, "current_favorable_pct": 0.40,
        "live_retracement_confirmed": True,
        "live_liquidity_sweep": True,
        "live_rejection_confirmed": False,
        "momentum_reversal_confirmed": True,
        "reversal_score": 10.0,
    })
    assert decision is False
    assert reason == "no_live_sweep_or_rejection"
    assert tier == ""


def test_range_round_trip_cost_model_counts_both_taker_sides_and_funding():
    from ggp_profit_brain import estimate_range_execution_costs

    result = estimate_range_execution_costs(
        taker_fee_pct=0.05, spread_pct=0.04,
        slippage_pct=0.02, funding_pct=0.01,
    )
    assert result["status"] == "VALID"
    assert result["round_trip_cost_pct"] == 0.17
    assert result["funding_settlements_assumed"] == 1.0


def test_range_round_trip_cost_model_fails_closed_on_missing_or_negative_inputs():
    from ggp_profit_brain import estimate_range_execution_costs

    assert estimate_range_execution_costs(
        taker_fee_pct=0.05, spread_pct=0.04,
        slippage_pct=0.02, funding_pct=None,
    )["status"] == "INCOMPLETE"
    assert estimate_range_execution_costs(
        taker_fee_pct=0.05, spread_pct=-0.01,
        slippage_pct=0.02, funding_pct=0.01,
    )["status"] == "INCOMPLETE"


def test_late_entry_profit_lock_is_symmetric_for_buy_and_sell():
    from ggp_profit_brain import adaptive_profit_lock_plan

    for side, current, stop in (("BUY", 100.20, 95.0), ("SELL", 99.80, 105.0)):
        candidate, reason, floor = adaptive_profit_lock_plan({
            "side": side, "entry": 100.0, "current_price": current,
            "synthetic_sl": stop, "profit_mode": TREND_MODE,
            "adaptive_management": {
                "valid": True, "market_regime": "TRANSITION",
                "entry_quality": "LATE_ENTRY",
                "favorable_excursion_pct": 0.40, "current_favorable_pct": 0.20,
                "stop_risk_warning": True, "retracement_confirmed": True,
                "rejection_confirmed": False, "momentum_reversal_confirmed": False,
                "reversal_confirmed": False, "reversal_score": 2.0,
                "structure_break": False,
            },
        })
        assert candidate > 0
        assert reason == "late_entry_profit_lock"
        assert floor >= 0.05
        assert (100.0 < candidate < current) if side == "BUY" else (current < candidate < 100.0)


def test_healthy_pullback_in_confirmed_trend_does_not_trigger_profit_lock():
    from ggp_profit_brain import adaptive_profit_lock_plan

    candidate, reason, floor = adaptive_profit_lock_plan({
        "side": "BUY", "entry": 100.0, "current_price": 100.40,
        "synthetic_sl": 95.0, "profit_mode": TREND_MODE,
        "adaptive_management": {
            "valid": True, "market_regime": "TREND",
            "entry_quality": "HEALTHY_PULLBACK",
            "favorable_excursion_pct": 1.50, "current_favorable_pct": 0.40,
            "stop_risk_warning": False, "retracement_confirmed": True,
            "rejection_confirmed": False, "momentum_reversal_confirmed": False,
            "reversal_confirmed": False, "reversal_score": 1.0,
            "structure_break": False,
        },
    })
    assert candidate == 0.0
    assert reason == "profit_lock_evidence_not_confirmed"
    assert floor == 0.0


def test_structural_break_can_ratchet_trend_profit_lock_without_forcing_market_close():
    from ggp_profit_brain import adaptive_profit_lock_plan

    candidate, reason, floor = adaptive_profit_lock_plan({
        "side": "SELL", "entry": 100.0, "current_price": 99.60,
        "synthetic_sl": 105.0, "profit_mode": TREND_MODE,
        "adaptive_management": {
            "valid": True, "market_regime": "TREND",
            "entry_quality": "EARLY_ENTRY",
            "favorable_excursion_pct": 1.50, "current_favorable_pct": 0.40,
            "stop_risk_warning": False, "retracement_confirmed": True,
            "rejection_confirmed": False, "momentum_reversal_confirmed": False,
            "reversal_confirmed": False, "reversal_score": 3.0,
            "structure_break": True,
        },
    })
    assert candidate > 0
    assert reason == "trend_reversal_profit_lock"
    assert 0.15 <= floor < 0.40


def test_range_scalp_uses_target_owner_not_adaptive_profit_lock():
    from ggp_profit_brain import adaptive_profit_lock_plan

    candidate, reason, floor = adaptive_profit_lock_plan({
        "side": "BUY", "entry": 100.0, "current_price": 100.50,
        "synthetic_sl": 95.0, "profit_mode": RANGE_MODE,
        "adaptive_management": {
            "valid": True, "market_regime": "RANGE",
            "entry_quality": "LATE_ENTRY",
            "favorable_excursion_pct": 0.50, "current_favorable_pct": 0.50,
            "stop_risk_warning": True, "retracement_confirmed": True,
            "rejection_confirmed": True, "momentum_reversal_confirmed": True,
            "reversal_confirmed": True, "reversal_score": 8.0,
            "structure_break": True,
        },
    })
    assert candidate == 0.0
    assert reason == "profit_lock_not_applicable"
    assert floor == 0.0


def test_multi_factor_closed_regime_is_used_by_the_existing_profit_mode_classifier():
    from ggp_profit_brain import classify_profit_mode

    range_mode, range_reason, range_evidence = classify_profit_mode({
        "side": "BUY", "regime": "UNKNOWN", "adaptive_regime": "RANGE",
        "trade_state": "UNKNOWN", "adx": 26.0, "adx_slope": 1.0,
        "continuation_probability": 0.70, "di_plus": 28.0, "di_minus": 12.0,
        "volume_ratio": 1.0, "momentum_strength": 60.0,
        "structure_broken": False,
    })
    assert range_mode == RANGE_MODE
    assert "closed_candle_multi_factor_range" in range_evidence

    trend_mode, trend_reason, trend_evidence = classify_profit_mode({
        "side": "SELL", "regime": "UNKNOWN", "adaptive_regime": "TREND",
        "trade_state": "UNKNOWN", "adx": 28.0, "adx_slope": 1.0,
        "continuation_probability": 0.70, "di_plus": 10.0, "di_minus": 30.0,
        "volume_ratio": 1.1, "momentum_strength": 65.0,
        "structure_broken": False,
    })
    assert trend_mode == TREND_MODE
    assert "closed_candle_multi_factor_trend" in trend_evidence



def test_entry_management_profile_is_fixed_by_strategy_identity():
    assert classify_entry_management_profile("LIQUIDITY_SWEEP_REVERSAL") == "SCALP"
    assert classify_entry_management_profile("FAILED_AUCTION_REVERSAL") == "SCALP"
    assert classify_entry_management_profile("EXHAUSTION_REVERSAL") == "SCALP"
    assert classify_entry_management_profile("TREND_CONTINUATION_RETEST") == "TREND"
    assert classify_entry_management_profile("ACCEPTANCE_CONTINUATION") == "TREND"
    assert classify_entry_management_profile("INSTITUTIONAL_GOLDEN_CROSS", "EARLY_SCALP") == "SCALP"
    assert classify_entry_management_profile("INSTITUTIONAL_GOLDEN_CROSS", "TREND_RETEST") == "TREND"
    assert classify_entry_management_profile("UNKNOWN_SETUP") == "STANDARD"


def test_entry_management_profile_is_independent_from_dynamic_profit_regime():
    profile = classify_entry_management_profile("LIQUIDITY_SWEEP_REVERSAL")
    assert profile == "SCALP"
    # Dynamic profit regime may change after two confirmed closed candles.
    # It must not rewrite the immutable identity chosen at entry.
    current, pending, count, changed = advance_profit_mode(
        current_mode=STANDARD_MODE, candidate_mode=TREND_MODE,
        previous_candidate="", candidate_count=0,
    )
    assert current == STANDARD_MODE and not changed
    current, pending, count, changed = advance_profit_mode(
        current_mode=current, candidate_mode=TREND_MODE,
        previous_candidate=pending, candidate_count=count,
    )
    assert current == TREND_MODE and changed
    assert profile == "SCALP"

def test_price_only_fallback_triggers_only_improved_buy_synthetic_stop():
    from ggp_profit_brain import price_only_management_decision
    result = price_only_management_decision({
        "side": "BUY", "entry": 100, "current_price": 101.05,
        "native_sl_original_price": 98, "synthetic_sl": 101.10,
        "remaining_qty": 5, "initial_qty": 10,
    })
    assert result["action"] == "FULL_CLOSE"
    assert result["params"]["close_reason"] == "SYNTHETIC_STOP"


def test_price_only_fallback_triggers_only_improved_sell_trailing_stop():
    from ggp_profit_brain import price_only_management_decision
    result = price_only_management_decision({
        "side": "SELL", "entry": 100, "current_price": 98.96,
        "native_sl_original_price": 102, "synthetic_sl": 99.0,
        "trail_stop": 98.95, "trail_active": True,
        "remaining_qty": 4, "initial_qty": 8,
    })
    assert result["action"] == "FULL_CLOSE"
    assert result["params"]["close_reason"] == "TRAILING_STOP"


def test_price_only_fallback_never_duplicates_the_unchanged_native_stop():
    from ggp_profit_brain import price_only_management_decision
    result = price_only_management_decision({
        "side": "BUY", "entry": 100, "current_price": 98,
        "native_sl_original_price": 98, "synthetic_sl": 98,
        "remaining_qty": 5, "initial_qty": 10,
    })
    assert result["action"] == "HOLD"


def test_price_only_fallback_keeps_the_better_of_synthetic_and_trailing_stops():
    from ggp_profit_brain import price_only_management_decision
    result = price_only_management_decision({
        "side": "BUY", "entry": 100, "current_price": 102.0,
        "native_sl_original_price": 98, "synthetic_sl": 101.0,
        "trail_stop": 102.1, "trail_active": True,
        "remaining_qty": 5, "initial_qty": 10,
    })
    assert result["action"] == "FULL_CLOSE"
    assert result["params"]["close_reason"] == "TRAILING_STOP"
    assert result["params"]["protection_price"] == 102.1


def test_price_only_fallback_tp1_reduces_to_half_of_original_quantity():
    from ggp_profit_brain import price_only_management_decision
    result = price_only_management_decision({
        "side": "BUY", "entry": 100, "current_price": 101,
        "remaining_qty": 10, "initial_qty": 10,
        "tp1_price": 101, "tp1_hit": False,
    })
    assert result["action"] == "PARTIAL_CLOSE"
    assert result["params"]["target_remaining_qty"] == 5
    assert result["params"]["ratio"] == 0.5


def test_price_only_fallback_tp1_accounts_for_previously_verified_partial_fill():
    from ggp_profit_brain import price_only_management_decision
    result = price_only_management_decision({
        "side": "SELL", "entry": 100, "current_price": 99,
        "remaining_qty": 7, "initial_qty": 10,
        "tp1_price": 99, "tp1_hit": False,
    })
    assert result["action"] == "PARTIAL_CLOSE"
    assert result["params"]["target_remaining_qty"] == 5
    assert result["params"]["ratio"] == 2 / 7


def test_price_only_fallback_does_not_repeat_tp1_when_half_quantity_already_remains():
    from ggp_profit_brain import price_only_management_decision
    result = price_only_management_decision({
        "side": "BUY", "entry": 100, "current_price": 102,
        "remaining_qty": 5, "initial_qty": 10,
        "tp1_price": 101, "tp1_hit": False,
    })
    assert result["action"] == "HOLD"


def test_price_only_fallback_never_executes_tp2_before_tp1():
    from ggp_profit_brain import price_only_management_decision
    result = price_only_management_decision({
        "side": "BUY", "entry": 100, "current_price": 103,
        "remaining_qty": 10, "initial_qty": 10,
        "tp1_price": 101, "tp2_price": 103, "tp1_hit": False,
    })
    assert result["action"] == "PARTIAL_CLOSE"
    assert result["params"]["close_reason"] == "TP1"


def test_price_only_fallback_closes_verified_runner_at_tp2():
    from ggp_profit_brain import price_only_management_decision
    result = price_only_management_decision({
        "side": "SELL", "entry": 100, "current_price": 97,
        "remaining_qty": 5, "initial_qty": 10, "tp1_hit": True,
        "tp2_price": 97,
    })
    assert result["action"] == "FULL_CLOSE"
    assert result["params"]["close_reason"] == "TP2"


def test_price_only_range_single_exit_requires_fresh_cost_validation():
    from ggp_profit_brain import price_only_management_decision
    ctx = {
        "side": "BUY", "entry": 100, "current_price": 100.5,
        "remaining_qty": 5, "initial_qty": 5,
        "scalp_single_exit_enabled": True, "scalp_target_status": "VALID",
        "scalp_target_price": 100.5, "scalp_target_cost_status": "VALID",
        "scalp_target_cost_updated_at": 1000, "scalp_target_estimated_cost_pct": 0.1,
    }
    result = price_only_management_decision(ctx, now_ts=1001)
    assert result["action"] == "FULL_CLOSE"
    assert result["params"]["close_reason"] == "RANGE_SCALP_TARGET"
    ctx["scalp_target_cost_updated_at"] = 0
    assert price_only_management_decision(ctx, now_ts=1001)["action"] == "HOLD"


def test_price_only_fallback_blocks_unresolved_or_recovery_held_positions():
    from ggp_profit_brain import price_only_management_decision
    base = {
        "side": "BUY", "entry": 100, "current_price": 101.2,
        "native_sl_original_price": 98, "synthetic_sl": 101.1,
        "remaining_qty": 5, "initial_qty": 10,
    }
    for field in ("execution_unresolved", "close_reconciliation_required", "recovery_hold"):
        ctx = dict(base)
        ctx[field] = True
        assert price_only_management_decision(ctx)["action"] == "HOLD"


def test_price_only_fallback_rejects_invalid_price_or_direction():
    from ggp_profit_brain import price_only_management_decision
    assert price_only_management_decision({
        "side": "HOLD", "entry": 100, "current_price": 101,
        "remaining_qty": 5, "initial_qty": 10,
    })["action"] == "HOLD"
    assert price_only_management_decision({
        "side": "BUY", "entry": 100, "current_price": 0,
        "remaining_qty": 5, "initial_qty": 10,
    })["action"] == "HOLD"
