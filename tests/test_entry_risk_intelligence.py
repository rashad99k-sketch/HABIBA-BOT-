import pandas as pd

from entry_risk_intelligence import build_entry_risk_snapshot


def test_snapshot_freezes_opposing_zone_late_flag_and_sweep_evidence():
    frame = pd.DataFrame({
        "open": [99.0, 100.0, 100.2],
        "high": [100.0, 101.0, 102.0],
        "low": [98.5, 99.5, 100.0],
        "close": [99.5, 100.5, 100.8],
        "volume": [100.0, 110.0, 180.0],
    })
    snapshot = build_entry_risk_snapshot(
        frame, side="BUY", entry_price=100.8, atr=1.0,
        context={
            "entry_behavior": "LATE_ENTRY",
            "entry_behavior_confidence": 72,
            "support_resistance": {"resistances": [101.2], "supports": []},
        },
    )
    assert snapshot["status"] == "CAPTURED"
    assert snapshot["late_entry"] is True
    assert snapshot["opposing_zone_price"] == 101.2
    assert snapshot["reverse_liquidity_sweep"] is True
    assert "entry_pipeline_flagged_late" in snapshot["reasons"]


def test_snapshot_fails_safe_on_missing_or_invalid_entry_data():
    snapshot = build_entry_risk_snapshot(None, side="BUY", entry_price=0, atr=0)
    assert snapshot["status"] == "UNKNOWN"
    assert snapshot["late_entry"] is False
    assert snapshot["reverse_liquidity_sweep"] is False

def test_snapshot_records_macd_and_tsi_context_when_warm():
    import numpy as np
    close = list(np.linspace(80.0, 100.0, 80))
    frame = pd.DataFrame({
        "open": close,
        "high": [x + 0.5 for x in close],
        "low": [x - 0.5 for x in close],
        "close": close,
        "volume": [100.0 + i for i in range(len(close))],
    })
    snap = build_entry_risk_snapshot(frame, side="BUY", entry_price=100.0, atr=1.0)
    assert snap["status"] == "CAPTURED"
    assert snap["macd_entry_state"] in {"SUPPORTING", "OPPOSING_OR_WEAK"}
    assert snap["tsi_entry_state"] in {"SUPPORTING", "OPPOSING_OR_WEAK"}

def test_late_entry_extension_is_directional_for_sell():
    import numpy as np
    close = list(np.linspace(100.0, 80.0, 80))
    frame = pd.DataFrame({
        "open": close, "high": [x + 0.1 for x in close],
        "low": [x - 0.1 for x in close], "close": close,
        "volume": [100.0] * len(close),
    })
    snap = build_entry_risk_snapshot(frame, side="SELL", entry_price=77.0, atr=1.0)
    assert snap["late_entry"] is True
    assert snap["extension_atr"] >= 1.20

def test_snapshot_does_not_mark_short_frame_indicators_as_known():
    frame = pd.DataFrame({
        "open": [10.0, 10.1, 10.2], "high": [10.2, 10.3, 10.4],
        "low": [9.8, 9.9, 10.0], "close": [10.1, 10.2, 10.3],
        "volume": [100.0, 100.0, 100.0],
    })
    snap = build_entry_risk_snapshot(frame, side="BUY", entry_price=10.3, atr=0.1)
    assert snap["status"] == "CAPTURED"
    assert snap["macd_entry_state"] == "UNKNOWN"
    assert snap["tsi_entry_state"] == "UNKNOWN"
