import numpy as np
import pandas as pd

from ggpbot import _final_entry_proof


LATEST = 1_800_000_000_000
FRAME = pd.DataFrame({"timestamp": [LATEST - 900_000, LATEST]})


def _early(side):
    cross = f"{side}:EMA9_SESSION_VWAP:{LATEST - 900_000}:RETEST:{LATEST}"
    return {
        "setup_type": "EARLY_CROSS_CONTINUATION",
        "event_id": f"event-{side.lower()}",
        "cross_event_id": cross,
        "early_cross": {
            "status": "ACCEPT",
            "reason": "EARLY_INSTITUTIONAL_CROSS_CONFIRMED",
            "cross_event_id": cross,
            "cross_timestamp": LATEST - 900_000,
            "retest_timestamp": LATEST,
            "retest_confirmed": True,
            "cross_age_bars": 1,
        },
        "evidence": [f"cross_event_id:{cross}", f"retest_confirmed:{LATEST}"],
        "closed_candle_frame": FRAME,
        "timeframe_ms": 900_000,
        "final_entry_proof_required": True,
    }


def test_final_proof_accepts_fresh_buy_and_sell_cross_retests():
    for side in ("BUY", "SELL"):
        ok, reason = _final_entry_proof(_early(side), side)
        assert ok, reason


def test_final_proof_rejects_stale_retest_and_missing_cross_proof():
    stale = _early("BUY")
    stale["early_cross"]["retest_timestamp"] = LATEST - 3 * 900_000
    stale["evidence"][-1] = f"retest_confirmed:{LATEST - 3 * 900_000}"
    assert _final_entry_proof(stale, "BUY")[0] is False

    missing = _early("BUY")
    missing["evidence"] = []
    assert _final_entry_proof(missing, "BUY")[0] is False


def test_final_proof_accepts_healthy_continuation_retest_without_new_cross():
    context = {
        "setup_type": "TREND_CONTINUATION_RETEST",
        "event_id": "continuation-event-1",
        "evidence": ["BULLISH_BOS", "displacement", "PULLBACK:ORDER_BLOCK",
                     f"retest_confirmed:{LATEST}", "post_retest_trigger"],
        "retest_timestamp": LATEST,
        "closed_candle_frame": FRAME,
        "timeframe_ms": 900_000,
        "final_entry_proof_required": True,
    }
    assert _final_entry_proof(context, "BUY")[0] is True


def test_final_proof_rejects_retest_without_exact_closed_candle_evidence():
    context = {
        "setup_type": "TREND_CONTINUATION_RETEST",
        "event_id": "continuation-event-1",
        "evidence": ["PULLBACK:ORDER_BLOCK", "post_retest_trigger"],
        "retest_timestamp": LATEST,
        "closed_candle_frame": FRAME,
        "timeframe_ms": 900_000,
        "final_entry_proof_required": True,
    }
    assert _final_entry_proof(context, "BUY")[0] is False

    context["evidence"].append(f"retest_confirmed:{LATEST}")
    context["retest_timestamp"] = LATEST - 450_000
    assert _final_entry_proof(context, "BUY")[0] is False


def test_early_cross_retest_must_match_a_closed_candle():
    context = _early("BUY")
    context["early_cross"]["retest_timestamp"] = LATEST - 450_000
    context["evidence"][-1] = f"retest_confirmed:{LATEST - 450_000}"
    assert _final_entry_proof(context, "BUY")[0] is False
