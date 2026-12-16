from entry_readiness_diagnostics import evaluate_entry_readiness

def base(**overrides):
    values = dict(setup_type="INSTITUTIONAL_GOLDEN_CROSS", event_id="cross-1",
        cross={"status":"CONFIRMED","cross_event_id":"cross-1"},
        zone={"zone_id":"z1","status":"VALID"}, retest_confirmed=False,
        rejection_confirmed=False, confirmations={"macd":True,"tsi":False},
        adx=24, volume_ratio=1.2, distance_atr=.8, cross_age_bars=2,
        data_quality="VALID_CLOSED_CANDLES", decision_state="WAITING_FOR_RETEST",
        entry_authorized=False)
    values.update(overrides)
    return evaluate_entry_readiness(**values)

def test_cross_without_retest_has_partial_score_and_blocker():
    result=base()
    assert 0 < result["score"] < 100
    assert result["evidence"]["setup_event"] == "CONFIRMED"
    assert "Retest is not confirmed" in result["blockers"]

def test_zone_quality_does_not_change_readiness():
    a=base(zone={"zone_id":"z","status":"VALID","quality_score":10})
    b=base(zone={"zone_id":"z","status":"VALID","quality_score":100})
    assert a["score"] == b["score"]

def test_strong_zone_without_cross_does_not_create_setup_event():
    result=base(event_id=None,cross={"status":"WAIT"},setup_type="UNKNOWN",
        zone={"zone_id":"z","status":"VALID","quality_score":100})
    assert result["points"]["setup_event"] == 0
    assert result["score"] < 100

def test_high_score_never_authorizes_without_existing_authority():
    result=base(retest_confirmed=True,rejection_confirmed=True,
        confirmations={"macd":True,"tsi":True},entry_authorized=False)
    assert result["score"] >= 80
    assert result["entry_authorized"] is False
    assert "CANNOT AUTHORIZE" in result["authority_note"]

def test_explicit_authority_is_reported_but_not_derived_from_score():
    result=base(entry_authorized=True,decision_state="ENTRY_READY")
    assert result["entry_authorized"] is True
    assert result["authority_state"] == "ENTRY_READY"

def test_missing_zone_identity_is_a_blocker():
    result=base(zone={"low":10,"high":11,"status":"VALID"})
    assert result["points"]["valid_zone_identity"] == 0

def test_no_sources_returns_none_not_fake_zero():
    result=evaluate_entry_readiness()
    assert result["score"] is None
    assert result["status"] == "INSUFFICIENT DATA"

def test_invalid_zone_cannot_score_valid_identity():
    result=base(zone={"zone_id":"z","status":"INVALIDATED"})
    assert result["points"]["valid_zone_identity"] == 0

def test_diagnostics_do_not_mutate_input_zone():
    zone={"zone_id":"z","status":"VALID","quality_score":99}
    before=dict(zone)
    base(zone=zone)
    assert zone == before

def test_unknown_zone_lifecycle_is_not_counted_as_valid():
    result=base(zone={"zone_id":"z","status":"UNKNOWN"})
    assert result["points"]["valid_zone_identity"] == 0
