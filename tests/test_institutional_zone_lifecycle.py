from institutional_zone_lifecycle import (
    build_entry_zone_identity,
    evaluate_zone_reversal_evidence,
    same_zone_identity,
)


def _accepted_cross():
    return {
        "status": "ACCEPT",
        "side": "BUY",
        "cross_timestamp": 1_800_000_000_000,
        "zone": {
            "zone_id": "zone:immutable-123",
            "kind": "ORDER_BLOCK",
            "direction": "BULLISH",
            "low": 100.0,
            "high": 101.0,
            "quality_score": 82.5,
            "approval": "APPROVED",
            "created_timestamp": 1_799_999_000_000,
            "available_timestamp": 1_799_999_000_000,
            "liquidity_sweep_confirmed": True,
            "prior_rejection_confirmed": True,
        },
    }


def _confirmed_reversal(identity):
    return evaluate_zone_reversal_evidence(
        {
            "entry_zone_id": identity["zone_id"],
            "entry_zone_low": identity["low"],
            "entry_zone_high": identity["high"],
            "zone_event": "FAILED_BREAKOUT",
            "zone_event_confirmed": True,
            "zone_event_fresh": True,
            "zone_event_confidence": 0.82,
            "failed_breakout_streak": 2,
            "zone_side": "BUY",
        },
        identity,
        "BUY",
        "bearish_shift",
        {"status": "READY", "reversal_confirmed": True},
    )


def test_approved_cross_zone_identity_is_captured_once_with_provenance():
    identity = build_entry_zone_identity(
        _accepted_cross(), "EARLY_CROSS_CONTINUATION", "entry-event-1", 1_800_000_090.0
    )
    assert identity is not None
    assert identity["zone_id"] == "zone:immutable-123"
    assert identity["low"] == 100.0 and identity["high"] == 101.0
    assert identity["quality_score"] == 82.5
    assert identity["approval"] == "APPROVED"
    assert identity["entry_event_id"] == "entry-event-1"
    assert identity["cross_timestamp"] == 1_800_000_000_000
    assert identity["entry_timestamp"] == 1_800_000_090.0
    assert identity["liquidity_sweep_confirmed"] is True
    assert identity["prior_rejection_confirmed"] is True


def test_zone_identity_matches_original_bounds_and_rejects_replacement_zone():
    identity = build_entry_zone_identity(
        _accepted_cross(), "EARLY_CROSS_CONTINUATION", "entry-event-1"
    )
    assert same_zone_identity(identity, "zone:immutable-123", 100.0, 101.0)
    assert not same_zone_identity(identity, "zone:different", 100.0, 101.0)
    assert not same_zone_identity(identity, "zone:immutable-123", 100.2, 101.2)
    # Re-reading/relabeling market zones cannot mutate the stored entry identity.
    assert identity["zone_id"] == "zone:immutable-123"
    assert identity["low"] == 100.0 and identity["high"] == 101.0


def test_zone_identity_survives_trade_journal_snapshot(monkeypatch):
    import ggpbot

    identity = build_entry_zone_identity(
        _accepted_cross(), "EARLY_CROSS_CONTINUATION", "entry-event-1", 1_800_000_090.0
    )
    monkeypatch.setitem(ggpbot.STATE, "entry_zone_identity", identity)
    monkeypatch.setitem(ggpbot.STATE, "entry_zone_id", identity["zone_id"])
    snapshot = ggpbot._journal_snapshot_state()
    assert snapshot["entry_zone_identity"] == identity
    assert snapshot["entry_zone_id"] == "zone:immutable-123"


def test_zone_reversal_requires_same_zone_failed_breakout_structure_and_momentum():
    identity = build_entry_zone_identity(
        _accepted_cross(), "EARLY_CROSS_CONTINUATION", "entry-event-1"
    )
    proof = _confirmed_reversal(identity)
    assert proof["confirmed"] is True
    assert proof["classification"] == "ZONE_REVERSAL_CONFIRMED"


def test_unconfirmed_sweep_or_single_evidence_does_not_confirm_zone_reversal():
    identity = build_entry_zone_identity(
        _accepted_cross(), "EARLY_CROSS_CONTINUATION", "entry-event-1"
    )
    base = {
        "entry_zone_id": identity["zone_id"],
        "entry_zone_low": identity["low"],
        "entry_zone_high": identity["high"],
        "zone_event": "WICK_SWEEP",
        "zone_event_confirmed": True,
        "zone_event_fresh": True,
        "zone_event_confidence": 0.62,
        "failed_breakout_streak": 0,
        "zone_side": "BUY",
    }
    proof = evaluate_zone_reversal_evidence(
        base, identity, "BUY", "bearish_shift",
        {"status": "READY", "reversal_confirmed": True},
    )
    assert proof["confirmed"] is False
    proof = evaluate_zone_reversal_evidence(
        {**base, "zone_event": "FAILED_BREAKOUT", "zone_event_confidence": 0.82,
         "failed_breakout_streak": 2},
        identity, "BUY", "unknown", {"status": "READY", "reversal_confirmed": False},
    )
    assert proof["confirmed"] is False


def test_board_routes_confirmed_entry_zone_reversal_to_existing_verified_close_policy():
    from ggpbot import TradeManagementBoard, TradeDecisionType

    identity = build_entry_zone_identity(
        _accepted_cross(), "EARLY_CROSS_CONTINUATION", "entry-event-1"
    )
    mi = {
        "entry_zone_id": identity["zone_id"],
        "entry_zone_low": identity["low"],
        "entry_zone_high": identity["high"],
        "zone_event": "FAILED_BREAKOUT",
        "zone_event_confirmed": True,
        "zone_event_fresh": True,
        "zone_event_confidence": 0.82,
        "failed_breakout_streak": 2,
        "zone_side": "BUY",
    }
    decision = TradeManagementBoard().evaluate({
        "side": "BUY", "entry": 100.5, "current_price": 101.0,
        "remaining_qty": 1.0, "initial_qty": 1.0, "roe": 3.5,
        "profit_mode": "TREND_RIDE", "execution_unresolved": False,
        "close_reconciliation_required": False, "recovery_hold": False,
        "zone_protection_confirmed": True,
        "entry_zone_identity": identity,
        "last_structural_shift": "bearish_shift",
        "strategy_momentum": {"status": "READY", "reversal_confirmed": True},
        "market_intelligence": mi,
    })
    assert decision.action == TradeDecisionType.THESIS_FAILURE_EXIT
    assert decision.params["close_reason"] == "ENTRY_ZONE_REVERSAL_CONFIRMED"


def test_board_does_not_exit_on_unconfirmed_single_wick_evidence():
    from ggpbot import TradeManagementBoard, TradeDecisionType

    identity = build_entry_zone_identity(
        _accepted_cross(), "EARLY_CROSS_CONTINUATION", "entry-event-1"
    )
    decision = TradeManagementBoard().evaluate({
        "side": "BUY", "entry": 100.5, "current_price": 101.0,
        "remaining_qty": 1.0, "initial_qty": 1.0, "roe": 3.5,
        "profit_mode": "TREND_RIDE", "execution_unresolved": False,
        "close_reconciliation_required": False, "recovery_hold": False,
        "zone_protection_confirmed": False,
        "entry_zone_identity": identity,
        "last_structural_shift": "bearish_shift",
        "strategy_momentum": {"status": "READY", "reversal_confirmed": True},
        "market_intelligence": {
            "entry_zone_id": identity["zone_id"],
            "entry_zone_low": identity["low"],
            "entry_zone_high": identity["high"],
            "zone_event": "WICK_SWEEP", "zone_event_confirmed": True,
            "zone_event_fresh": True, "zone_event_confidence": 0.62,
            "failed_breakout_streak": 0, "zone_side": "BUY",
        },
    })
    assert decision.action != TradeDecisionType.THESIS_FAILURE_EXIT
    assert decision.action != TradeDecisionType.FULL_CLOSE
