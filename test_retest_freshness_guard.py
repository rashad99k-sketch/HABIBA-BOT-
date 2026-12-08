import pytest
from location_authority import validate_location_zone
from roro_institutional import _fresh_retest_scan_bounds

def test_retest_scan_uses_latest_closed_candle_as_trigger_and_previous_two_as_retest_window():
    scan, fresh = _fresh_retest_scan_bounds(10, 18, {})
    assert fresh is True
    assert list(scan) == [17, 16]

def test_retest_scan_rejects_structural_event_outside_entry_window():
    scan, fresh = _fresh_retest_scan_bounds(10, 23, {})
    assert fresh is False
    assert list(scan) == []

def test_retest_window_can_be_configured_with_safe_bounds():
    scan, fresh = _fresh_retest_scan_bounds(10, 18, {"max_event_to_retest_bars": 5, "max_retest_to_trigger_bars": 1})
    assert fresh is False
    assert list(scan) == []

def test_location_authority_rejects_old_zone_by_default():
    result = validate_location_zone({"kind": "ORDER_BLOCK", "low": 99.8, "high": 100.0, "available_timestamp": 1_000_000, "zone_definition": "BULLISH_LOW_TO_OPEN", "strength": 8.0}, "BUY", 99.9, 1.0, 1_000_000 + 25 * 900_000, 900_000, max_age_bars=24, max_distance_atr=0.75)
    assert result["valid"] is False
    assert result["reason"] == "stale_zone"

def test_location_authority_rejects_far_zone_by_default():
    result = validate_location_zone({"kind": "ORDER_BLOCK", "low": 97.0, "high": 97.2, "available_timestamp": 1_000_000, "zone_definition": "BULLISH_LOW_TO_OPEN", "strength": 8.0}, "BUY", 100.0, 1.0, 1_000_000 + 900_000, 900_000, max_age_bars=24, max_distance_atr=0.75)
    assert result["valid"] is False
    assert result["reason"] == "zone_outside_no_chase_distance"

def test_explicit_location_policy_can_override_generic_compatibility_defaults():
    result = validate_location_zone({"kind": "ORDER_BLOCK", "low": 99.8, "high": 100.0, "available_timestamp": 1_000_000, "zone_definition": "BULLISH_LOW_TO_OPEN", "strength": 8.0}, "BUY", 99.9, 1.0, 1_000_000 + 48 * 900_000, 900_000, max_age_bars=48, max_distance_atr=1.5)
    assert result["valid"] is True
    assert result["age_bars"] == 48


def test_retest_scan_fails_closed_for_invalid_or_non_forward_indices():
    scan, fresh = _fresh_retest_scan_bounds(10, 10, {})
    assert list(scan) == []
    assert fresh is False

    scan, fresh = _fresh_retest_scan_bounds(-1, 18, {})
    assert list(scan) == []
    assert fresh is False


def test_retest_scan_fails_closed_for_invalid_configuration():
    scan, fresh = _fresh_retest_scan_bounds(10, 18, {"max_event_to_retest_bars": "bad"})
    assert list(scan) == []
    assert fresh is False


@pytest.mark.parametrize("context", [
    {"max_event_to_retest_bars": 0},
    {"max_event_to_retest_bars": -1},
    {"max_event_to_retest_bars": 13},
    {"max_event_to_retest_bars": True},
    {"max_event_to_retest_bars": 2.5},
    {"max_retest_to_trigger_bars": 0},
    {"max_retest_to_trigger_bars": 4},
    {"max_retest_to_trigger_bars": False},
])
def test_retest_scan_fails_closed_for_out_of_policy_configuration(context):
    scan, fresh = _fresh_retest_scan_bounds(10, 18, context)
    assert list(scan) == []
    assert fresh is False


def test_reversal_expired_mss_returns_no_chase_without_unbound_evidence(monkeypatch):
    import pandas as pd
    from types import SimpleNamespace
    import roro_institutional as roro

    n = 60
    timestamps = [1_700_000_000_000 + i * 900_000 for i in range(n)]
    closes = [101.0] * n
    frame = pd.DataFrame({
        "timestamp": timestamps,
        "open": [100.8] * n,
        "high": [102.0] * n,
        "low": [99.0] * n,
        "close": closes,
        "volume": [1000.0] * n,
    })
    # Sweep at 52; a bullish MSS closes above the confirmed pre-event swing at 53.
    frame.loc[51, "low"] = 98.0
    frame.loc[53, ["open", "high", "low", "close"]] = [100.8, 102.0, 100.0, 101.5]
    liquidity = SimpleNamespace(
        event="SWEEP", direction="BULLISH", level=99.0,
        candle_timestamp=timestamps[52],
    )
    monkeypatch.setattr(roro, "_confirmed_pivots", lambda *_a, **_k: ([(40, 100.0)], []))
    decision = roro.ReversalEngine().analyze(
        "TEST/USDT:USDT", "BUY", frame,
        context={
            "liquidity": liquidity,
            "max_event_to_retest_bars": 2,
            "max_retest_to_trigger_bars": 1,
        },
    )
    assert decision.state == roro.DecisionState.NO_CHASE.value
    assert decision.reason == "mss_retest_window_expired"
    assert "closed_mss" in decision.evidence
