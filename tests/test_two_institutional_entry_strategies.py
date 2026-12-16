import numpy as np
import pandas as pd
import institutional_entry_system as ies
import zone_quality_evaluator

from institutional_entry_system import (
    INSTITUTIONAL_PRICE_ACTION,
    INSTITUTIONAL_ZONE_GOLDEN_CROSS,
    OpportunityState,
    authorize_analysis,
    detect_ema50_100_cross,
    evaluate_zone_score,
    normalize_analysis,
    strategy_for_setup,
    evaluate_golden_cross_setup,
)


def _frame(values, *, now_ms=None):
    ts = np.arange(len(values), dtype=np.int64) * 900_000
    values = np.asarray(values, dtype=float)
    return pd.DataFrame({
        "timestamp": ts, "open": values, "high": values + 0.5,
        "low": values - 0.5, "close": values, "volume": np.full(len(values), 100.0),
    })


def test_setup_types_collapse_to_exactly_two_strategies():
    assert strategy_for_setup("EARLY_CROSS_CONTINUATION") == INSTITUTIONAL_ZONE_GOLDEN_CROSS
    assert strategy_for_setup("LIQUIDITY_SWEEP_REVERSAL") == INSTITUTIONAL_PRICE_ACTION
    assert strategy_for_setup("TREND_CONTINUATION_RETEST") == INSTITUTIONAL_PRICE_ACTION
    assert strategy_for_setup("unknown") == "NONE"


def test_cross_requires_a_closed_ema50_ema100_event():
    values = np.r_[np.linspace(100, 80, 110), np.linspace(80, 180, 6)]
    frame = _frame(values)
    result = detect_ema50_100_cross(frame, "BUY", now_ms=int(frame.timestamp.iloc[-1] + 900_000))
    assert result["strategy"] == INSTITUTIONAL_ZONE_GOLDEN_CROSS
    assert result["status"] == "CONFIRMED"
    assert result["cross_event_id"]


def test_active_ema_regime_can_use_cross_older_than_48_bars():
    values = np.r_[np.linspace(100, 80, 110), np.linspace(80, 180, 140)]
    frame = _frame(values)
    result = detect_ema50_100_cross(frame, "BUY", max_age_bars=len(frame))
    assert result["status"] == "CONFIRMED"
    assert result["cross_age_bars"] > 48
    assert result["ema50"] > result["ema100"]


def test_forming_last_candle_is_not_used_for_cross_confirmation():
    values = np.r_[np.linspace(100, 80, 110), np.linspace(80, 180, 9)]
    frame = _frame(values)
    now_ms = int(frame.timestamp.iloc[-1] + 100_000)
    result = detect_ema50_100_cross(frame, "BUY", now_ms=now_ms)
    assert result["status"] in {"WAIT", "CONFIRMED"}
    if result["status"] == "CONFIRMED":
        assert result["cross_timestamp"] < frame.timestamp.iloc[-1]


def test_newer_opposing_ema_cross_supersedes_older_directional_cross():
    values = np.r_[
        np.linspace(100, 70, 130),
        np.linspace(70, 110, 80),
        np.linspace(110, 60, 80),
    ]
    frame = _frame(values)
    buy = detect_ema50_100_cross(frame, "BUY")
    sell = detect_ema50_100_cross(frame, "SELL")
    assert buy["status"] == "WAIT"
    assert buy["reason"] == "LATEST_EMA50_EMA100_CROSS_OPPOSES_DIRECTION"
    assert sell["status"] == "CONFIRMED"
    assert sell["direction"] == "SELL"


def test_zone_score_uses_auditable_institutional_bands():
    zone = {
        "strength": 8, "displacement_confirmed": True, "bos_confirmed": True,
        "liquidity_sweep_confirmed": True, "volume_confirmed": True, "fresh": True,
        "retest_confirmed": True, "mitigation_count": 0, "distance_atr": 0.4,
    }
    score = evaluate_zone_score(zone)
    assert score["score"] == 100
    assert score["classification"] == "STRONG INSTITUTIONAL ZONE"
    assert sum(score["points"].values()) == score["score"]


def test_watchlist_normalization_is_transparent_and_non_executable():
    row = normalize_analysis({
        "symbol": "BTCUSDT", "side": "BUY", "decision_setup_type": "LIQUIDITY_SWEEP_REVERSAL",
        "decision_state": "WAITING_FOR_RETEST", "decision_reason": "post_mss_retest_pending",
    })
    assert row["strategy"] == INSTITUTIONAL_PRICE_ACTION
    assert row["opportunity_state"] == OpportunityState.WAITING_FOR_RETEST.value
    assert row["rejection_reason"] == "post_mss_retest_pending"


def test_unified_authorization_accepts_both_independent_strategy_families():
    ok, reason, auth = authorize_analysis({
        "symbol": "BTCUSDT", "side": "BUY", "decision_setup_type": "INSTITUTIONAL_GOLDEN_CROSS",
        "decision_state": "ENTRY_READY", "event_id": "evt-1",
    })
    assert ok is True
    assert reason == "authorized_existing_execution_path"
    assert auth.strategy == INSTITUTIONAL_ZONE_GOLDEN_CROSS
    assert auth.authority == "UNIFIED_ENTRY_AUTHORITY"

    ok, reason, auth = authorize_analysis({
        "symbol": "BTCUSDT", "side": "BUY", "decision_setup_type": "ACCEPTANCE_CONTINUATION",
        "decision_state": "ENTRY_READY", "event_id": "evt-2",
    })
    assert ok is True
    assert reason == "authorized_existing_execution_path"
    assert auth.strategy == INSTITUTIONAL_PRICE_ACTION
    assert auth.event_id == "evt-2"


def test_golden_cross_outside_strong_zone_is_invalidated(monkeypatch):
    frame = _frame(np.r_[np.linspace(100, 80, 110), np.linspace(80, 180, 6)])
    cross_ts = int(frame.timestamp.iloc[110])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-outside",
        "direction": "BUY", "cross_age_bars": 2, "ema50": 90.0, "ema100": 89.0,
    })
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 10, "high": 20, "strength": 9,
    }])
    assert result["state"] == OpportunityState.INVALIDATED.value
    assert result["reason"] == "NO_CAUSAL_QUALIFIED_INSTITUTIONAL_ZONE"


def test_golden_cross_inside_zone_retest_and_momentum_reaches_entry_ready(monkeypatch):
    values = np.r_[np.linspace(100, 80, 110), [81, 82, 83]]
    frame = _frame(values)
    cross_ts = int(frame.timestamp.iloc[110])
    zone_low, zone_high = 80.5, 82.5
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-ready",
        "direction": "BUY", "cross_age_bars": 2, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(ies, "_momentum", lambda x: {
        "macd": 1.0, "macd_histogram": 1.0, "macd_direction": "BULLISH",
        "tsi": 20.0, "tsi_direction": "BULLISH",
    })
    monkeypatch.setattr(ies, "_adx", lambda x: 30.0)
    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", lambda *args, **kwargs: {
        "status": "VALID", "score": 90, "classification": "STRONG INSTITUTIONAL ZONE",
    })
    # Closed candle 111 breaks above the demand zone; candle 112 retests it
    # and closes bullish back above the zone. The retest is the latest candle.
    frame.loc[111, ["open", "low", "high", "close"]] = [82.7, 82.6, 83.5, 83.0]
    frame.loc[112, ["open", "low", "high", "close"]] = [82.0, 81.8, 83.5, 83.0]
    frame.loc[111, "volume"] = 250.0
    frame.loc[112, "volume"] = 250.0
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": zone_low, "high": zone_high,
        "strength": 9, "fresh": True,
    }])
    assert result["state"] == OpportunityState.ENTRY_READY.value
    assert result["cross"]["cross_event_id"] == "cross-ready"
    assert result["zone_event_id"]
    assert result["confirmations"]["entry_allowed"] is True


def test_golden_cross_missing_zone_freshness_is_not_inferred(monkeypatch):
    values = np.r_[np.linspace(100, 80, 110), [81, 82, 83]]
    frame = _frame(values)
    cross_ts = int(frame.timestamp.iloc[110])
    zone_low, zone_high = 80.5, 82.5
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-unknown-freshness",
        "direction": "BUY", "cross_age_bars": 2, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(ies, "_momentum", lambda x: {
        "macd": 1.0, "macd_histogram": 1.0, "macd_direction": "BULLISH",
        "tsi": 20.0, "tsi_direction": "BULLISH",
    })
    monkeypatch.setattr(ies, "_adx", lambda x: 30.0)
    # This fixture deliberately provides no test-count, touch-count, fresh flag,
    # or zone-formation timestamp. The evaluator's freshness component must
    # therefore award zero points instead of inferring freshness from the cross.
    captured = {}
    real_evaluate_zone_quality = zone_quality_evaluator.evaluate_zone_quality

    def capture_quality(side, candidate, *args, **kwargs):
        captured["candidate"] = dict(candidate)
        return real_evaluate_zone_quality(side, candidate, *args, **kwargs)

    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", capture_quality)
    frame.loc[111, ["open", "low", "high", "close"]] = [82.7, 82.6, 83.5, 83.0]
    frame.loc[112, ["open", "low", "high", "close"]] = [82.0, 81.8, 83.5, 83.0]
    frame.loc[111, "volume"] = 250.0
    frame.loc[112, "volume"] = 250.0
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": zone_low, "high": zone_high,
        "strength": 9, "displacement_confirmed": True, "bos_confirmed": True,
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
    }])
    assert "fresh" not in captured["candidate"]
    assert captured["candidate"]["formation_timestamp"] is None
    assert result["state"] == OpportunityState.ENTRY_READY.value
    assert result["entry_mode"] == "EARLY_SCALP"
    assert result["zone_quality"]["evidence"]["zone_freshness"]["points"] == 0


def test_golden_cross_retest_failure_never_becomes_entry_ready(monkeypatch):
    frame = _frame(np.r_[np.linspace(100, 80, 110), np.linspace(84, 95, 6)])
    cross_ts = int(frame.timestamp.iloc[110])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-no-retest",
        "direction": "BUY", "cross_age_bars": 2, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", lambda *args, **kwargs: {
        "status": "VALID", "score": 90, "classification": "STRONG INSTITUTIONAL ZONE",
    })
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 83.5, "high": 84.5, "strength": 9,
    }])
    assert result["state"] == OpportunityState.WAITING_FOR_RETEST.value
    assert result["reason"] in {"WAITING_FOR_DIRECTIONAL_ZONE_BREAKOUT", "RETEST_FAILED_OR_PENDING"}


def test_strategy_contract_has_no_third_entry_strategy():
    assert strategy_for_setup("INSTITUTIONAL_GOLDEN_CROSS") == INSTITUTIONAL_ZONE_GOLDEN_CROSS
    assert strategy_for_setup("LIQUIDITY_SWEEP_REVERSAL") == INSTITUTIONAL_PRICE_ACTION
    assert strategy_for_setup("EARLY_CROSS_CONTINUATION") == INSTITUTIONAL_ZONE_GOLDEN_CROSS
    assert strategy_for_setup("EMA9_VWAP_STANDALONE") == "NONE"


def _zone_eval_frame():
    values = np.r_[np.linspace(100, 80, 110), [81, 82, 83]]
    frame = _frame(values)
    frame.loc[111, ["open", "low", "high", "close"]] = [82.7, 81.8, 83.5, 83.2]
    frame.loc[112, ["open", "low", "high", "close"]] = [82.0, 81.7, 83.5, 83.1]
    return frame


def test_zone_can_form_after_cross_without_cross_candle_overlap(monkeypatch):
    frame = _zone_eval_frame()
    cross_ts = int(frame.timestamp.iloc[105])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-later-zone",
        "direction": "BUY", "cross_age_bars": 7, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(ies, "_momentum", lambda x: {
        "macd_direction": "BULLISH", "macd_histogram": 0.1, "tsi_direction": "BEARISH",
        "macd": 1.0, "tsi": -1.0,
    })
    monkeypatch.setattr(ies, "_adx", lambda x: 12.0)
    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", lambda *args, **kwargs: {
        "status": "VALID", "score": 80, "classification": "STRONG BULLISH",
    })
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 80.5, "high": 82.5,
        "zone_id": "zone-after-cross", "formation_timestamp": int(frame.timestamp.iloc[110]),
    }])
    assert result["state"] == OpportunityState.ENTRY_READY.value
    assert result["entry_mode"] == "TREND_RETEST"


def test_moderate_zone_can_trigger_early_scalp_without_adx_or_volume_veto(monkeypatch):
    frame = _zone_eval_frame()
    frame.loc[112, "volume"] = 50.0
    cross_ts = int(frame.timestamp.iloc[105])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-scalp",
        "direction": "BUY", "cross_age_bars": 8, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(ies, "_momentum", lambda x: {
        "macd_direction": "BULLISH", "macd_histogram": 0.1, "tsi_direction": "BULLISH",
        "macd": 1.0, "tsi": 20.0,
    })
    monkeypatch.setattr(ies, "_adx", lambda x: 12.0)
    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", lambda *args, **kwargs: {
        "status": "VALID", "score": 60, "classification": "MODERATE BULLISH",
        "trade_quality": "SCALP_QUALITY",
    })
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 80.5, "high": 82.5,
        "zone_id": "moderate-scalp", "formation_timestamp": int(frame.timestamp.iloc[110]),
    }])
    assert result["state"] == OpportunityState.ENTRY_READY.value
    assert result["entry_mode"] == "EARLY_SCALP"
    assert result["confirmations"]["entry_allowed"] is True
    assert result["confirmations"]["adx_supportive"] is False
    assert result["confirmations"]["volume_supportive"] is False


def test_both_macd_and_tsi_opposing_are_advisory_not_entry_blockers(monkeypatch):
    frame = _zone_eval_frame()
    cross_ts = int(frame.timestamp.iloc[105])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-opposed",
        "direction": "BUY", "cross_age_bars": 8, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(ies, "_momentum", lambda x: {
        "macd_direction": "BEARISH", "macd_histogram": -0.1, "tsi_direction": "BEARISH",
        "macd": -1.0, "tsi": -20.0,
    })
    monkeypatch.setattr(ies, "_adx", lambda x: 20.0)
    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", lambda *args, **kwargs: {
        "status": "VALID", "score": 60, "classification": "MODERATE BULLISH",
        "trade_quality": "SCALP_QUALITY",
    })
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 80.5, "high": 82.5, "zone_id": "opposed-scalp",
        "formation_timestamp": int(frame.timestamp.iloc[110]),
    }])
    assert result["state"] == OpportunityState.ENTRY_READY.value
    assert result["confirmations"]["opposing_momentum"] is True
    assert result["confirmations"]["entry_allowed"] is True
    assert result["momentum_assessment"]["grade"] == "WEAK"
    assert result["momentum_assessment"]["entry_blocking"] is False


def test_evaluator_requests_full_closed_history_for_active_ema_regime(monkeypatch):
    frame = _zone_eval_frame()
    seen = {}
    def detector(*args, **kwargs):
        seen.update(kwargs)
        return {"status": "WAIT", "reason": "NO_FRESH_EMA50_EMA100_CROSS"}
    monkeypatch.setattr(ies, "detect_ema50_100_cross", detector)
    result = evaluate_golden_cross_setup(frame, "BUY", [])
    assert seen["max_age_bars"] == len(frame)
    assert result["state"] == OpportunityState.NEAR_SETUP.value
