from opposing_zone_entry_guard import (
    evaluate_opposing_zone_guard,
    apply_opposing_zone_wait,
    build_location_context,
    is_late_entry_location_candidate,
)


def _zone(kind="SUPPORT", **overrides):
    zone = {
        "type": kind, "low": 99.8, "high": 100.2, "status": "CONFIRMED",
        "strength": 7.5, "reaction_atr": 0.8, "touches": 3, "age_bars": 8,
    }
    zone.update(overrides)
    return zone


def test_sell_waits_above_nearby_confirmed_support():
    result = evaluate_opposing_zone_guard(
        "SELL", 100.6, 1.0, {"status": "VALID", "supports": [_zone()], "resistances": []}
    )
    assert result["blocked"] is True
    assert result["status"] == "WAIT"
    assert result["reason"] == "SELL_TOO_CLOSE_TO_CONFIRMED_SUPPORT"


def test_buy_waits_below_nearby_confirmed_resistance():
    resistance = _zone("RESISTANCE", low=100.8, high=101.2)
    result = evaluate_opposing_zone_guard(
        "BUY", 100.4, 1.0, {"status": "VALID", "supports": [], "resistances": [resistance]}
    )
    assert result["blocked"] is True
    assert result["status"] == "WAIT"
    assert result["reason"] == "BUY_TOO_CLOSE_TO_CONFIRMED_RESISTANCE"


def test_sell_is_not_blocked_when_support_is_far_away():
    result = evaluate_opposing_zone_guard(
        "SELL", 102.0, 1.0, {"status": "VALID", "supports": [_zone()], "resistances": []}
    )
    assert result["blocked"] is False
    assert result["status"] == "CLEAR"


def test_weak_or_unconfirmed_support_does_not_block_sell():
    weak = _zone(strength=4.9)
    developing = _zone(status="DEVELOPING")
    result = evaluate_opposing_zone_guard(
        "SELL", 100.5, 1.0,
        {"status": "VALID", "supports": [weak, developing], "resistances": []},
    )
    assert result["blocked"] is False


def test_broken_support_does_not_block_sell():
    broken = _zone(status="BROKEN")
    result = evaluate_opposing_zone_guard(
        "SELL", 100.5, 1.0, {"status": "VALID", "supports": [broken], "resistances": []}
    )
    assert result["blocked"] is False


def test_guard_never_forces_an_opposite_trade():
    result = evaluate_opposing_zone_guard(
        "SELL", 100.5, 1.0, {"status": "VALID", "supports": [_zone()], "resistances": []}
    )
    assert result["blocked"] is True
    assert "opposite_side" not in result
    assert result["side"] == "SELL"


def test_unknown_zone_data_does_not_invent_a_block():
    result = evaluate_opposing_zone_guard("BUY", 100.0, 1.0, {"status": "UNKNOWN"})
    assert result["blocked"] is False
    assert result["status"] == "DATA_UNAVAILABLE"


def test_blocked_entry_ready_becomes_waiting_for_confirmation():
    state, reason = apply_opposing_zone_wait(
        "ENTRY_READY", "original_setup_ready", {"blocked": True, "reason": "SELL_TOO_CLOSE_TO_CONFIRMED_SUPPORT"}
    )
    assert state == "WAITING_FOR_CONFIRMATION"
    assert reason == "SELL_TOO_CLOSE_TO_CONFIRMED_SUPPORT"


def test_location_guard_does_not_change_non_ready_or_clear_decisions():
    assert apply_opposing_zone_wait("WAITING_FOR_RETEST", "existing_wait", {"blocked": True}) == (
        "WAITING_FOR_RETEST", "existing_wait"
    )
    assert apply_opposing_zone_wait("ENTRY_READY", "ready", {"blocked": False}) == (
        "ENTRY_READY", "ready"
    )


def test_location_context_reports_only_the_opposing_zone_for_sell_ui():
    support = _zone(low=99.8, high=100.2)
    resistance = _zone("RESISTANCE", low=100.8, high=101.2)
    result = build_location_context(
        100.5, 1.0,
        {"status": "VALID", "supports": [support], "resistances": [resistance]},
        side="SELL",
    )
    assert result["status"] == "VALID"
    assert result["candidate_side"] == "SELL"
    assert result["support"]["type"] == "SUPPORT"
    assert result["resistance"] is None
    assert result["sell_action"] == "WAIT"
    assert result["buy_action"] == "NOT_APPLICABLE"

    buy_result = build_location_context(
        100.5, 1.0,
        {"status": "VALID", "supports": [support], "resistances": [resistance]},
        side="BUY",
    )
    assert buy_result["status"] == "VALID"
    assert buy_result["candidate_side"] == "BUY"
    assert buy_result["support"] is None
    assert buy_result["resistance"]["type"] == "RESISTANCE"
    assert buy_result["buy_action"] == "WAIT"
    assert buy_result["sell_action"] == "NOT_APPLICABLE"


def test_location_context_marks_missing_zone_data_as_unavailable():
    result = build_location_context(100.0, 1.0, {"status": "UNKNOWN"})
    assert result == {"status": "DATA_UNAVAILABLE", "support": None, "resistance": None}


def test_location_context_is_scoped_to_candidate_side_and_late_zone_only():
    support = _zone(low=99.8, high=100.2)
    resistance = _zone("RESISTANCE", low=100.8, high=101.2)
    zones = {"status": "VALID", "supports": [support], "resistances": [resistance]}

    sell = build_location_context(100.5, 1.0, zones, side="SELL")
    assert sell["status"] == "VALID"
    assert sell["candidate_side"] == "SELL"
    assert sell["support"]["type"] == "SUPPORT"
    assert sell["resistance"] is None

    buy = build_location_context(100.5, 1.0, zones, side="BUY")
    assert buy["status"] == "VALID"
    assert buy["candidate_side"] == "BUY"
    assert buy["support"] is None
    assert buy["resistance"]["type"] == "RESISTANCE"


def test_location_context_is_not_rendered_for_candidates_without_opposing_zone():
    support = _zone(low=99.8, high=100.2)
    result = build_location_context(
        102.0, 1.0, {"status": "VALID", "supports": [support], "resistances": []}, side="SELL"
    )
    assert result["status"] == "NOT_LATE_ENTRY"
    assert result["support"] is None


def test_late_entry_candidate_scope_uses_only_confirmed_opposing_zones():
    support = _zone(low=99.8, high=100.2)
    zones = {"status": "VALID", "supports": [support], "resistances": []}
    assert is_late_entry_location_candidate("SELL", 100.5, 1.0, zones)
    assert not is_late_entry_location_candidate("BUY", 100.5, 1.0, zones)
    assert not is_late_entry_location_candidate("SELL", 102.0, 1.0, zones)


def test_invalid_location_data_is_distinct_from_non_late_entry():
    unavailable = build_location_context(100.0, 1.0, {"status": "UNKNOWN"}, side="SELL")
    ordinary = build_location_context(102.0, 1.0, {
        "status": "VALID", "supports": [_zone()], "resistances": []
    }, side="SELL")
    assert unavailable["status"] == "DATA_UNAVAILABLE"
    assert ordinary["status"] == "NOT_LATE_ENTRY"


def test_flipped_support_still_blocks_sell_until_reclaimed():
    flipped_support = _zone(
        "SUPPORT", status="FLIPPED_CONFIRMED",
        original_type="RESISTANCE", flip_from="RESISTANCE", flip_to="SUPPORT",
    )
    result = evaluate_opposing_zone_guard(
        "SELL", 100.5, 1.0,
        {"status": "VALID", "supports": [flipped_support], "resistances": []},
    )
    assert result["blocked"] is True
    assert result["zone_type"] == "SUPPORT"


def test_flipped_resistance_still_blocks_buy_until_reclaimed():
    flipped_resistance = _zone(
        "RESISTANCE", low=100.8, high=101.2,
        status="FLIPPED_CONFIRMED", original_type="SUPPORT",
        flip_from="SUPPORT", flip_to="RESISTANCE",
    )
    result = evaluate_opposing_zone_guard(
        "BUY", 100.4, 1.0,
        {"status": "VALID", "supports": [], "resistances": [flipped_resistance]},
    )
    assert result["blocked"] is True
    assert result["zone_type"] == "RESISTANCE"

def test_guard_ignores_consumed_or_damaged_zone_even_when_historically_strong():
    consumed = _zone(
        strength=86.0, tradeability="CONSUMED_OR_DAMAGED",
        interaction_tests=6, failed_holds=2,
    )
    result = evaluate_opposing_zone_guard(
        "SELL", 100.5, 1.0,
        {"status": "VALID", "supports": [consumed], "resistances": []},
    )
    assert result["blocked"] is False
    assert result["status"] == "CLEAR"


def test_guard_ignores_low_quality_and_observe_only_zones():
    weak = _zone(strength=42.0, tradeability="LOW_QUALITY")
    developing = _zone(tradeability="OBSERVE_ONLY")
    result = evaluate_opposing_zone_guard(
        "SELL", 100.5, 1.0,
        {"status": "VALID", "supports": [weak, developing], "resistances": []},
    )
    assert result["blocked"] is False


def test_guard_reports_quality_metrics_for_tradeable_zone():
    valid = _zone(
        strength=78.0, tradeability="HIGH_QUALITY",
        defense_ratio=0.9, deepest_penetration_atr=0.06,
        interaction_tests=2, defended_tests=2,
    )
    result = evaluate_opposing_zone_guard(
        "SELL", 100.5, 1.0,
        {"status": "VALID", "supports": [valid], "resistances": []},
    )
    assert result["blocked"] is True
    assert result["strength"] == 78.0
    assert result["tradeability"] == "HIGH_QUALITY"
