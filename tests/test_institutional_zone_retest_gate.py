from institutional_zone_retest_gate import evaluate_institutional_zone_retest


def _zone(side="BUY", **overrides):
    zone = {
        "zone_id": "ob:cross-1", "kind": "ORDER_BLOCK",
        "low": 99.5, "high": 100.5, "strength": 8,
        "quality_score": 72.0, "direction": "BULLISH" if side == "BUY" else "BEARISH",
        "available_timestamp": 500, "approval": "APPROVED",
    }
    if side == "SELL":
        zone.update({"low": 100.0, "high": 100.5})
    zone.update(overrides)
    return zone


def _cross(side="BUY", **overrides):
    zone = _zone(side)
    proof = {
        "status": "ACCEPT", "reason": "EARLY_INSTITUTIONAL_CROSS_CONFIRMED",
        "side": side, "cross_timestamp": 1000, "retest_timestamp": 3000,
        "trigger_timestamp": 3000, "cross_age_bars": 2, "retest_confirmed": True,
        "momentum_path_confirmed": True,
        "cross_event_id": f"{side}:EMA9_SESSION_VWAP:1000:RETEST:3000:TRIGGER:3000:ZONE:ob:cross-1",
        "ema9": 100.0, "session_vwap": 100.1, "zone": zone,
    }
    proof.update(overrides)
    return proof


def _buy_frame(ts=3000, zone_ts=500):
    history = [
        {"timestamp": stamp, "open": 99.8, "high": 100.2, "low": 99.7, "close": 100.0}
        for stamp in sorted({zone_ts, 1000}) if stamp < ts
    ]
    history.append({"timestamp": ts, "open": 100.0, "high": 101.0, "low": 99.5, "close": 100.8})
    return history


def _sell_frame(ts=3000, zone_ts=500):
    history = [
        {"timestamp": stamp, "open": 100.2, "high": 100.5, "low": 100.0, "close": 100.2}
        for stamp in sorted({zone_ts, 1000}) if stamp < ts
    ]
    history.append({"timestamp": ts, "open": 100.2, "high": 101.0, "low": 99.4, "close": 99.7})
    return history


def test_buy_accepts_fresh_cross_and_related_zone_retest_near_zone():
    result = evaluate_institutional_zone_retest("BUY", _buy_frame(), 100.4, 1.0, cross_proof=_cross())
    assert result["allowed"] is True
    assert result["selected_anchor"] == "INSTITUTIONAL_ZONE"


def test_buy_accepts_when_price_is_near_cross_anchor_outside_zone_tolerance():
    proof = _cross()
    proof["zone"].update({"low": 100.3, "high": 100.5})
    result = evaluate_institutional_zone_retest(
        "BUY", _buy_frame(), 100.25, 1.0, cross_proof=proof,
        max_entry_distance_atr=0.01, max_cross_distance_atr=0.20,
    )
    assert result["allowed"] is True
    assert result["selected_anchor"] == "CROSS_ANCHOR"



def test_buy_accepts_retest_at_ema9_vwap_cross_band_without_touching_order_block():
    proof = _cross()
    proof["zone"].update({"low": 100.6, "high": 100.8})
    proof["retest_anchor"] = "CROSS_RETEST"
    proof["retest_anchor_low"] = 100.0
    proof["retest_anchor_high"] = 100.1
    proof["cross_event_id"] = (
        "BUY:EMA9_SESSION_VWAP:1000:RETEST:3000:TRIGGER:3000:"
        "ANCHOR:CROSS_RETEST:ZONE:ob:cross-1"
    )
    candles = [
        {"timestamp": 500, "open": 99.8, "high": 100.2, "low": 99.7, "close": 100.0},
        {"timestamp": 1000, "open": 99.8, "high": 100.2, "low": 99.7, "close": 100.0},
        {"timestamp": 3000, "open": 100.0, "high": 100.3, "low": 99.5, "close": 100.2},
    ]
    result = evaluate_institutional_zone_retest(
        "BUY", candles, 100.15, 1.0, cross_proof=proof
    )
    assert result["allowed"] is True, result
    assert result["retest_anchor"] == "CROSS_RETEST"
    assert result["selected_anchor"] == "CROSS_ANCHOR"


def test_cross_band_retest_rejects_touch_without_rejection_close():
    proof = _cross()
    proof["zone"].update({"low": 100.6, "high": 100.8})
    proof["retest_anchor"] = "CROSS_RETEST"
    proof["retest_anchor_low"] = 100.0
    proof["retest_anchor_high"] = 100.1
    proof["cross_event_id"] = (
        "BUY:EMA9_SESSION_VWAP:1000:RETEST:3000:TRIGGER:3000:"
        "ANCHOR:CROSS_RETEST:ZONE:ob:cross-1"
    )
    candles = [
        {"timestamp": 500, "open": 99.8, "high": 100.2, "low": 99.7, "close": 100.0},
        {"timestamp": 1000, "open": 99.8, "high": 100.2, "low": 99.7, "close": 100.0},
        {"timestamp": 3000, "open": 100.0, "high": 100.2, "low": 99.5, "close": 99.95},
    ]
    result = evaluate_institutional_zone_retest(
        "BUY", candles, 100.15, 1.0, cross_proof=proof
    )
    assert result["allowed"] is False
    assert result["reason"] == "CROSS_BAND_RETEST_REJECTION_NOT_CONFIRMED"


def test_rejects_price_chasing_far_from_both_cross_and_related_zone():
    result = evaluate_institutional_zone_retest("BUY", _buy_frame(), 102.0, 1.0, cross_proof=_cross())
    assert result["allowed"] is False
    assert result["reason"] == "ENTRY_PRICE_TOO_FAR_FROM_CROSS_AND_RELATED_ZONE"


def test_rejects_missing_cross_even_if_an_unrelated_zone_is_nearby():
    result = evaluate_institutional_zone_retest("BUY", _buy_frame(), 100.2, 1.0, cross_proof=None)
    assert result["allowed"] is False
    assert result["reason"] == "FRESH_CROSS_PROOF_MISSING"


def test_rejects_cross_zone_identity_mismatch():
    proof = _cross()
    proof["cross_event_id"] = "BUY:EMA9_SESSION_VWAP:1000:RETEST:3000:ZONE:other-zone"
    result = evaluate_institutional_zone_retest("BUY", _buy_frame(), 100.2, 1.0, cross_proof=proof)
    assert result["allowed"] is False
    assert result["reason"] == "CROSS_OR_RELATED_ZONE_NOT_AUTHORIZED"


def test_rejects_stale_cross():
    result = evaluate_institutional_zone_retest(
        "BUY", _buy_frame(), 100.2, 1.0, cross_proof=_cross(cross_age_bars=3)
    )
    assert result["allowed"] is False


def test_accepts_causal_zone_created_after_cross_but_before_retest():
    proof = _cross()
    proof["zone"]["available_timestamp"] = 2000
    result = evaluate_institutional_zone_retest(
        "BUY", _buy_frame(zone_ts=2000), 100.4, 1.0, cross_proof=proof
    )
    assert result["allowed"] is True
    assert result["zone_timestamp"] == 2000


def test_accepts_post_retest_trigger_on_next_closed_candle():
    proof = _cross()
    proof["trigger_timestamp"] = 3900
    proof["cross_event_id"] = "BUY:EMA9_SESSION_VWAP:1000:RETEST:3000:TRIGGER:3900:ZONE:ob:cross-1"
    candles = _buy_frame() + [
        {"timestamp": 3900, "open": 100.8, "high": 101.5, "low": 100.6, "close": 101.3}
    ]
    result = evaluate_institutional_zone_retest(
        "BUY", candles, 100.4, 1.0, cross_proof=proof
    )
    assert result["allowed"] is True
    assert result["retest_timestamp"] == 3000
    assert result["trigger_timestamp"] == 3900


def test_rejects_post_retest_trigger_without_breaking_retest_extreme():
    proof = _cross()
    proof["trigger_timestamp"] = 3900
    proof["cross_event_id"] = "BUY:EMA9_SESSION_VWAP:1000:RETEST:3000:TRIGGER:3900:ZONE:ob:cross-1"
    candles = _buy_frame() + [
        {"timestamp": 3900, "open": 100.8, "high": 101.0, "low": 100.6, "close": 100.9}
    ]
    result = evaluate_institutional_zone_retest("BUY", candles, 100.4, 1.0, cross_proof=proof)
    assert result["allowed"] is False
    assert result["reason"] == "POST_RETEST_TRIGGER_PENDING"


def test_rejects_retest_not_on_latest_closed_candle():
    candles = _buy_frame() + [
        {"timestamp": 4500, "open": 100.8, "high": 101.5, "low": 100.6, "close": 101.3}
    ]
    result = evaluate_institutional_zone_retest(
        "BUY", candles, 100.2, 1.0, cross_proof=_cross()
    )
    assert result["allowed"] is False
    assert result["reason"] == "CROSS_ZONE_RETEST_OR_TRIGGER_NOT_CLOSED"


def test_rejects_touch_without_directional_rejection_close():
    candle = _buy_frame()
    candle[-1]["close"] = 99.8
    result = evaluate_institutional_zone_retest("BUY", candle, 100.2, 1.0, cross_proof=_cross())
    assert result["allowed"] is False
    assert result["reason"] == "RELATED_ZONE_RETEST_REJECTION_NOT_CONFIRMED"


def test_sell_accepts_symmetric_cross_and_resistance_retest():
    result = evaluate_institutional_zone_retest(
        "SELL", _sell_frame(), 100.2, 1.0, cross_proof=_cross("SELL"),
        max_cross_distance_atr=0.05,
    )
    assert result["allowed"] is True
    assert result["selected_anchor"] == "INSTITUTIONAL_ZONE"


def test_rejects_side_mismatch():
    result = evaluate_institutional_zone_retest("SELL", _sell_frame(), 100.2, 1.0, cross_proof=_cross("BUY"))
    assert result["allowed"] is False


def test_cross_band_retest_uses_same_atr_touch_tolerance_as_analyzer():
    proof = _cross()
    proof["zone"].update({"low": 100.6, "high": 100.8})
    proof["retest_anchor"] = "CROSS_RETEST"
    proof["retest_anchor_low"] = 100.0
    proof["retest_anchor_high"] = 100.1
    proof["cross_event_id"] = (
        "BUY:EMA9_SESSION_VWAP:1000:RETEST:3000:TRIGGER:3000:"
        "ANCHOR:CROSS_RETEST:ZONE:ob:cross-1"
    )
    candles = [
        {"timestamp": 500, "open": 99.8, "high": 100.2, "low": 99.7, "close": 100.0},
        {"timestamp": 1000, "open": 99.8, "high": 100.2, "low": 99.7, "close": 100.0},
        {"timestamp": 3000, "open": 100.2, "high": 100.4, "low": 100.15, "close": 100.3},
    ]
    result = evaluate_institutional_zone_retest(
        "BUY", candles, 100.15, 1.0, cross_proof=proof
    )
    assert result["allowed"] is True, result
    assert result["retest_anchor"] == "CROSS_RETEST"

