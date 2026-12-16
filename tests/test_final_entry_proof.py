import pandas as pd

from ggpbot import _final_entry_proof

LATEST = 1_800_000_000_000
CROSS_TS = LATEST - 1_800_000
BREAKOUT_TS = LATEST - 900_000
FRAME = pd.DataFrame({"timestamp": [CROSS_TS, BREAKOUT_TS, LATEST]})


def _context(side="BUY"):
    direction = "BULLISH" if side == "BUY" else "BEARISH"
    cross_id = f"{side}:EMA50_EMA100:{CROSS_TS}"
    zone_id = f"ob:{side.lower()}:zone-1"
    golden = {
        "state": "ENTRY_READY",
        "cross": {"status": "CONFIRMED", "cross_timestamp": CROSS_TS,
                  "cross_event_id": cross_id, "ema50": 101.0 if side == "BUY" else 99.0,
                  "ema100": 100.0 if side == "BUY" else 100.0},
        "zone": {"zone_id": zone_id, "low": 99.5, "high": 100.5},
        "zone_quality": {"status": "VALID", "score": 80, "classification": f"STRONG {direction}"},
        "retest": {"timestamp": LATEST, "cross_event_id": cross_id,
                   "breakout_timestamp": BREAKOUT_TS, "confirmed": True,
                   "mode": "TREND_RETEST"},
        "confirmations": {"entry_allowed": True},
        "zone_event_id": zone_id,
    }
    return {
        "setup_type": "INSTITUTIONAL_GOLDEN_CROSS",
        "event_id": "golden-event-1",
        "side": side,
        "golden_cross": golden,
        "golden_cross_event_id": cross_id,
        "zone_retest_gate": {"allowed": True, "mode": "GOLDEN_CROSS", "cross_event_id": cross_id,
                             "zone_event_id": zone_id},
        "evidence": ["closed_ema50_ema100_cross", f"retest_confirmed:{LATEST}"],
        "closed_candle_frame": FRAME,
        "timeframe_ms": 900_000,
        "final_entry_proof_required": True,
    }


def test_final_proof_accepts_ema50_100_zone_breakout_and_fresh_retest_for_both_sides():
    for side in ("BUY", "SELL"):
        ok, reason = _final_entry_proof(_context(side), side, 100.2, 1.0)
        assert ok, reason


def test_final_proof_rejects_missing_or_mismatched_cross_identity():
    context = _context()
    context["golden_cross_event_id"] = "wrong-cross"
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]
    context = _context()
    context["zone_retest_gate"]["cross_event_id"] = "wrong-cross"
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]


def test_final_proof_rejects_missing_breakout_or_retest_order():
    context = _context()
    context["golden_cross"]["retest"]["breakout_timestamp"] = CROSS_TS
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]
    context = _context()
    context["golden_cross"]["retest"]["timestamp"] = BREAKOUT_TS
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]


def test_final_proof_rejects_stale_retest():
    context = _context()
    context["golden_cross"]["retest"]["timestamp"] = LATEST - 2 * 900_000
    context["closed_candle_frame"] = pd.DataFrame(
        {"timestamp": [CROSS_TS - 900_000, CROSS_TS, BREAKOUT_TS, LATEST - 900_000, LATEST]}
    )
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]


def test_final_proof_rejects_price_chased_away_from_institutional_zone():
    ok, reason = _final_entry_proof(_context(), "BUY", 102.0, 1.0)
    assert not ok
    assert "outside_institutional_zone" in reason


def test_final_proof_rejects_all_non_golden_cross_entry_paths():
    for setup in ("EARLY_CROSS_CONTINUATION", "LIQUIDITY_SWEEP_REVERSAL",
                  "FAILED_AUCTION_REVERSAL", "EXHAUSTION_REVERSAL",
                  "TREND_CONTINUATION_RETEST", "ACCEPTANCE_CONTINUATION"):
        context = _context()
        context["setup_type"] = setup
        ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
        assert not ok
        assert reason == "ONLY_EMA50_EMA100_INSTITUTIONAL_ZONE_ENTRY_ENABLED"


def test_final_proof_rejects_side_mismatch_and_missing_proof_flag():
    context = _context("BUY")
    assert not _final_entry_proof(context, "SELL", 100.2, 1.0)[0]
    context["final_entry_proof_required"] = False
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]
