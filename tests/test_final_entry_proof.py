import pandas as pd

from ggpbot import _final_entry_proof


LATEST = 1_800_000_000_000
CROSS_TS = LATEST - 1_800_000
BOS_TS = LATEST - 900_000
ZONE_TS = BOS_TS
FRAME = pd.DataFrame({"timestamp": [CROSS_TS, BOS_TS, LATEST]})


def _context(side="BUY"):
    direction = "BULLISH" if side == "BUY" else "BEARISH"
    zone_id = "ob:cross-identity-1"
    cross_id = f"{side}:EMA9_SESSION_VWAP:{CROSS_TS}:RETEST:{LATEST}:TRIGGER:{LATEST}:ZONE:{zone_id}"
    zone = {
        "zone_id": zone_id, "kind": "ORDER_BLOCK", "direction": direction,
        "low": 99.5 if side == "BUY" else 100.0,
        "high": 100.5, "quality_score": 75.0, "approval": "APPROVED",
        "available_timestamp": ZONE_TS,
    }
    early = {
        "status": "ACCEPT", "reason": "EARLY_INSTITUTIONAL_CROSS_CONFIRMED",
        "side": side, "cross_event_id": cross_id,
        "cross_timestamp": CROSS_TS, "retest_timestamp": LATEST,
        "trigger_timestamp": LATEST, "cross_age_bars": 2, "retest_confirmed": True,
        "momentum_path_confirmed": True, "ema9": 100.0,
        "session_vwap": 100.1, "zone": zone,
    }
    gate = {
        "allowed": True, "status": "ACCEPT", "cross_event_id": cross_id,
        "cross_timestamp": CROSS_TS, "retest_timestamp": LATEST,
        "trigger_timestamp": LATEST, "zone_id": zone_id, "zone_timestamp": ZONE_TS,
        "structure_timestamp": BOS_TS, "structure_retest_timestamp": LATEST,
        "structure_zone_kind": "ORDER_BLOCK",
        "structure_event": "BULLISH_BOS" if side == "BUY" else "BEARISH_BOS",
        "max_zone_distance_atr": 0.12, "max_cross_distance_atr": 0.20,
        "selected_anchor": "INSTITUTIONAL_ZONE",
    }
    return {
        "setup_type": "EARLY_CROSS_CONTINUATION",
        "event_id": f"trade-event-{side.lower()}",
        "side": side, "cross_event_id": cross_id,
        "early_cross": early, "zone_retest_gate": gate,
        "evidence": [f"cross_event_id:{cross_id}", f"retest_confirmed:{LATEST}"],
        "closed_candle_frame": FRAME, "timeframe_ms": 900_000,
        "final_entry_proof_required": True,
    }


def test_final_proof_accepts_fresh_cross_and_related_retest_for_both_sides():
    for side in ("BUY", "SELL"):
        ok, reason = _final_entry_proof(
            _context(side), side, execution_price=100.2, atr_value=1.0
        )
        assert ok, reason


def test_final_proof_accepts_zone_formed_after_cross_before_retest():
    context = _context()
    context["early_cross"]["zone"]["available_timestamp"] = BOS_TS
    context["zone_retest_gate"]["zone_timestamp"] = BOS_TS
    context["closed_candle_frame"] = pd.DataFrame(
        {"timestamp": [CROSS_TS, BOS_TS, LATEST]}
    )
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert ok, reason


def test_final_proof_rejects_missing_cross_even_for_continuation_setup():
    context = _context()
    context["early_cross"] = {}
    context["cross_event_id"] = ""
    context["zone_retest_gate"] = {}
    assert _final_entry_proof(context, "BUY", 100.2, 1.0)[0] is False


def test_final_proof_rejects_stale_or_non_closed_cross_retest():
    stale = _context()
    stale["early_cross"]["retest_timestamp"] = LATEST - 2 * 900_000
    stale["zone_retest_gate"]["retest_timestamp"] = LATEST - 2 * 900_000
    stale["evidence"][-1] = f"retest_confirmed:{LATEST - 2 * 900_000}"
    assert _final_entry_proof(stale, "BUY", 100.2, 1.0)[0] is False

    missing_cross_candle = _context()
    missing_cross_candle["closed_candle_frame"] = pd.DataFrame(
        {"timestamp": [LATEST - 2 * 900_000, LATEST]}
    )
    assert _final_entry_proof(missing_cross_candle, "BUY", 100.2, 1.0)[0] is False


def test_final_proof_rejects_cross_identity_mismatch_between_handoffs():
    context = _context()
    context["zone_retest_gate"]["cross_event_id"] = "different-event"
    assert _final_entry_proof(context, "BUY", 100.2, 1.0)[0] is False


def test_final_proof_rejects_execution_price_chased_away_from_cross_and_zone():
    context = _context()
    ok, reason = _final_entry_proof(context, "BUY", execution_price=102.0, atr_value=1.0)
    assert ok is False
    assert "execution_price_outside_institutional_zone" in reason


def test_final_proof_rejects_side_mismatch_and_missing_final_proof_flag():
    context = _context("BUY")
    assert _final_entry_proof(context, "SELL", 100.2, 1.0)[0] is False
    context["final_entry_proof_required"] = False
    assert _final_entry_proof(context, "BUY", 100.2, 1.0)[0] is False

def test_final_proof_rejects_cross_band_anchor_when_not_at_institutional_zone():
    context = _context()
    context["early_cross"]["retest_anchor"] = "CROSS_RETEST"
    context["early_cross"]["retest_anchor_low"] = 100.0
    context["early_cross"]["retest_anchor_high"] = 100.1
    context["zone_retest_gate"]["retest_anchor"] = "CROSS_RETEST"
    context["zone_retest_gate"]["retest_anchor_low"] = 100.0
    context["zone_retest_gate"]["retest_anchor_high"] = 100.1
    # Keep the continuation's structural proof complete: BOS/CHOCH must occur
    # after the cross and before the matching retest, on a closed candle.
    context["zone_retest_gate"]["structure_timestamp"] = BOS_TS
    context["zone_retest_gate"]["structure_retest_timestamp"] = LATEST
    context["zone_retest_gate"]["structure_zone_kind"] = "ORDER_BLOCK"
    context["zone_retest_gate"]["structure_event"] = "BULLISH_BOS"
    context["cross_event_id"] = (
        f"BUY:EMA9_SESSION_VWAP:{CROSS_TS}:RETEST:{LATEST}:TRIGGER:{LATEST}:"
        f"ANCHOR:CROSS_RETEST:ZONE:ob:cross-identity-1"
    )
    context["early_cross"]["cross_event_id"] = context["cross_event_id"]
    context["zone_retest_gate"]["cross_event_id"] = context["cross_event_id"]
    # The evidence handoff is part of the final identity proof too.
    context["evidence"][0] = f"cross_event_id:{context['cross_event_id']}"
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert "cross_event_zone_identity_or_freshness_mismatch" in reason


def test_final_proof_rejects_retest_anchor_handoff_mismatch():
    context = _context()
    context["early_cross"]["retest_anchor"] = "CROSS_RETEST"
    context["early_cross"]["retest_anchor_low"] = 100.0
    context["early_cross"]["retest_anchor_high"] = 100.1
    context["zone_retest_gate"]["retest_anchor"] = "INSTITUTIONAL_ZONE"
    assert _final_entry_proof(context, "BUY", 100.2, 1.0)[0] is False




def _independent_context(setup_type):
    context = _context()
    context["setup_type"] = setup_type
    context["early_cross"] = {}
    context["cross_event_id"] = ""
    context["zone_retest_gate"] = {}
    context["evidence"] = ["engine_pattern_authorized"]
    context["independent_setup_gate"] = {
        "allowed": True,
        "mode": "INDEPENDENT_SETUP",
        "setup_type": setup_type,
        "event_id": context["event_id"],
        "origin_timestamp": CROSS_TS,
        # Reversal/retest setups require a closed-candle retest linked to the event.
        # Acceptance continuation is allowed to authorize without one.
        "retest_timestamp": LATEST,
        "entry_zone_low": 99.5,
        "entry_zone_high": 100.5,
        "max_entry_zone_distance_atr": 1.5,
        "max_event_age_bars": 48,
    }
    return context


def test_independent_reversal_patterns_do_not_require_ema_vwap_cross():
    for setup in (
        "LIQUIDITY_SWEEP_REVERSAL",
        "FAILED_AUCTION_REVERSAL",
        "EXHAUSTION_REVERSAL",
        "ACCEPTANCE_CONTINUATION",
    ):
        context = _independent_context(setup)
        ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
        assert ok, (setup, reason)


def test_independent_trend_continuation_keeps_bos_choch_and_retest_proof_without_cross():
    context = _independent_context("TREND_CONTINUATION_RETEST")
    context["independent_setup_gate"].update({
        "structure_timestamp": CROSS_TS,
        "structure_retest_timestamp": LATEST,
        "structure_event": "BULLISH_BOS",
    })
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert ok, reason


def test_independent_setup_rejects_late_chase_outside_its_original_zone():
    context = _independent_context("LIQUIDITY_SWEEP_REVERSAL")
    ok, reason = _final_entry_proof(context, "BUY", 102.1, 1.0)
    assert not ok
    assert "independent_setup_entry_outside_institutional_zone" in reason


def test_independent_setup_rejects_missing_or_stale_event_proof():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    context["independent_setup_gate"]["origin_timestamp"] = LATEST + 1
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    context["independent_setup_gate"]["allowed"] = False
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]


def test_independent_continuation_rejects_missing_bos_or_retest_link():
    context = _independent_context("TREND_CONTINUATION_RETEST")
    context["independent_setup_gate"].update({
        "structure_timestamp": CROSS_TS,
        "structure_retest_timestamp": LATEST,
        "structure_event": "BEARISH_BOS",
    })
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]


def test_independent_reversal_rejects_missing_closed_candle_retest():
    context = _independent_context("LIQUIDITY_SWEEP_REVERSAL")
    context["independent_setup_gate"]["retest_timestamp"] = 0
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "independent_setup_event_zone_or_freshness_mismatch"



def test_independent_setup_rejects_price_outside_tight_institutional_zone():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    ok, reason = _final_entry_proof(context, "BUY", 100.86, 1.0)
    assert not ok
    assert "outside_institutional_zone" in reason


def test_independent_setup_rejects_retest_older_than_one_closed_bar():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    context["independent_setup_gate"]["retest_timestamp"] = LATEST - 2 * 900_000
    context["closed_candle_frame"] = pd.DataFrame(
        {"timestamp": [LATEST - 2 * 900_000, LATEST - 900_000, LATEST]}
    )
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "independent_setup_event_zone_or_freshness_mismatch"

def test_acceptance_continuation_does_not_require_a_retest_event():
    context = _independent_context("ACCEPTANCE_CONTINUATION")
    context["independent_setup_gate"]["retest_timestamp"] = 0
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert ok, reason
