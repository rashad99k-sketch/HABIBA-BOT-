"""End-to-end regression for crossover quality at analyze_symbol boundary."""
from types import SimpleNamespace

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
        self.trigger_timestamp = retest_ts + 900_000 if retest_ts else 0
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
            "trigger_timestamp": self.trigger_timestamp,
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


def _patch_analyzer(monkeypatch, decision, cross_result):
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
        "golden_zone": {}, "support_resistance": {"supports": [], "resistances": []},
        "support_resistance_aligned": False, "volume_ratio": 1.0,
        "volume_confirmed": False,
    }
    fake_engine = SimpleNamespace(analyze=lambda *args, **kwargs: _Decision(
        setup="REVERSAL_ENGINE", state="WAITING_FOR_CONFIRMATION"
    ))
    monkeypatch.setattr(bridge, "validate_closed_frame",
                        lambda data, **kwargs: data.reset_index(drop=True))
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


def test_analyze_symbol_rejects_weak_cross_zone_before_entry_authorization(monkeypatch):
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

    assert result["zone_quality"]["status"] == "VALID"
    assert result["zone_quality"]["retest_quality"] == "STRONG"
    assert result["zone_quality"]["score"] < 50
    assert result["zone_retest_gate"]["allowed"] is False
    assert result["decision_state"] == bridge.DecisionState.REJECTED.value
    assert result["decision_reason"] == "CROSS_ZONE_QUALITY_WEAK_OR_EXHAUSTED"
    # This layer must not rewrite the structural stop or sizing/execution inputs.
    assert result["structural_stop"] == decision.structural_stop


def test_analyze_symbol_does_not_apply_crossover_quality_to_independent_setup(monkeypatch):
    frame, ts = _market_frame()
    decision = _Decision(setup="LIQUIDITY_SWEEP_REVERSAL",
                         origin_ts=ts[-3], retest_ts=ts[-2])
    cross = {"status": "NOT_EVALUATED"}
    _patch_analyzer(monkeypatch, decision, cross)
    result = bridge.analyze_symbol("TEST/USDT:USDT", "BUY", frame)

    assert result["decision_setup_type"] == "LIQUIDITY_SWEEP_REVERSAL"
    assert result["zone_quality"] is None
    assert result["zone_retest_gate"]["mode"] == "INDEPENDENT_SETUP"
    assert result["decision_state"] == bridge.DecisionState.ENTRY_READY.value
