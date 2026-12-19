from ggp_trade_risk_advisor import TradeRiskAdvisor, assess_entry


def candle(ts, o, h, l, c):
    return {"timestamp": ts, "open": o, "high": h, "low": l, "close": c}


def test_entry_strength_classifies_confirmed_and_weak_zones():
    strong = {"status": "CONFIRMED", "strength": 7, "touches": 3}
    weak = {"status": "DEVELOPING", "strength": 3, "touches": 1}
    result = assess_entry({"entry_zone": strong, "opposing_zone": weak, "entry_quality": 0.9,
                           "momentum": {"macd_aligned": True, "tsi_aligned": True,
                                        "volume_confirmed": True, "rejection_confirmed": False,
                                        "liquidity_supportive": True}})
    assert result["entry_zone_strength"] == "STRONG"
    assert result["opposing_zone_strength"] == "WEAK"
    assert result["risk"] == "LOW"


def test_entry_order_block_uses_validated_strength_and_marks_unvalidated_as_weak():
    valid = {"type": "ORDER_BLOCK", "status": "VALID", "valid": True,
             "strength": 6.0, "validation": {"valid": True}}
    invalid = {"type": "ORDER_BLOCK", "status": "INVALID", "valid": False,
               "strength": 8.0, "validation": {"valid": False}}
    result = assess_entry({"entry_order_block": valid, "opposing_zone": invalid})
    assert result["entry_order_block_strength"] == "STRONG"
    assert result["opposing_zone_strength"] == "WEAK"
    assert result["risk"] == "MEDIUM"


def test_missing_entry_evidence_is_unknown():
    assert assess_entry({})["risk"] == "UNKNOWN"


def test_first_rejection_or_strong_opposing_zone_is_caution():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-1", {"side": "BUY", "opposing_zone":
                                     {"status": "CONFIRMED", "strength": 7, "touches": 2,
                                      "low": 99, "high": 101}})
    result = advisor.monitor("trade-1", [candle(100, 101, 103, 99, 100)],
                             roe_pct=1, momentum={"volume_ratio": 1.0})
    assert result["warning_level"] == 1
    assert result["warning_transition"] == "RAISED"


def test_repeated_rejection_plus_weakness_escalates_and_positive_pnl_recommends_protection():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-2", {"side": "BUY", "opposing_zone":
                                     {"status": "CONFIRMED", "strength": 8, "touches": 3,
                                      "low": 98, "high": 100}})
    advisor.monitor("trade-2", [candle(100, 101, 102, 100, 101)], momentum={})
    result = advisor.monitor("trade-2", [
        candle(100, 101, 102, 100, 101),
        candle(200, 102, 104, 99, 100),
        candle(300, 101, 103, 98, 99),
    ], roe_pct=0.8, momentum={"momentum_directional_score": -1, "volume_ratio": 0.7})
    assert result["warning_level"] == 2
    assert result["recommendation"] == "PROTECT_OR_REASSESS"


def test_accepted_breakout_clears_prior_warning_instead_of_blocking_trade():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-3", {"side": "BUY", "opposing_zone":
                                     {"status": "CONFIRMED", "strength": 8, "touches": 4,
                                      "low": 99, "high": 101}})
    advisor.monitor("trade-3", [candle(100, 101, 103, 99, 100)], momentum={})
    result = advisor.monitor("trade-3", [candle(200, 101, 106, 100, 105)],
                             momentum={"breakout_accepted": True})
    assert result["warning_level"] == 0
    assert result["warning_transition"] == "CLEARED"
    assert result["breakout_accepted"] is True


def test_strong_but_distant_opposing_zone_does_not_raise_warning():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-far", {"side": "BUY", "opposing_zone":
                                       {"status": "CONFIRMED", "strength": 8, "touches": 4,
                                        "low": 109, "high": 111}})
    result = advisor.monitor("trade-far", [candle(100, 101, 102, 100, 101)],
                             momentum={}, atr=1)
    assert result["warning_level"] == 0
    assert result["opposing_zone_nearby"] is False


def test_accepted_breakout_clears_high_warning_gradually():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-gradual", {"side": "BUY", "opposing_zone":
                                          {"status": "CONFIRMED", "strength": 8, "touches": 3,
                                           "low": 98, "high": 100}})
    result = advisor.monitor("trade-gradual", [
        candle(100, 101, 102, 100, 101),
        candle(200, 102, 104, 99, 100),
        candle(300, 101, 103, 98, 99),
    ], momentum={"momentum_directional_score": -1})
    assert result["warning_level"] == 2
    first_acceptance = advisor.monitor("trade-gradual", [candle(400, 100, 106, 99, 105)],
                                        momentum={"breakout_accepted": True})
    assert first_acceptance["warning_level"] == 1
    second_acceptance = advisor.monitor("trade-gradual", [candle(500, 105, 107, 104, 106)],
                                         momentum={"breakout_accepted": True})
    assert second_acceptance["warning_level"] == 0


def test_duplicate_candle_does_not_repeat_warning():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-4", {"side": "BUY"})
    row = candle(100, 101, 103, 99, 100)
    advisor.monitor("trade-4", [row], momentum={})
    duplicate = advisor.monitor("trade-4", [row], momentum={})
    assert duplicate["status"] == "DUPLICATE"
    assert duplicate["reasons"] == ["candle_already_processed"]


def test_unknown_for_missing_invalid_and_stale_closed_data():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-5", {"side": "BUY"})
    assert advisor.monitor("trade-5", [], momentum={})["status"] == "UNKNOWN"
    bad = advisor.monitor("trade-5", [candle(100, 5, 4, 3, 4)], momentum={})
    assert bad["status"] == "UNKNOWN"
    stale = advisor.monitor("trade-5", [candle(100, 101, 102, 100, 101)],
                            now=10000, timeframe_seconds=60, momentum={})
    assert stale["status"] == "UNKNOWN"


def test_state_is_isolated_by_trade_id():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("long", {"side": "BUY"})
    advisor.start_trade("short", {"side": "SELL"})
    long_result = advisor.monitor("long", [candle(100, 101, 103, 99, 100)], momentum={})
    short_result = advisor.monitor("short", [candle(100, 101, 103, 99, 100)], momentum={})
    assert long_result["trade_id"] == "long"
    assert short_result["trade_id"] == "short"
    assert advisor.monitor("unregistered", [], momentum={})["status"] == "UNKNOWN"


def test_no_trade_action_or_execution_api_is_provided():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-6", {"side": "BUY"})
    result = advisor.monitor("trade-6", [candle(100, 101, 102, 100, 101)], momentum={})
    assert "action" not in result
    assert "order" not in result
    assert "execute" not in dir(advisor)


def test_repeated_rejections_away_from_opposing_zone_do_not_escalate_to_high():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-away", {"side": "BUY", "opposing_zone":
                                       {"status": "CONFIRMED", "strength": 8, "touches": 3,
                                        "low": 109, "high": 111}})
    result = advisor.monitor("trade-away", [
        candle(100, 101, 102, 100, 101),
        candle(200, 102, 104, 99, 100),
        candle(300, 101, 103, 98, 99),
    ], momentum={"momentum_directional_score": -1, "volume_ratio": 0.7}, atr=1)
    assert result["warning_level"] == 0
    assert result["recommendation"] == "NONE"


def test_single_rejection_far_from_opposing_zone_does_not_raise_caution():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("trade-far-rejection", {"side": "BUY", "opposing_zone":
                                                {"status": "CONFIRMED", "strength": 8, "touches": 3,
                                                 "low": 109, "high": 111}})
    result = advisor.monitor("trade-far-rejection", [candle(100, 102, 104, 99, 100)],
                             momentum={}, atr=1)
    assert result["warning_level"] == 0
    assert result["recommendation"] == "NONE"


def test_stop_risk_unknown_when_actual_stop_or_atr_is_missing():
    from ggp_trade_risk_advisor import assess_stop_risk
    result = assess_stop_risk({"side": "BUY", "entry_price": 100})
    assert result["status"] == "UNKNOWN"
    assert result["stop_risk"] == "UNKNOWN"


def test_buy_stop_risk_classifies_tight_and_well_spaced_stops():
    from ggp_trade_risk_advisor import assess_stop_risk
    tight = assess_stop_risk({"side": "BUY", "entry_price": 100,
                              "native_sl_original_price": 99.7, "atr_at_entry": 1})
    healthy = assess_stop_risk({"side": "BUY", "entry_price": 100,
                                "native_sl_original_price": 98.5, "atr_at_entry": 1})
    assert tight["stop_risk"] == "HIGH"
    assert abs(tight["distance_atr"] - 0.3) < 1e-8
    assert healthy["stop_risk"] == "LOW"
    assert abs(healthy["distance_pct"] - 1.5) < 1e-8


def test_sell_stop_risk_is_directionally_mirrored():
    from ggp_trade_risk_advisor import assess_stop_risk
    result = assess_stop_risk({"side": "SELL", "entry_price": 100,
                               "native_sl_original_price": 100.75, "atr_at_entry": 1})
    assert result["stop_risk"] == "MEDIUM"
    assert abs(result["distance_atr"] - 0.75) < 1e-8


def test_stop_on_wrong_side_is_high_risk():
    from ggp_trade_risk_advisor import assess_stop_risk
    result = assess_stop_risk({"side": "BUY", "entry_price": 100,
                               "native_sl_original_price": 101, "atr_at_entry": 1})
    assert result["stop_risk"] == "HIGH"
    assert "stop_not_on_protective_side_of_entry" in result["reasons"]


def test_monitor_exposes_stop_risk_without_execution_actions():
    advisor = TradeRiskAdvisor()
    advisor.start_trade("stop-risk-trade", {"side": "BUY", "entry_price": 100,
                       "native_sl_original_price": 99.5, "atr_at_entry": 1})
    result = advisor.monitor("stop-risk-trade", [candle(100, 100, 101, 99.8, 100.5)], momentum={})
    assert result["stop_risk"] == "MEDIUM"
    assert result["stop_risk_details"]["stop_price"] == 99.5
    assert "action" not in result and "order" not in result



def test_stop_exposure_is_separate_from_stop_noise_risk():
    from ggp_trade_risk_advisor import assess_stop_risk
    result = assess_stop_risk({
        "side": "BUY", "entry_price": 100.0, "stop_loss_price": 96.0,
        "atr_at_entry": 1.0,
    })
    assert result["stop_exposure_risk"] == "HIGH"
    assert result["stop_noise_risk"] == "LOW"
    assert result["distance_pct"] == 4.0


def test_indicator_evidence_requires_sufficient_closed_candle_history():
    from ggp_trade_risk_advisor import _indicator_evidence
    result = _indicator_evidence(
        [candle(i * 900, 100, 101, 99, 100 + i * 0.1) for i in range(10)],
        "BUY", 1.0,
    )
    assert result["status"] == "UNKNOWN"
    assert "indicator_history_insufficient" in result["reasons"]


def test_indicator_evidence_reports_ema9_macd_and_tsi():
    from ggp_trade_risk_advisor import _indicator_evidence
    rows = []
    price = 100.0
    for i in range(80):
        price += 0.35 if i < 65 else -0.8
        rows.append(candle(i * 900, price - 0.1, price + 0.2, price - 0.3, price))
    result = _indicator_evidence(rows, "BUY", 1.0)
    assert result["status"] == "ASSESSED"
    assert result["ema9_state"] in {"EMA9_HOLD", "EMA9_TEST_OR_SINGLE_CLOSE", "EMA9_BREAKDOWN"}
    assert "macd_opposed" in result
    assert "tsi_opposed" in result
    assert "structure_break" in result



def test_wide_stop_early_exit_requires_ema9_macd_tsi_and_structure_break():
    from ggp_trade_risk_advisor import early_loss_protection_action
    advice = {
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": True,
            "macd_opposed": True,
            "tsi_opposed": True,
            "closed_structure_break": True,
        },
    }
    action, reason = early_loss_protection_action("BUY", -3.0, advice)
    assert action == "EXIT"
    assert reason == "wide_stop_ema9_macd_tsi_and_structure_break"


def test_ema9_and_momentum_weakness_without_structure_break_is_only_a_pullback_warning():
    from ggp_trade_risk_advisor import early_loss_protection_action
    advice = {
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": True,
            "macd_opposed": True,
            "tsi_opposed": True,
            "closed_structure_break": False,
        },
    }
    assert early_loss_protection_action("BUY", -2.0, advice)[0] == "HOLD"


def test_single_ema9_close_or_healthy_pullback_does_not_trigger_early_exit():
    from ggp_trade_risk_advisor import early_loss_protection_action
    advice = {
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": False,
            "macd_opposed": False,
            "tsi_opposed": False,
            "closed_structure_break": False,
        },
    }
    assert early_loss_protection_action("BUY", -1.5, advice)[0] == "HOLD"


def test_early_loss_exit_never_exits_positive_trade_but_remains_active_during_deep_loss():
    from ggp_trade_risk_advisor import early_loss_protection_action
    advice = {
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": True,
            "macd_opposed": True,
            "tsi_opposed": True,
            "closed_structure_break": True,
        },
    }
    assert early_loss_protection_action("BUY", -9.0, advice)[0] == "EXIT"
    assert early_loss_protection_action("BUY", 0.5, advice)[0] == "HOLD"


def test_early_loss_exit_is_disabled_when_stop_geometry_is_unknown():
    from ggp_trade_risk_advisor import early_loss_protection_action
    advice = {
        "stop_risk_details": {"stop_exposure_risk": "UNKNOWN"},
        "indicator_evidence": {
            "ema9_two_close_break": True, "macd_opposed": True,
            "tsi_opposed": True, "closed_structure_break": True,
        },
    }
    assert early_loss_protection_action("BUY", -2.0, advice)[0] == "HOLD"


def test_sell_side_early_loss_protection_is_direction_independent():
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
    assert early_loss_protection_action("SELL", -2.0, advice)[0] == "EXIT"



def test_wide_stop_early_exit_can_trigger_before_macd_tsi_signal_cross():
    from ggp_trade_risk_advisor import early_loss_protection_action

    advice = {
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": True,
            "macd_opposed": False,
            "tsi_opposed": False,
            "macd_line_aligned": True,
            "tsi_line_aligned": True,
            "macd_pre_cross_fading": True,
            "tsi_pre_cross_fading": True,
            "closed_structure_break": True,
        },
    }
    action, reason = early_loss_protection_action("BUY", -2.0, advice)
    assert action == "EXIT"
    assert reason == "wide_stop_pre_cross_macd_tsi_weakening_and_structure_break"


def test_pre_cross_exit_requires_both_macd_and_tsi_weakening():
    from ggp_trade_risk_advisor import early_loss_protection_action

    advice = {
        "stop_risk_details": {"stop_exposure_risk": "HIGH"},
        "indicator_evidence": {
            "ema9_two_close_break": True,
            "macd_opposed": False,
            "tsi_opposed": False,
            "macd_pre_cross_fading": True,
            "tsi_pre_cross_fading": False,
            "closed_structure_break": True,
        },
    }
    action, _ = early_loss_protection_action("BUY", -2.0, advice)
    assert action == "HOLD"
