import pytest

from ggp_institutional_bridge import evaluate_opposing_zone_entry_awareness


def _zones(*, supports=None, resistances=None, status="VALID"):
    return {
        "status": status,
        "supports": list(supports or []),
        "resistances": list(resistances or []),
    }


def _zone(kind, level, strength=8.5, distance=0.4):
    # The production zone builder provides an ATR-bounded low/high interval.
    half_width = 0.05
    return {
        "type": kind,
        "level": level,
        "low": level - half_width,
        "high": level + half_width,
        "strength": strength,
        "status": "CONFIRMED",
        "touches": 3,
        "reaction_atr": 1.1,
        "age_bars": 4,
        "distance_atr": distance,
        "confirmed_at_timestamp": 1_700_000_000_000,
    }


def test_buy_detects_strong_resistance_ahead_as_high_risk_without_blocking():
    result = evaluate_opposing_zone_entry_awareness(
        _zones(resistances=[_zone("RESISTANCE", 101.0)]),
        side="BUY", entry_price=100.0, atr=1.0,
    )
    assert result["status"] == "VALID"
    assert result["zone_type"] == "RESISTANCE"
    assert result["risk"] == "HIGH"
    assert result["distance_atr"] == pytest.approx(0.95)
    assert result["blocking"] is False


def test_sell_detects_strong_support_ahead_as_high_risk_without_blocking():
    result = evaluate_opposing_zone_entry_awareness(
        _zones(supports=[_zone("SUPPORT", 99.0)]),
        side="SELL", entry_price=100.0, atr=1.0,
    )
    assert result["status"] == "VALID"
    assert result["zone_type"] == "SUPPORT"
    assert result["risk"] == "HIGH"
    assert result["distance_atr"] == pytest.approx(0.95)
    assert result["blocking"] is False


def test_weak_opposing_zone_is_not_classified_as_high_risk():
    result = evaluate_opposing_zone_entry_awareness(
        _zones(resistances=[_zone("RESISTANCE", 101.0, strength=5.5)]),
        side="BUY", entry_price=100.0, atr=1.0,
    )
    assert result["status"] == "VALID"
    assert result["risk"] == "ELEVATED"
    assert result["blocking"] is False


def test_aligned_entry_zone_is_not_mistaken_for_opposing_zone():
    result = evaluate_opposing_zone_entry_awareness(
        _zones(supports=[_zone("SUPPORT", 99.0)]),
        side="BUY", entry_price=100.0, atr=1.0,
    )
    assert result["status"] == "CLEAR"
    assert result["risk"] == "LOW"


def test_zone_behind_entry_is_ignored():
    result = evaluate_opposing_zone_entry_awareness(
        _zones(resistances=[_zone("RESISTANCE", 99.0)]),
        side="BUY", entry_price=100.0, atr=1.0,
    )
    assert result["status"] == "CLEAR"


def test_old_or_unconfirmed_zone_is_ignored():
    weak = _zone("RESISTANCE", 101.0)
    weak["status"] = "DEVELOPING"
    result = evaluate_opposing_zone_entry_awareness(
        _zones(resistances=[weak]),
        side="BUY", entry_price=100.0, atr=1.0,
    )
    assert result["status"] == "CLEAR"


def test_old_confirmed_zone_is_not_high_risk():
    old_zone = _zone("RESISTANCE", 101.0, strength=8.5)
    old_zone["age_bars"] = 60
    result = evaluate_opposing_zone_entry_awareness(
        _zones(resistances=[old_zone]),
        side="BUY", entry_price=100.0, atr=1.0,
    )
    assert result["status"] == "VALID"
    assert result["risk"] == "ELEVATED"
    assert result["fresh_zone"] is False


def test_far_zone_is_ignored():
    result = evaluate_opposing_zone_entry_awareness(
        _zones(resistances=[_zone("RESISTANCE", 104.0)]),
        side="BUY", entry_price=100.0, atr=1.0,
    )
    assert result["status"] == "CLEAR"


def test_invalid_inputs_fail_safe_without_blocking_entry():
    result = evaluate_opposing_zone_entry_awareness(
        _zones(resistances=[_zone("RESISTANCE", 101.0)]),
        side="BUY", entry_price=0.0, atr=1.0,
    )
    assert result["status"] == "UNKNOWN"
    assert result["blocking"] is False


def test_missing_zone_context_does_not_veto_entry():
    result = evaluate_opposing_zone_entry_awareness(
        None, side="BUY", entry_price=100.0, atr=1.0,
    )
    assert result["status"] == "UNKNOWN"
    assert result["blocking"] is False
