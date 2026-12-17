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


def test_newer_opposite_cross_invalidates_older_directional_event():
    values = np.r_[np.linspace(100, 80, 150), np.linspace(80, 180, 20), np.linspace(180, 20, 40)]
    frame = _frame(values)
    result = detect_ema50_100_cross(frame, "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "LATEST_EMA50_EMA100_EVENT_IS_OPPOSITE"
    assert result["latest_event_direction"] == "SELL"


def test_forming_last_candle_is_not_used_for_cross_confirmation():
    values = np.r_[np.linspace(100, 80, 110), np.linspace(80, 180, 9)]
    frame = _frame(values)
    now_ms = int(frame.timestamp.iloc[-1] + 100_000)
    result = detect_ema50_100_cross(frame, "BUY", now_ms=now_ms)
    assert result["status"] in {"WAIT", "CONFIRMED"}
    if result["status"] == "CONFIRMED":
        assert result["cross_timestamp"] < frame.timestamp.iloc[-1]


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


def test_unified_authorization_requires_entry_ready_event():
    ok, reason, auth = authorize_analysis({
        "symbol": "BTCUSDT", "side": "BUY", "decision_setup_type": "ACCEPTANCE_CONTINUATION",
        "decision_state": "ENTRY_READY", "event_id": "evt-1",
    })
    assert ok is True
    assert reason == "authorized_existing_execution_path"
    assert auth.strategy == INSTITUTIONAL_PRICE_ACTION
    assert auth.authority == "UNIFIED_ENTRY_AUTHORITY"


def test_golden_cross_outside_strong_zone_is_invalidated(monkeypatch):
    frame = _frame(np.r_[np.linspace(100, 80, 110), np.linspace(80, 180, 6)])
    cross_ts = int(frame.timestamp.iloc[110])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-outside",
        "direction": "BUY", "cross_age_bars": 2,
    })
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 10, "high": 20, "strength": 9,
    }])
    assert result["state"] == OpportunityState.INVALIDATED.value
    assert result["reason"] == "CROSS_OUTSIDE_STRONG_INSTITUTIONAL_ZONE"


def test_golden_cross_compares_all_valid_zones_before_selection(monkeypatch):
    frame = _frame(np.r_[np.linspace(100, 80, 110), np.linspace(80, 84, 6)])
    cross_ts = int(frame.timestamp.iloc[110])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-rank",
        "direction": "BUY", "cross_age_bars": 2,
    })
    result = evaluate_golden_cross_setup(frame, "BUY", [
        {"kind": "DEMAND", "zone_id": "weak", "low": 79.5, "high": 80.4,
         "strength": 9, "fresh": True, "test_count": 0},
        {"kind": "DEMAND", "zone_id": "strong", "low": 79.6, "high": 80.3,
         "strength": 9, "fresh": True, "test_count": 0,
         "displacement_confirmed": True, "bos_confirmed": True,
         "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
         "volume_confirmed": True, "volume_direction": "BULLISH",
         "higher_timeframe_aligned": True, "opposing_room_confirmed": True},
    ])
    assert result["zone"]["zone_id"] == "strong"


def test_golden_cross_inside_zone_retest_and_momentum_reaches_entry_ready(monkeypatch):
    values = np.r_[np.linspace(100, 80, 110), [81, 82, 84, 86, 88, 90]]
    frame = _frame(values)
    cross_ts = int(frame.timestamp.iloc[110])
    zone_low, zone_high = 80.5, 82.5
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-ready",
        "direction": "BUY", "cross_age_bars": 2,
    })
    monkeypatch.setattr(ies, "_momentum", lambda x: {
        "macd": 1.0, "macd_signal": 0.5, "macd_histogram": 1.0, "macd_direction": "BULLISH",
        "tsi": 20.0, "tsi_signal": 10.0, "tsi_direction": "BULLISH",
    })
    monkeypatch.setattr(ies, "_adx", lambda x: 30.0)
    frame.loc[111, "low"] = 81.0
    frame.loc[111, "high"] = 83.5
    frame.loc[111, "close"] = 83.0
    frame.loc[111, "volume"] = 250.0
    frame.loc[frame.index[-1], "volume"] = 250.0
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": zone_low, "high": zone_high,
        "strength": 9, "fresh": True, "test_count": 0,
        "displacement_confirmed": True, "bos_confirmed": True,
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
    }])
    assert result["state"] == OpportunityState.ENTRY_READY.value
    assert result["cross"]["cross_event_id"] == "cross-ready"
    assert result["zone_event_id"]
    assert result["zone_quality"]["status"] == "VALID"
    assert result["zone_quality"]["score"] >= 70
    assert all(result["confirmations"].values())


def test_golden_cross_retest_failure_never_becomes_entry_ready(monkeypatch):
    frame = _frame(np.r_[np.linspace(100, 80, 110), np.linspace(84, 95, 6)])
    cross_ts = int(frame.timestamp.iloc[110])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts, "cross_event_id": "cross-no-retest",
        "direction": "BUY", "cross_age_bars": 2,
    })
    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", lambda *args, **kwargs: {
        "status": "VALID", "score": 90, "classification": "STRONG INSTITUTIONAL ZONE",
    })
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 83.5, "high": 84.5, "strength": 9,
    }])
    assert result["state"] == OpportunityState.WAITING_FOR_RETEST.value
    assert result["reason"] == "RETEST_FAILED_OR_PENDING"


def test_strategy_contract_has_no_third_entry_strategy():
    assert strategy_for_setup("INSTITUTIONAL_GOLDEN_CROSS") == INSTITUTIONAL_ZONE_GOLDEN_CROSS
    assert strategy_for_setup("LIQUIDITY_SWEEP_REVERSAL") == INSTITUTIONAL_PRICE_ACTION
    assert strategy_for_setup("EARLY_CROSS_CONTINUATION") == INSTITUTIONAL_ZONE_GOLDEN_CROSS
    assert strategy_for_setup("EMA9_VWAP_STANDALONE") == "NONE"
