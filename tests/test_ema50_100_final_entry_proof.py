import pandas as pd

from ggpbot import _final_entry_proof


def _context(mode="EARLY_SCALP", score=60, *, cross_id="cross-1", retest_cross_id=None,
             breakout_timestamp=None, price=100.0):
    retest_timestamp = 2000 if mode == "EARLY_SCALP" else 3000
    cross = {"status": "CONFIRMED", "cross_timestamp": 1000, "cross_event_id": cross_id}
    retest = {
        "timestamp": retest_timestamp,
        "cross_event_id": retest_cross_id or cross_id,
        "breakout_timestamp": breakout_timestamp,
        "confirmed": True,
        "mode": mode,
    }
    zone = {"zone_id": "zone-1", "low": 99.0, "high": 101.0}
    golden = {
        "state": "ENTRY_READY",
        "cross": cross,
        "zone": zone,
        "zone_quality": {"status": "VALID", "score": score},
        "retest": retest,
        "entry_mode": mode,
        "zone_event_id": "zone-1",
        "confirmations": {"entry_allowed": True},
    }
    return {
        "final_entry_proof_required": True,
        "side": "BUY",
        "setup_type": "INSTITUTIONAL_GOLDEN_CROSS",
        "golden_cross_event_id": cross_id,
        "golden_cross": golden,
        "zone_retest_gate": {
            "allowed": True,
            "mode": "GOLDEN_CROSS",
            "cross_event_id": cross_id,
            "zone_event_id": "zone-1",
        },
        "closed_candle_frame": pd.DataFrame({"timestamp": [1000, 2000, 3000]}),
        "timeframe_ms": 900_000,
    }, price


def test_final_proof_accepts_moderate_early_scalp_with_exact_identity():
    context, price = _context()
    ok, reason = _final_entry_proof(context, "BUY", execution_price=price, atr_value=1.0)
    assert ok is True
    assert "mode=EARLY_SCALP" in reason


def test_final_proof_accepts_strong_zone_breakout_retest():
    context, price = _context(
        mode="TREND_RETEST", score=70, breakout_timestamp=2000,
    )
    ok, reason = _final_entry_proof(context, "BUY", execution_price=price, atr_value=1.0)
    assert ok is True
    assert "mode=TREND_RETEST" in reason


def test_final_proof_rejects_mismatched_retest_cross_identity():
    context, price = _context(retest_cross_id="other-cross")
    ok, reason = _final_entry_proof(context, "BUY", execution_price=price, atr_value=1.0)
    assert ok is False
    assert reason == "golden_cross_event_zone_retest_or_confirmation_mismatch"


def test_final_proof_rejects_early_scalp_below_moderate_zone_floor():
    context, price = _context(score=49)
    ok, reason = _final_entry_proof(context, "BUY", execution_price=price, atr_value=1.0)
    assert ok is False
    assert reason == "golden_cross_event_zone_retest_or_confirmation_mismatch"


def test_final_proof_keeps_existing_no_chase_limit():
    context, _ = _context()
    context["golden_cross"]["zone"]["high"] = 100.0
    ok, reason = _final_entry_proof(context, "BUY", execution_price=100.36, atr_value=1.0)
    assert ok is False
    assert reason.startswith("golden_cross_entry_outside_institutional_zone=")
