from opposing_zone_entry_guard import evaluate_opposing_zone_guard, apply_opposing_zone_wait, build_location_context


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


def test_location_context_reports_near_support_and_resistance_for_ui():
    support = _zone(low=99.8, high=100.2)
    resistance = _zone("RESISTANCE", low=100.8, high=101.2)
    result = build_location_context(
        100.5, 1.0,
        {"status": "VALID", "supports": [support], "resistances": [resistance]},
    )
    assert result["status"] == "VALID"
    assert result["support"]["type"] == "SUPPORT"
    assert result["resistance"]["type"] == "RESISTANCE"
    assert result["sell_action"] == "WAIT"
    assert result["buy_action"] == "WAIT"


def test_location_context_marks_missing_zone_data_as_unavailable():
    result = build_location_context(100.0, 1.0, {"status": "UNKNOWN"})
    assert result == {"status": "DATA_UNAVAILABLE", "support": None, "resistance": None}
