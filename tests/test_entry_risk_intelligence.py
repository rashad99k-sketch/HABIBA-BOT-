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
