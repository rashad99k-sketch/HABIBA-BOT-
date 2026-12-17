from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def test_watchlist_renders_canonical_golden_cross_lifecycle():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert 'const goldenCross = w.golden_cross || {{}};' in source
    assert 'goldenCrossData.cross_event_id' in source
    assert 'GOLDEN CROSS DETECTED · MONITORING ZONE' in source
    assert 'CROSS + ZONE + RETEST CONFIRMED' in source
    assert '"INSTITUTIONAL_GOLDEN_CROSS": {{label:"EMA50 / EMA100 GOLDEN CROSS"' in source
    assert '"LIQUIDITY_SWEEP_REVERSAL": {{label:"LIQUIDITY SWEEP REVERSAL"' in source
    assert '"FAILED_AUCTION_REVERSAL": {{label:"FAILED AUCTION REVERSAL"' in source
    assert '"TREND_CONTINUATION_RETEST": {{label:"TREND CONTINUATION"' in source
    assert 'ACTIVE SETUP · ${{activeStrategy.label}}' in source
    assert 'ENTRY STRATEGY: EMA50/EMA100 GOLDEN CROSS' not in source
    assert 'EMA50/EMA100: ranking context only · not an entry gate' not in source


def test_watchlist_zone_color_requires_strong_quality_and_respects_direction():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert 'zoneScore >= 70' in source
    assert 'zoneSide === "BUY" ? "#14532d" : "#7f1d1d"' in source
    assert 'zoneInvalid' in source
    assert 'QUALITY NOT CONFIRMED' in source


def test_bridge_preserves_cross_monitoring_states_without_authorizing_entry():
    source = (ROOT / "ggp_institutional_bridge.py").read_text(encoding="utf-8")
    assert '_gc_state == "WAITING_FOR_RETEST"' in source
    assert '_gc_state == "RETEST_CONFIRMED"' in source
    assert '_gc_state in {"INVALIDATED", "EXPIRED"}' in source
    assert '"golden_cross": (' in source
    assert '"🎯" if golden_cross.get("state") == "ENTRY_READY"' in source
    assert '"⛔" if str(golden_cross.get("state") or "").upper() in {"INVALIDATED", "EXPIRED"} else' in source
    assert '"⚡" if (golden_cross.get("cross") or {}).get("status") == "CONFIRMED" else "⚪"' in source


def test_invalidated_or_expired_cross_takes_icon_priority_over_confirmed_cross():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert 'const goldenCrossInvalid = goldenCrossState.includes("INVALID") || goldenCrossState === "EXPIRED" ||' in source
    assert 'goldenCrossQuality.invalidated === true' in source
    assert 'const goldenCrossIcon = goldenCrossInvalid ? "⛔" :' in source
    assert '["INVALIDATED", "EXPIRED"].includes(String(goldenCrossZone.invalidation_status || "").toUpperCase())' in source


def test_missing_or_unqualified_zones_are_not_colored_as_strong():
    source = (ROOT / "ggp_institutional_bridge.py").read_text(encoding="utf-8")
    assert '"color": "#475569",' in source
    assert 'strong = not invalid and np.isfinite(score) and score >= 70 and "STRONG" in classification' in source
    assert '"#14532d" if strong and side == "BUY"' in source
    assert '"#7f1d1d" if strong and side == "SELL"' in source
