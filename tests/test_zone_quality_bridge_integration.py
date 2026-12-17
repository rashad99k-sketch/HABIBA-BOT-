"""End-to-end regression for crossover quality at analyze_symbol boundary."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import ggp_institutional_bridge as bridge


class _Decision:
    def __init__(self, *, setup="EARLY_CROSS_CONTINUATION", side="BUY",
                 state="ENTRY_READY", origin_ts=0, retest_ts=0):
        self.state = state
        self.setup_type = setup
        self.side = side
        self.reason = "ENGINE_READY"
        self.evidence = ("fresh_engine_event", "zone_retest:ORDER_BLOCK")
        self.rejection_reasons = ()
        self.event_id = "decision-event-1"
        self.origin_timestamp = origin_ts
        self.retest_timestamp = retest_ts
        self.invalidation_level = 99.0
        self.structural_stop = 98.5
        self.score = 90.0

    def to_dict(self):
        return {
            "state": self.state, "setup_type": self.setup_type, "side": self.side,
            "reason": self.reason, "evidence": list(self.evidence),
            "rejection_reasons": list(self.rejection_reasons),
            "event_id": self.event_id, "origin_timestamp": self.origin_timestamp,
            "retest_timestamp": self.retest_timestamp,
            "invalidation_level": self.invalidation_level,
            "structural_stop": self.structural_stop, "score": self.score,
        }


def _market_frame():
    ts = [1_800_000_000_000 + i * 900_000 for i in range(60)]
    rows = []
    for stamp in ts:
        rows.append({"timestamp": stamp, "open": 100.0, "high": 100.3,
                     "low": 99.7, "close": 100.0, "volume": 1000.0})
    # The cross candle is deliberately weak; the retest candle itself is a
    # valid touch + bullish close, so quality—not missing retest—must reject.
    rows[-2].update({"open": 100.0, "high": 100.2, "low": 99.9, "close": 100.1})
    rows[-1].update({"open": 100.0, "high": 100.5, "low": 99.8, "close": 100.4})
    return pd.DataFrame(rows), ts


def _patch_analyzer(monkeypatch, decision, cross_result, support_resistance=None, context_overrides=None):
    frame, ts = _market_frame()
    regime = SimpleNamespace(state="TREND", direction="BULLISH")
    liquidity = SimpleNamespace(event="NONE", direction="UNKNOWN", level=None,
                                confidence=0.0, reasons=[])
    context = {
        "price": 100.4, "atr": 1.0, "regime": regime,
        "structure": {"bos": None, "choch": None, "mss": None,
                      "confirmed": False, "swing_high": None, "swing_low": None},
        "liquidity": liquidity, "order_block": {
            "low": 99.9, "high": 100.2, "strength": 8.0, "distance_atr": 0.1,
            "validation": {"valid": True, "status": "VALID", "fill_pct": 0.0},
        }, "fvg": None,
        "golden_zone": {}, "support_resistance": support_resistance or {"supports": [], "resistances": []},
        "support_resistance_aligned": False, "volume_ratio": 1.0,
        "volume_confirmed": False,
    }
    fake_engine = SimpleNamespace(analyze=lambda *args, **kwargs: _Decision(
        setup="REVERSAL_ENGINE", state="WAITING_FOR_CONFIRMATION"
    ))
    monkeypatch.setattr(bridge, "validate_closed_frame",
                        lambda data, **kwargs: data.reset_index(drop=True))
    if context_overrides:
        context.update(context_overrides)
    monkeypatch.setattr(bridge, "_build_context", lambda *args, **kwargs: context)
    monkeypatch.setattr(bridge, "REVERSAL", fake_engine)
    monkeypatch.setattr(bridge, "CONTINUATION", fake_engine)
    monkeypatch.setattr(bridge, "AUTHORITY",
                        SimpleNamespace(decide=lambda *args, **kwargs: decision))
    monkeypatch.setattr(bridge, "evaluate_early_institutional_cross",
                        lambda *args, **kwargs: cross_result)
    monkeypatch.setattr(bridge, "evaluate_institutional_zone_retest",
                        lambda *args, **kwargs: {"allowed": True, "status": "ACCEPT",
                                                 "reason": "CROSS_RETEST_CONFIRMED"})
    monkeypatch.setattr(bridge, "evaluate_opposing_zone_guard",
                        lambda *args, **kwargs: {"status": "CLEAR"})
    monkeypatch.setattr(bridge, "build_location_context", lambda *args, **kwargs: {})
    monkeypatch.setattr(bridge, "apply_opposing_zone_wait",
                        lambda state, reason, guard: (state, reason))
    monkeypatch.setattr(bridge, "_atr", lambda *args, **kwargs: 1.0)
    monkeypatch.setattr(bridge, "_adx", lambda *args, **kwargs: 20.0)
    monkeypatch.setattr(bridge, "_fvg_matches_side", lambda *args, **kwargs: False)
    monkeypatch.setattr(bridge, "_sniper_evidence_matches_side",
                        lambda *args, **kwargs: False)
    monkeypatch.setattr(bridge, "build_intelligence_decision", lambda **kwargs:
                        SimpleNamespace(to_dict=lambda: {
                            "mode": "TEST", "entry_behavior": "WAIT",
                            "confidence": 0.0, "reason_codes": [],
                            "reference_low": None, "reference_high": None,
                        }))
    monkeypatch.setattr(bridge, "classify_price_pattern", lambda *args, **kwargs: {})
    return frame, ts


def test_golden_cross_zone_collection_keeps_all_directional_candidates():
    context = {
        "order_block": {"low": 99.0, "high": 100.0, "strength": 8},
        "order_blocks": [
            {"zone_id": "ob-2", "low": 98.0, "high": 99.0},
            {"zone_id": "ob-3", "low": 97.0, "high": 98.0},
        ],
        "support_resistance": {
            "supports": [{"low": 96.0, "high": 97.0, "strength": 7}],
            "resistances": [{"low": 102.0, "high": 103.0}],
        },
    }
    zones = bridge._golden_cross_zone_candidates(context, "BUY")
    assert len(zones) == 3
    assert {zone["kind"] for zone in zones} == {"ORDER_BLOCK"}
    sell_zones = bridge._golden_cross_zone_candidates(context, "SELL")
    assert len(sell_zones) == 3
    assert {zone["kind"] for zone in sell_zones} == {"ORDER_BLOCK"}


def test_analyze_symbol_keeps_legacy_early_cross_non_executable(monkeypatch):
    frame, ts = _market_frame()
    decision = _Decision(origin_ts=ts[-2], retest_ts=ts[-1])
    cross = {
        "status": "ACCEPT", "cross_event_id": "cross-identity-1",
        "cross_timestamp": ts[-2], "retest_timestamp": ts[-1],
        "volume_ratio": 1.0,
        "zone": {"zone_id": "zone-1", "low": 99.9, "high": 100.2,
                 "formation_timestamp": ts[-10], "touch_count": 0, "fresh": True},
    }
    _patch_analyzer(monkeypatch, decision, cross)
    result = bridge.analyze_symbol("TEST/USDT:USDT", "BUY", frame)

    assert result["decision_setup_type"] == "EARLY_CROSS_CONTINUATION"
    assert result["decision_state"] != bridge.DecisionState.ENTRY_READY.value
    assert result["early_cross"]["status"] == "NOT_USED"


def test_analyze_symbol_does_not_apply_crossover_quality_to_independent_setup(monkeypatch):
    frame, ts = _market_frame()
    decision = _Decision(setup="LIQUIDITY_SWEEP_REVERSAL",
                         origin_ts=ts[-3], retest_ts=ts[-2])
    cross = {"status": "NOT_EVALUATED"}
    _patch_analyzer(monkeypatch, decision, cross)
    result = bridge.analyze_symbol("TEST/USDT:USDT", "BUY", frame)

    assert result["decision_setup_type"] == "LIQUIDITY_SWEEP_REVERSAL"
    assert result["zone_retest_gate"]["mode"] == "INDEPENDENT_SETUP"
    assert result["early_cross"]["status"] == "NOT_USED"


def test_golden_cross_does_not_accept_generic_support_resistance_as_institutional_zone(monkeypatch):
    from institutional_entry_system import evaluate_golden_cross_setup, OpportunityState
    import institutional_entry_system as ies
    import zone_quality_evaluator

    values = np.r_[np.linspace(100, 80, 110), [81, 82, 83]]
    frame = pd.DataFrame({
        "timestamp": np.arange(len(values), dtype=np.int64) * 900_000,
        "open": values, "high": values + 0.5, "low": values - 0.5,
        "close": values, "volume": np.full(len(values), 100.0),
    })
    cross_ts = int(frame.timestamp.iloc[110])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts,
        "cross_event_id": "generic-support-must-not-authorize",
        "direction": "BUY", "cross_age_bars": 2, "ema50": 90.0, "ema100": 89.0,
    })
    result = evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "SUPPORT", "low": 80.5, "high": 82.5,
        "strength": 10, "test_count": 0, "fresh": True,
        "displacement_confirmed": True, "bos_confirmed": True,
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
    }])
    assert result["state"] == OpportunityState.INVALIDATED.value
    assert result["reason"] == "NO_CAUSAL_QUALIFIED_INSTITUTIONAL_ZONE"


def test_golden_cross_recalculates_zone_quality_with_exact_retest(monkeypatch):
    import institutional_entry_system as ies
    import zone_quality_evaluator

    values = np.r_[np.linspace(100, 80, 110), [81, 82, 83]]
    frame = pd.DataFrame({
        "timestamp": np.arange(len(values), dtype=np.int64) * 900_000,
        "open": values, "high": values + 0.5, "low": values - 0.5,
        "close": values, "volume": np.full(len(values), 100.0),
    })
    cross_ts = int(frame.timestamp.iloc[110])
    real_evaluator = zone_quality_evaluator.evaluate_zone_quality
    calls = []

    def record_quality(side, zone, candles, **kwargs):
        calls.append(dict(kwargs.get("retest") or {}))
        return real_evaluator(side, zone, candles, **kwargs)


    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts,
        "cross_event_id": "retest-quality-cross", "direction": "BUY",
        "cross_age_bars": 2, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(ies, "_momentum", lambda x: {
        "macd": 1.0, "macd_histogram": 1.0, "macd_direction": "BULLISH",
        "tsi": 20.0, "tsi_direction": "BULLISH",
    })
    monkeypatch.setattr(ies, "_adx", lambda x: 30.0)
    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", record_quality)
    frame.loc[111, ["open", "low", "high", "close"]] = [82.7, 82.6, 83.5, 83.0]
    frame.loc[112, ["open", "low", "high", "close"]] = [82.0, 81.8, 83.5, 83.0]
    frame.loc[111, "volume"] = 250.0
    frame.loc[112, "volume"] = 250.0
    result = ies.evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 80.5, "high": 82.5, "strength": 9,
        "test_count": 0, "fresh": True,
        "displacement_confirmed": True, "bos_confirmed": True,
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
    }])
    assert len(calls) >= 2
    assert calls[-1]["timestamp"] == int(frame.timestamp.iloc[112])
    assert calls[-1]["cross_event_id"] == "retest-quality-cross"
    assert result["state"] == ies.OpportunityState.ENTRY_READY.value


def test_golden_cross_first_failed_retest_consumes_zone_without_later_reentry(monkeypatch):
    import institutional_entry_system as ies
    import zone_quality_evaluator

    values = np.r_[np.linspace(100, 80, 110), [81, 82, 83, 84]]
    frame = pd.DataFrame({
        "timestamp": np.arange(len(values), dtype=np.int64) * 900_000,
        "open": values, "high": values + 0.5, "low": values - 0.5,
        "close": values, "volume": np.full(len(values), 100.0),
    })
    cross_ts = int(frame.timestamp.iloc[110])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts,
        "cross_event_id": "failed-first-retest", "direction": "BUY",
        "cross_age_bars": 2, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", lambda *args, **kwargs: {
        "status": "VALID", "score": 90, "classification": "STRONG BULLISH",
        "evidence": {},
    })
    frame.loc[111, ["open", "low", "high", "close"]] = [82.7, 82.6, 83.5, 83.0]  # breakout
    frame.loc[112, ["open", "low", "high", "close"]] = [83.0, 81.8, 83.5, 82.0]  # first touch fails
    frame.loc[113, ["open", "low", "high", "close"]] = [82.0, 81.7, 83.5, 83.1]  # later touch rejects
    result = ies.evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 80.5, "high": 82.5, "strength": 9,
        "test_count": 0, "fresh": True,
        "displacement_confirmed": True, "bos_confirmed": True,
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
    }])
    assert result["state"] == ies.OpportunityState.INVALIDATED.value
    assert result["reason"] == "FIRST_RETEST_FAILED_ZONE_CONSUMED"


def test_golden_cross_stale_first_retest_consumes_zone(monkeypatch):
    import institutional_entry_system as ies
    import zone_quality_evaluator

    values = np.r_[np.linspace(100, 80, 110), [81, 82, 83, 84, 85]]
    frame = pd.DataFrame({
        "timestamp": np.arange(len(values), dtype=np.int64) * 900_000,
        "open": values, "high": values + 0.5, "low": values - 0.5,
        "close": values, "volume": np.full(len(values), 100.0),
    })
    cross_ts = int(frame.timestamp.iloc[110])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts,
        "cross_event_id": "stale-first-retest", "direction": "BUY",
        "cross_age_bars": 2, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", lambda *args, **kwargs: {
        "status": "VALID", "score": 90, "classification": "STRONG BULLISH",
        "evidence": {},
    })
    frame.loc[111, ["open", "low", "high", "close"]] = [83.0, 82.7, 84.5, 84.0]  # breakout
    frame.loc[112, ["open", "low", "high", "close"]] = [82.0, 81.8, 83.5, 83.0]  # first retest
    frame.loc[113, ["open", "low", "high", "close"]] = [84.0, 83.7, 84.5, 84.2]
    frame.loc[114, ["open", "low", "high", "close"]] = [84.2, 84.0, 85.0, 84.8]
    result = ies.evaluate_golden_cross_setup(frame, "BUY", [{
        "kind": "DEMAND", "low": 80.5, "high": 82.5, "strength": 9,
        "test_count": 0, "fresh": True,
        "displacement_confirmed": True, "bos_confirmed": True,
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
    }])
    assert result["state"] == ies.OpportunityState.INVALIDATED.value
    assert result["reason"] == "RETEST_CONFIRMATION_STALE_ZONE_CONSUMED"


def test_golden_cross_failed_best_zone_does_not_hide_another_valid_zone(monkeypatch):
    import institutional_entry_system as ies
    import zone_quality_evaluator

    values = np.r_[np.linspace(100, 80, 110), [82, 83, 84]]
    frame = pd.DataFrame({
        "timestamp": np.arange(len(values), dtype=np.int64) * 900_000,
        "open": values, "high": values + 0.5, "low": values - 0.5,
        "close": values, "volume": np.full(len(values), 100.0),
    })
    cross_ts = int(frame.timestamp.iloc[110])
    monkeypatch.setattr(ies, "detect_ema50_100_cross", lambda *args, **kwargs: {
        "status": "CONFIRMED", "cross_timestamp": cross_ts,
        "cross_event_id": "multiple-independent-zones", "direction": "BUY",
        "cross_age_bars": 2, "ema50": 90.0, "ema100": 89.0,
    })
    monkeypatch.setattr(ies, "_momentum", lambda x: {
        "macd": 1.0, "macd_histogram": 1.0, "macd_direction": "BULLISH",
        "tsi": 20.0, "tsi_direction": "BULLISH",
    })
    monkeypatch.setattr(ies, "_adx", lambda x: 30.0)

    def quality(side, zone, candles, **kwargs):
        # The higher-ranked zone has a failed first retest. The second zone
        # has a distinct boundary and the same candle rejects it successfully.
        score = 95 if zone.get("zone_id") == "zone-a" else 90
        return {"status": "VALID", "score": score,
                "classification": "STRONG BULLISH", "evidence": {}}

    monkeypatch.setattr(zone_quality_evaluator, "evaluate_zone_quality", quality)
    frame.loc[111, ["open", "low", "high", "close"]] = [83.0, 82.7, 84.5, 84.0]  # breakout
    frame.loc[112, ["open", "low", "high", "close"]] = [82.0, 80.8, 83.2, 82.8]  # zone-a fails; zone-b rejects
    frame.loc[111, "volume"] = 250.0
    frame.loc[112, "volume"] = 250.0
    zones = [
        {"zone_id": "zone-a", "kind": "DEMAND", "low": 80.5, "high": 83.0,
         "strength": 9, "test_count": 0, "fresh": True},
        {"zone_id": "zone-b", "kind": "DEMAND", "low": 81.0, "high": 82.5,
         "strength": 9, "test_count": 0, "fresh": True},
    ]
    result = ies.evaluate_golden_cross_setup(frame, "BUY", zones)
    assert result["state"] == ies.OpportunityState.ENTRY_READY.value
    assert result["zone_event_id"] == "zone-b"


def test_independent_support_retest_uses_exact_zone_source_and_normalizes_touch_count(monkeypatch):
    frame, ts = _market_frame()
    decision = _Decision(setup="LIQUIDITY_SWEEP_REVERSAL",
                         origin_ts=ts[-3], retest_ts=ts[-2])
    decision.evidence = ("fresh_engine_event", "retest:SUPPORT", "directional_trigger:BUY")
    support = {
        "type": "SUPPORT", "status": "CONFIRMED",
        "low": 99.8, "high": 100.0, "strength": 8.0,
        "touches": 2, "reaction_atr": 0.5, "age_bars": 2,
        "formation_timestamp": ts[-10],
        "displacement_confirmed": True, "bos_confirmed": True,
        "structure_direction": "BULLISH",
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
    }
    _patch_analyzer(
        monkeypatch, decision, {"status": "NOT_EVALUATED"},
        support_resistance={"supports": [
            {"type": "SUPPORT", "status": "CONFIRMED", "low": 98.0, "high": 98.4,
             "strength": 9.0, "touches": 1, "formation_timestamp": ts[-12]},
            support,
        ], "resistances": []},
    )
    captured = {}
    real_evaluator = bridge.evaluate_zone_quality

    def capture_quality(side, zone, candles, **kwargs):
        captured.update(dict(zone))
        return real_evaluator(side, zone, candles, **kwargs)

    monkeypatch.setattr(bridge, "evaluate_zone_quality", capture_quality)
    result = bridge.analyze_symbol("TEST/USDT:USDT", "BUY", frame)

    assert captured["kind"] == "SUPPORT"
    assert captured["low"] == 99.8
    assert captured["high"] == 100.0
    assert captured["strength"] == 8.0
    assert captured["test_count"] == 2
    assert captured["fresh"] is False
    assert captured["formation_timestamp"] == ts[-10]
    assert result["zone_retest_gate"]["zone_quality"]["status"] == "VALID"
    assert result["zone_retest_gate"]["zone_quality"]["classification"] == "STRONG BULLISH"
    assert result["zone_retest_gate"]["zone_quality"]["evidence"]["zone_freshness"]["confirmed"] is False
    assert result["zone_retest_gate"]["allowed"] is True



def test_exact_support_zone_contract_flows_from_bridge_quality_into_final_entry_proof(monkeypatch):
    import ggpbot

    frame, ts = _market_frame()
    decision = _Decision(
        setup="LIQUIDITY_SWEEP_REVERSAL",
        state="ENTRY_READY",
        origin_ts=ts[-3],
        retest_ts=ts[-2],
    )
    decision.evidence = (
        "fresh_engine_event",
        "retest:SUPPORT",
        "directional_trigger:BUY",
    )
    support = {
        "type": "SUPPORT", "status": "CONFIRMED",
        "low": 99.8, "high": 100.0, "strength": 8.0,
        "touches": 2, "reaction_atr": 0.5, "age_bars": 2,
        "formation_timestamp": ts[-10],
        "displacement_confirmed": True, "bos_confirmed": True,
        "structure_direction": "BULLISH",
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
    }
    _patch_analyzer(
        monkeypatch, decision, {"status": "NOT_EVALUATED"},
        support_resistance={"supports": [support], "resistances": []},
    )

    result = bridge.analyze_symbol("TEST/USDT:USDT", "BUY", frame)
    gate = result["zone_retest_gate"]
    assert result["decision_state"] == bridge.DecisionState.ENTRY_READY.value
    assert gate["allowed"] is True
    assert gate["zone_identity"]["source"] == "SUPPORT"
    assert gate["zone_identity"]["zone_id"] == gate["zone_quality"]["zone_id"]
    assert gate["zone_quality"]["zone_source"] == "SUPPORT"
    assert gate["zone_quality"]["zone_low"] == gate["entry_zone_low"]
    assert gate["zone_quality"]["zone_high"] == gate["entry_zone_high"]

    context = {
        "symbol": result["symbol"],
        "exchange_symbol": result["exchange_symbol"],
        "setup_type": result["decision_setup_type"],
        "event_id": result["event_id"],
        "side": "BUY",
        "independent_setup_gate": gate,
        "final_entry_proof_required": True,
        "evidence": result["evidence"],
        "closed_candle_frame": frame,
        "timeframe_ms": 900_000,
    }
    ok, reason = ggpbot._final_entry_proof(
        context, "BUY", execution_price=99.95, atr_value=1.0
    )
    assert ok, reason

    # A new retest/event is a new attempt on the same persistent zone. The
    # stable zone identity must not be regenerated from the retest timestamp.
    first_zone_id = gate["zone_id"]
    decision.event_id = "decision-event-2"
    decision.retest_timestamp = ts[-1]
    result_again = bridge.analyze_symbol("TEST/USDT:USDT", "BUY", frame)
    assert result_again["zone_retest_gate"]["zone_id"] == first_zone_id
    assert result_again["zone_retest_gate"]["zone_identity"]["retest_timestamp"] == ts[-1]
    assert result_again["zone_retest_gate"]["event_id"] == "decision-event-2"


@pytest.mark.parametrize("bad_context", [
    {"price": float("nan"), "atr": 1.0},
    {"price": 100.4, "atr": 0.0},
    {"price": float("inf"), "atr": 1.0},
])
def test_explicit_support_retest_fails_closed_for_invalid_market_reference(monkeypatch, bad_context):
    frame, ts = _market_frame()
    decision = _Decision(setup="LIQUIDITY_SWEEP_REVERSAL",
                         origin_ts=ts[-3], retest_ts=ts[-2])
    decision.evidence = ("fresh_engine_event", "retest:SUPPORT", "directional_trigger:BUY")
    support = {
        "type": "SUPPORT", "status": "CONFIRMED", "low": 99.8, "high": 100.0,
        "strength": 8.0, "touches": 2, "reaction_atr": 0.5, "age_bars": 2,
        "formation_timestamp": ts[-10], "displacement_confirmed": True,
        "bos_confirmed": True, "structure_direction": "BULLISH",
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
    }
    _patch_analyzer(
        monkeypatch, decision, {"status": "NOT_EVALUATED"},
        support_resistance={"supports": [support], "resistances": []},
        context_overrides=bad_context,
    )
    result = bridge.analyze_symbol("TEST/USDT:USDT", "BUY", frame)
    gate = result["zone_retest_gate"]
    assert gate["allowed"] is False
    assert not gate.get("zone_id")


def test_explicit_support_retest_fails_closed_when_exact_closed_candle_is_missing(monkeypatch):
    frame, ts = _market_frame()
    decision = _Decision(setup="LIQUIDITY_SWEEP_REVERSAL",
                         origin_ts=ts[-3], retest_ts=ts[-2] + 123_456)
    decision.evidence = ("fresh_engine_event", "retest:SUPPORT", "directional_trigger:BUY")
    support = {
        "type": "SUPPORT", "status": "CONFIRMED", "low": 99.8, "high": 100.0,
        "strength": 8.0, "touches": 2, "reaction_atr": 0.5, "age_bars": 2,
        "formation_timestamp": ts[-10], "displacement_confirmed": True,
        "bos_confirmed": True, "structure_direction": "BULLISH",
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
    }
    _patch_analyzer(
        monkeypatch, decision, {"status": "NOT_EVALUATED"},
        support_resistance={"supports": [support], "resistances": []},
    )
    result = bridge.analyze_symbol("TEST/USDT:USDT", "BUY", frame)
    gate = result["zone_retest_gate"]
    assert gate["allowed"] is False
    assert not gate.get("zone_id")
