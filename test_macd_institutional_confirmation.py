import time
from types import SimpleNamespace

import numpy as np
import pandas as pd

import ggp_institutional_bridge as bridge
from roro_institutional import DecisionState, InstitutionalDecision


def _frame(closes):
    closes = [float(value) for value in closes]
    now_ms = int(time.time() * 1000)
    n = len(closes)
    timestamps = [now_ms - (n - i) * 900_000 for i in range(n)]
    return pd.DataFrame({
        "timestamp": timestamps,
        "open": [value - 0.05 for value in closes],
        "high": [value + 0.50 for value in closes],
        "low": [value - 0.50 for value in closes],
        "close": closes,
        "volume": [1000.0] * n,
    })


def _decision():
    return InstitutionalDecision(
        DecisionState.ENTRY_READY.value,
        "TREND_CONTINUATION_RETEST",
        "BUY",
        "institutional_setup_ready",
        ("institutional_zone_valid", "structure_confirmed", "retest_confirmed"),
        (),
        "institutional-event-1",
        1_700_000_000_000,
        99.0,
        98.5,
        82.0,
    )


def _install_ready_institutional_context(monkeypatch):
    reg = SimpleNamespace(state="TREND", direction="BULLISH")
    liq = SimpleNamespace(event="NONE", direction="NONE", confidence=0.0, reasons=[])
    context = {
        "regime": reg,
        "liquidity": liq,
        "order_block": None,
        "fvg": None,
        "structure": {"mss": None, "swing_high": 102.0, "swing_low": 98.0},
        "golden_zone": {"score": 55.0, "state": "GOLDEN_CONFLUENCE"},
        "price": 100.0,
        "volume_ratio": 1.0,
        "volume_confirmed": False,
        "support_resistance": {"status": "UNKNOWN", "supports": [], "resistances": []},
    }
    decision = _decision()

    class _Engine:
        def analyze(self, *args, **kwargs):
            return decision

    class _Authority:
        def decide(self, *args, **kwargs):
            return decision

    monkeypatch.setattr(bridge, "_build_context", lambda *args, **kwargs: context)
    monkeypatch.setattr(bridge, "REVERSAL", _Engine())
    monkeypatch.setattr(bridge, "CONTINUATION", _Engine())
    monkeypatch.setattr(bridge, "AUTHORITY", _Authority())
    monkeypatch.setattr(bridge, "_sniper_evidence_matches_side", lambda *args, **kwargs: False)
    monkeypatch.setattr(bridge, "_adx", lambda frame: 22.0)
    monkeypatch.setattr(
        bridge,
        "build_intelligence_decision",
        lambda **kwargs: SimpleNamespace(to_dict=lambda: {
            "mode": "TREND", "entry_behavior": "WAIT_FOR_STRUCTURE",
            "confidence": 60.0, "reference_low": None, "reference_high": None,
            "reason_codes": [],
        }),
    )
    monkeypatch.setattr(bridge, "classify_price_pattern", lambda *args, **kwargs: "NONE")


def test_macd_9_26_12_detects_bullish_and_bearish_closed_candle_crosses():
    bullish_frame = _frame([100.0] * 60 + list(np.linspace(100.2, 112.0, 20)))
    bearish_frame = _frame([100.0] * 60 + list(np.linspace(99.8, 88.0, 20)))

    bullish = bridge._macd_confirmation_snapshot(bullish_frame, side="BUY")
    bearish = bridge._macd_confirmation_snapshot(bearish_frame, side="SELL")

    assert bullish["available"] is True
    assert bullish["cross_direction"] == "BULLISH"
    assert bullish["confirmation"] == "ALIGNED"
    assert bullish["cross_fresh"] is True
    assert bullish["cross_timestamp"] == int(
        bullish_frame.timestamp.iloc[-1 - bullish["cross_age_bars"]]
    )
    assert bearish["cross_direction"] == "BEARISH"
    assert bearish["confirmation"] == "ALIGNED"


def test_macd_buy_gate_fails_closed_for_missing_bearish_or_stale_cross():
    assert bridge._macd_entry_gate("BUY", {"available": False}) == (False, "MACD_UNAVAILABLE")
    assert bridge._macd_entry_gate("BUY", {
        "available": True, "cross_direction": "BEARISH", "cross_fresh": True,
        "confirmation": "COUNTER",
    }) == (False, "MACD_BULLISH_CROSS_NOT_FRESH")
    assert bridge._macd_entry_gate("BUY", {
        "available": True, "cross_direction": "BULLISH", "cross_fresh": False,
        "confirmation": "ALIGNED",
    }) == (False, "MACD_BULLISH_CROSS_NOT_FRESH")
    assert bridge._macd_entry_gate("BUY", {
        "available": True, "cross_direction": "BULLISH", "cross_fresh": True,
        "confirmation": "COUNTER",
    }) == (False, "MACD_BULLISH_CROSS_NO_LONGER_ALIGNED")
    assert bridge._macd_entry_gate("SELL", {"available": False}) == (True, "NOT_REQUIRED_FOR_SELL")


def test_institutional_buy_watchlist_state_waits_until_macd_cross_is_confirmed(monkeypatch):
    _install_ready_institutional_context(monkeypatch)
    frame = _frame([100.0] * 80)
    result = bridge.analyze_symbol(
        "ETH/USDT:USDT", "BUY", frame,
        now_ms=int(frame.timestamp.iloc[-1]) + 900_000,
    )
    assert result["decision_state"] == DecisionState.WAITING_FOR_CONFIRMATION.value
    assert result["entry_status"] == DecisionState.WAITING_FOR_CONFIRMATION.value
    assert result["macd_entry_gate"]["passed"] is False
    assert result["decision_reason"] == "MACD_BULLISH_CROSS_NOT_FRESH"
    assert result["structural_stop"] == 98.5
    assert any("MACD_ENTRY_GATE=BLOCK" in item for item in result["evidence"])


def test_institutional_buy_can_be_entry_ready_only_after_fresh_bullish_macd_cross(monkeypatch):
    _install_ready_institutional_context(monkeypatch)
    frame = _frame([100.0] * 60 + list(np.linspace(100.2, 112.0, 20)))
    result = bridge.analyze_symbol(
        "ETH/USDT:USDT", "BUY", frame,
        now_ms=int(frame.timestamp.iloc[-1]) + 900_000,
    )
    assert result["decision_state"] == DecisionState.ENTRY_READY.value
    assert result["macd_entry_gate"]["passed"] is True
    assert result["macd"]["cross_direction"] == "BULLISH"
    assert result["structural_stop"] == 98.5


def test_unified_watchlist_persists_macd_confirmation_and_structural_stop(monkeypatch):
    memory = {"watchlist": {
        "BTC": {
            "symbol": "BTC/USDT:USDT",
            "exchange_symbol": "BTC/USDT:USDT",
            "side": "BUY",
            "decision_state": DecisionState.WAITING_FOR_CONFIRMATION.value,
            "last_update": time.time(),
        }
    }}
    snapshot = {
        "available": True, "status": "BULLISH", "confirmation": "ALIGNED",
        "cross_direction": "BULLISH", "cross_timestamp": 1_700_000_000_000,
        "cross_age_bars": 2, "cross_fresh": True, "histogram": 0.12,
    }

    def fake_analyze(symbol, side, frame):
        if side == "BUY":
            return {
                "symbol": "BTC", "exchange_symbol": symbol, "side": side,
                "decision_state": DecisionState.WAITING_FOR_CONFIRMATION.value,
                "entry_status": DecisionState.WAITING_FOR_CONFIRMATION.value,
                "decision_setup_type": "TREND_CONTINUATION_RETEST",
                "decision_reason": "MACD_BULLISH_CROSS_NOT_FRESH",
                "score": 70.0, "golden_zone": {"score": 55.0},
                "structural_stop": 97.5, "macd": snapshot,
                "macd_entry_gate": {"passed": False, "reason": "MACD_BULLISH_CROSS_NOT_FRESH"},
                "last_update": time.time(),
            }
        return {
            "symbol": "BTC", "exchange_symbol": symbol, "side": side,
            "decision_state": DecisionState.REJECTED.value,
            "entry_status": DecisionState.REJECTED.value,
            "decision_setup_type": "NONE", "decision_reason": "no_sell_setup",
            "score": 0.0, "golden_zone": {"score": 0.0},
            "structural_stop": None, "macd": {"available": True, "confirmation": "COUNTER"},
            "macd_entry_gate": {"passed": True, "reason": "NOT_REQUIRED_FOR_SELL"},
            "last_update": time.time(),
        }

    monkeypatch.setattr(bridge, "analyze_symbol", fake_analyze)
    frame = _frame([100.0] * 80)
    bridge.update_unified_watchlist(memory, lambda _symbol: frame, max_items=20, batch_size=20)
    row = memory["watchlist"]["BTC"]
    assert row["macd"]["cross_direction"] == "BULLISH"
    assert row["macd_entry_gate"]["passed"] is False
    assert row["structural_stop"] == 97.5


def test_execute_entry_rechecks_macd_before_any_buy_order(monkeypatch):
    import ggpbot

    frame = _frame([100.0] * 80)
    context = {
        "closed_candle_frame": frame,
        "candle_timeframe": "15m",
    }
    monkeypatch.setattr(ggpbot, "_entry_authorized_for", lambda *args, **kwargs: True)
    monkeypatch.setattr(ggpbot, "_get_institutional_entry_context", lambda: context)
    monkeypatch.setattr(ggpbot, "daily_loss_cooldown_active", lambda: False)
    monkeypatch.setattr(ggpbot, "roro_validate_closed_frame", lambda frame, **kwargs: frame)
    monkeypatch.setattr(ggpbot, "_roro_timeframe_seconds", lambda _tf: 900)

    result = ggpbot.execute_entry(
        "BUY", "BTC/USDT:USDT", 100.0, 98.0, 102.0, 104.0,
        80.0, "unit test", 1.0, "TREND", "RORO_INSTITUTIONAL", "TREND",
    )
    assert result is False
    assert context["macd_entry_gate"]["passed"] is False
    assert context["macd_entry_gate"]["reason"] == "MACD_BULLISH_CROSS_NOT_FRESH"



def test_macd_final_entry_recheck_uses_authorized_frame_and_rejects_stale_cross(monkeypatch):
    import ggpbot

    frame = _frame([100.0] * 80)
    context = {"closed_candle_frame": frame, "candle_timeframe": "15m"}
    monkeypatch.setattr(ggpbot, "_entry_authorized_for", lambda *args, **kwargs: True)
    monkeypatch.setattr(ggpbot, "_get_institutional_entry_context", lambda: context)
    monkeypatch.setattr(ggpbot, "daily_loss_cooldown_active", lambda: False)
    monkeypatch.setattr(ggpbot, "roro_validate_closed_frame", lambda frame, **kwargs: frame)
    monkeypatch.setattr(ggpbot, "_roro_timeframe_seconds", lambda _tf: 900)
    result = ggpbot.execute_entry(
        "BUY", "BTC/USDT:USDT", 100.0, 98.0, 102.0, 104.0,
        80.0, "test", 1.0, "TREND", "RORO_INSTITUTIONAL", "TREND",
    )
    assert result is False
    assert context["macd_entry_gate"]["passed"] is False
