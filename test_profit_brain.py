
def test_intrabar_range_capture_closes_buy_on_live_rejection_after_each_mfe_tier():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    for mfe, expected in ((0.25, "0.25%"), (0.50, "0.50%"), (1.00, "1.00%")):
        decision, reason, tier = range_intrabar_reversal_should_exit({
            "profit_mode": RANGE_MODE, "side": "BUY",
            "favorable_excursion_pct": mfe, "current_favorable_pct": 0.10,
            "live_retracement_confirmed": True, "live_liquidity_sweep": True,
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


def test_intrabar_range_capture_supports_two_percent_capture_tier():
    from ggp_profit_brain import range_intrabar_reversal_should_exit
    decision, _, tier = range_intrabar_reversal_should_exit({
        "profit_mode": RANGE_MODE, "side": "BUY",
        "favorable_excursion_pct": 2.1, "current_favorable_pct": 1.4,
        "live_retracement_confirmed": True, "live_liquidity_sweep": True,
        "reversal_score": 8.0,
    })
    assert decision is True
    assert tier == "2.00%"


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
        "reversal_score": 6.5, "late_entry": True,
    })
    assert decision is True
    assert tier == "0.25%"


