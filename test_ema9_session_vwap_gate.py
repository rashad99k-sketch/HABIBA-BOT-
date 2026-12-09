import numpy as np
import pandas as pd

from ema9_session_vwap_gate import confirmed_m15_cross, gate_institutional_decision
from roro_institutional import DecisionState, InstitutionalDecision


def m15_frame(n=84, cross=True):
    day = 1_800_000_000_000 // 86_400_000 * 86_400_000
    ts = day + np.arange(n) * 900_000
    close = np.full(n, 100.0)
    if cross:
        close[-1] = 106.0
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + 0.2
    low = np.minimum(open_, close) - 0.2
    return pd.DataFrame({"timestamp": ts, "open": open_, "high": high, "low": low,
                         "close": close, "volume": np.full(n, 100.0)})


def test_closed_m15_cross_detected_and_forming_bar_is_ignored():
    frame = m15_frame()
    now_closed = int(frame.timestamp.iloc[-1] + 900_000)
    result = confirmed_m15_cross(frame, now_ms=now_closed, max_age_bars=16)
    assert result["valid"] is True
    assert result["direction"] == "BULLISH"
    assert result["cross_timestamp"] == int(frame.timestamp.iloc[-1])
    forming = confirmed_m15_cross(frame, now_ms=now_closed - 1, max_age_bars=16)
    assert forming["valid"] is False


def test_missing_cross_and_non_m15_data_fail_closed():
    frame = m15_frame(cross=False)
    now = int(frame.timestamp.iloc[-1] + 900_000)
    assert confirmed_m15_cross(frame, now_ms=now)["valid"] is False
    wrong = frame.copy()
    wrong["timestamp"] = np.arange(len(wrong)) * 300_000 + int(frame.timestamp.iloc[0])
    assert confirmed_m15_cross(wrong, now_ms=int(wrong.timestamp.iloc[-1] + 300_000))["reason"] == "timeframe_is_not_m15"


def test_institutional_ready_decision_requires_direction_and_cross_before_origin():
    base = InstitutionalDecision(DecisionState.ENTRY_READY.value, "LIQUIDITY_SWEEP_REVERSAL", "BUY",
        "confirmed", ("sweep", "reclaim", "retest"), (), "event1", 1_800_000_000_000 + 80 * 900_000, 100.0, 98.0, 80.0)
    no_cross = gate_institutional_decision(base, {"valid": False}, "BUY")
    assert no_cross.state == DecisionState.WAITING_FOR_CONFIRMATION.value
    mismatch = gate_institutional_decision(base, {"valid": True, "direction": "BEARISH", "cross_timestamp": 1}, "BUY")
    assert mismatch.state == DecisionState.WAITING_FOR_CONFIRMATION.value
    predates = gate_institutional_decision(base, {"valid": True, "direction": "BULLISH", "cross_timestamp": base.origin_timestamp + 1}, "BUY")
    assert predates.state == DecisionState.REJECTED.value
    passed = gate_institutional_decision(base, {"valid": True, "direction": "BULLISH", "cross_timestamp": base.origin_timestamp - 900_000}, "BUY")
    assert passed.state == DecisionState.ENTRY_READY.value
    assert any("EMA9_VWAP_M15_BULLISH_CROSS" in evidence for evidence in passed.evidence)
    assert "PATTERN_A_INSTITUTIONAL_LIQUIDITY_REVERSAL" in passed.evidence
