from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def test_watchlist_renders_each_assessed_zone_with_score_and_evidence():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert "const assessedZones = Array.isArray(w.watchlist_zones)" in source
    assert "zone.quality_score" in source
    assert "Object.entries(zone.evidence || {{}})" in source
    assert "UNRATED" in source
    assert "zone.warnings" in source


def test_bridge_publishes_zone_assessments_for_both_sides_without_entry_gate_coupling():
    source = (ROOT / "ggp_institutional_bridge.py").read_text(encoding="utf-8")
    assert "_watchlist_zone_assessments(context, side, closed)" in source
    assert '"watchlist_zones": watchlist_zones' in source
    assert 'selected["watchlist_zones"] = (' in source
    assert 'best["watchlist_zones"] = (' in source
    assert "def _best_watchlist_zone" in source
    assert "evaluate_watchlist_zone_quality(" in source


def test_missing_assessment_is_not_rendered_as_zero_or_strong_color():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert 'scored ? score + "/100" : "UNRATED"' in source
    assert 'zone.color || "#475569"' in source


def test_null_quality_score_remains_unrated_instead_of_becoming_zero():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert 'rawScore === null || rawScore === undefined || rawScore === ""' in source
    assert 'Number.NaN : Number(rawScore)' in source


def test_watchlist_distinguishes_cross_lifecycle_entry_gate_and_observational_zone_rank():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert "Cross candle:" in source
    assert "crossAgeLabel" in source
    assert "crossAgeRaw >= 0" in source
    assert 'Age: ${{crossAgeLabel}}' in source
    assert "Zone Quality:" in source
    assert "READINESS " in source
    assert "readinessScoreText" in source
    assert "Opportunity: " in source
    assert "HISTORICAL RETEST" in source
    assert 'toFixed(2) + "/100"' in source
    assert 'toFixed(2) + "/10"' not in source
    assert "WATCHLIST ZONE RANKING" in source
    assert "NOT ENTRY AUTHORIZATION" in source



def test_entry_readiness_display_does_not_fallback_to_generic_decision_score():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert "w.entry_readiness_score ?? w.score" not in source
    assert "readinessScore === null || readinessScore === undefined" in source
    assert "entry_readiness_blockers" in source
    assert "entry_authorization" in source

def test_bridge_publishes_diagnostics_separately_from_authority():
    source = (ROOT / "ggp_institutional_bridge.py").read_text(encoding="utf-8")
    assert "evaluate_entry_readiness(" in source
    assert '"entry_readiness_score": _readiness.get("score")' in source
    assert '"source": "EXISTING_ENTRY_AUTHORITY"' in source
    assert "_existing_authority" in source
