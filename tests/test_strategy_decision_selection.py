from roro_institutional import DecisionState, InstitutionalDecision, UnifiedEntryAuthority
from ggp_institutional_bridge import _select_best_waiting_decision


def _decision(setup, state, score, reason):
    return InstitutionalDecision(
        state=state,
        setup_type=setup,
        side="BUY",
        reason=reason,
        event_id=f"{setup}:{reason}",
        score=score,
    )


def test_reversal_wait_diagnostic_is_not_masked_by_pending_golden_cross():
    reversal = _decision(
        "FAILED_AUCTION_REVERSAL",
        DecisionState.WAITING_FOR_CONFIRMATION.value,
        62,
        "waiting_for_post_sweep_structure",
    )
    continuation = _decision(
        "TREND_CONTINUATION_RETEST",
        DecisionState.REJECTED.value,
        0,
        "trend_regime_not_aligned",
    )
    golden_cross = _decision(
        "INSTITUTIONAL_GOLDEN_CROSS",
        DecisionState.WAITING_FOR_RETEST.value,
        95,
        "NO_CAUSAL_QUALIFIED_INSTITUTIONAL_ZONE",
    )

    selected = _select_best_waiting_decision((reversal, continuation, golden_cross))

    assert selected is reversal


def test_continuation_can_be_selected_independently_of_golden_cross_wait():
    reversal = _decision(
        "FAILED_AUCTION_REVERSAL",
        DecisionState.REJECTED.value,
        0,
        "valid_sweep_or_failed_auction_not_confirmed",
    )
    continuation = _decision(
        "TREND_CONTINUATION_RETEST",
        DecisionState.WAITING_FOR_CONFIRMATION.value,
        70,
        "waiting_for_post_retest_trigger",
    )
    golden_cross = _decision(
        "INSTITUTIONAL_GOLDEN_CROSS",
        DecisionState.WAITING_FOR_CONFIRMATION.value,
        40,
        "WAITING_FOR_EMA50_EMA100_CROSS",
    )

    selected = _select_best_waiting_decision((reversal, continuation, golden_cross))

    assert selected is continuation


def test_entry_ready_strategy_wins_over_any_other_strategy_wait():
    reversal = _decision(
        "FAILED_AUCTION_REVERSAL",
        DecisionState.ENTRY_READY.value,
        78,
        "reversal_sequence_confirmed",
    )
    continuation = _decision(
        "TREND_CONTINUATION_RETEST",
        DecisionState.WAITING_FOR_RETEST.value,
        95,
        "waiting_for_pullback_or_retest",
    )
    golden_cross = _decision(
        "INSTITUTIONAL_GOLDEN_CROSS",
        DecisionState.WAITING_FOR_CONFIRMATION.value,
        99,
        "WAITING_FOR_EMA50_EMA100_CROSS",
    )

    selected = _select_best_waiting_decision((reversal, continuation, golden_cross))

    assert selected is reversal



def test_consumed_event_from_one_strategy_does_not_block_fresh_ready_strategy():
    authority = UnifiedEntryAuthority()
    assert authority.consume("already-traded-event")
    duplicate_reversal = InstitutionalDecision(
        state=DecisionState.ENTRY_READY.value,
        setup_type="FAILED_AUCTION_REVERSAL",
        side="BUY",
        reason="reversal_ready_but_event_consumed",
        event_id="already-traded-event",
        score=99,
    )
    fresh_continuation = InstitutionalDecision(
        state=DecisionState.ENTRY_READY.value,
        setup_type="TREND_CONTINUATION_RETEST",
        side="BUY",
        reason="fresh_continuation_event",
        event_id="fresh-continuation-event",
        score=72,
    )

    selected = authority.decide(duplicate_reversal, fresh_continuation)

    assert selected is fresh_continuation


def test_duplicate_ready_event_does_not_hide_other_strategy_wait_state():
    authority = UnifiedEntryAuthority()
    assert authority.consume("already-traded-event")
    duplicate_cross = InstitutionalDecision(
        state=DecisionState.ENTRY_READY.value,
        setup_type="INSTITUTIONAL_GOLDEN_CROSS",
        side="BUY",
        reason="cross_event_consumed",
        event_id="already-traded-event",
        score=99,
    )
    continuation_wait = InstitutionalDecision(
        state=DecisionState.WAITING_FOR_RETEST.value,
        setup_type="TREND_CONTINUATION_RETEST",
        side="BUY",
        reason="waiting_for_pullback_or_retest",
        event_id="continuation-event",
        score=60,
    )

    selected = authority.decide(duplicate_cross, continuation_wait)

    assert selected is continuation_wait


def test_single_duplicate_ready_event_still_fails_closed():
    authority = UnifiedEntryAuthority()
    assert authority.consume("already-traded-event")
    duplicate = InstitutionalDecision(
        state=DecisionState.ENTRY_READY.value,
        setup_type="INSTITUTIONAL_GOLDEN_CROSS",
        side="BUY",
        reason="already-traded-event",
        event_id="already-traded-event",
        score=90,
    )

    selected = authority.decide(
        duplicate,
        _decision("TREND_CONTINUATION_RETEST", DecisionState.REJECTED.value, 0, "no_setup"),
    )

    assert selected.state == DecisionState.REJECTED.value
    assert selected.reason == "duplicate_event"
