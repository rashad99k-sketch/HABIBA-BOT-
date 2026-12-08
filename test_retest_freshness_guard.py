import pandas as pd

from location_authority import validate_location_zone
from roro_institutional import _fresh_retest_scan_bounds


def test_retest_scan_prefers_newest_recent_retest_only():
    scan, fresh = _fresh_retest_scan_bounds(10, 18, {})
    assert fresh is True
    assert list(scan) == [16, 15]


def test_retest_scan_rejects_structural_event_outside_entry_window():
    scan, fresh = _fresh_retest_scan_bounds(10, 23, {})
    assert fresh is False
    assert list(scan) == []


def test_retest_window_can_be_configured_with_safe_bounds():
    scan, fresh = _fresh_retest_scan_bounds(
        10, 18,
        {"max_event_to_retest_bars": 5, "max_retest_to_trigger_bars": 1},
    )
    assert fresh is False
    assert list(scan) == []


def test_location_authority_rejects_old_zone_by_default():
    result = validate_location_zone(
        {"kind": "ORDER_BLOCK", "low": 99.8, "high": 100.0,
         "available_timestamp": 1_000_000, "zone_definition": "BULLISH_LOW_TO_OPEN",
         "strength": 8.0},
        "BUY", 99.9, 1.0, 1_000_000 + 25 * 900_000, 900_000,
    )
    assert result["valid"] is False
    assert result["reason"] == "stale_zone"


def test_location_authority_rejects_far_zone_by_default():
    result = validate_location_zone(
        {"kind": "ORDER_BLOCK", "low": 97.0, "high": 97.2,
         "available_timestamp": 1_000_000, "zone_definition": "BULLISH_LOW_TO_OPEN",
         "strength": 8.0},
        "BUY", 100.0, 1.0, 1_000_000 + 900_000, 900_000,
    )
    assert result["valid"] is False
    assert result["reason"] == "zone_outside_no_chase_distance"
