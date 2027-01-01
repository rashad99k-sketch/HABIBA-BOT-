"""Regression tests for the market-intelligence reason-code contract."""

import pytest

import ggp_market_intelligence as intelligence


@pytest.mark.parametrize(
    ("mode_reasons", "behavior_reasons", "expected"),
    [
        (("mode_a",), ("behavior_a",), ("mode_a", "behavior_a")),
        ("mode_a", ("behavior_a",), ("mode_a", "behavior_a")),
        (("mode_a",), "behavior_a", ("mode_a", "behavior_a")),
        ("mode_a", "behavior_a", ("mode_a", "behavior_a")),
        (None, ("behavior_a",), ("behavior_a",)),
        (("mode_a",), None, ("mode_a",)),
        ([], (), ()),
    ],
)
def test_build_decision_normalizes_reason_code_shapes(
    monkeypatch, mode_reasons, behavior_reasons, expected
):
    monkeypatch.setattr(
        intelligence,
        "classify_trading_mode",
        lambda **_: ("UNCLASSIFIED", 0.0, mode_reasons),
    )
    monkeypatch.setattr(
        intelligence,
        "classify_entry_behavior",
        lambda **_: ("WAIT_FOR_STRUCTURE", 0.0, behavior_reasons),
    )

    decision = intelligence.build_intelligence_decision()

    assert decision.reason_codes == expected
    assert isinstance(decision.reason_codes, tuple)


@pytest.mark.parametrize(
    ("bad_value", "source"),
    [
        ({"nested": "reason"}, "mode_reasons"),
        ((1, "reason"), "behavior_reasons"),
    ],
)
def test_build_decision_rejects_malformed_reason_payloads(monkeypatch, bad_value, source):
    monkeypatch.setattr(
        intelligence,
        "classify_trading_mode",
        lambda **_: ("UNCLASSIFIED", 0.0, bad_value if source == "mode_reasons" else ()),
    )
    monkeypatch.setattr(
        intelligence,
        "classify_entry_behavior",
        lambda **_: ("WAIT_FOR_STRUCTURE", 0.0, bad_value if source == "behavior_reasons" else ()),
    )

    with pytest.raises(TypeError, match=source):
        intelligence.build_intelligence_decision()


def test_bridge_analysis_survives_legacy_string_reason_return(monkeypatch):
    import numpy as np
    import pandas as pd
    import ggp_institutional_bridge as bridge

    monkeypatch.setattr(
        intelligence,
        "classify_trading_mode",
        lambda **_: ("UNCLASSIFIED", 0.0, "legacy_mode_reason"),
    )
    frame = pd.DataFrame({
        "timestamp": np.arange(80) * 900_000 + 1_700_000_000_000,
        "open": np.linspace(100, 119.7, 80),
        "high": np.linspace(101, 120.7, 80),
        "low": np.linspace(99, 118.7, 80),
        "close": np.linspace(100, 120, 80),
        "volume": np.full(80, 100.0),
    })

    result = bridge.analyze_symbol(
        "BTC/USDT:USDT", "BUY", frame,
        now_ms=1_700_000_000_000 + 80 * 900_000,
    )

    assert "market_intelligence" in result
    assert "legacy_mode_reason" in result["market_intelligence"]["reason_codes"]
