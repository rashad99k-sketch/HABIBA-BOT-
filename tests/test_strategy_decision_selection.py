from roro_institutional import DecisionState, InstitutionalDecision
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
