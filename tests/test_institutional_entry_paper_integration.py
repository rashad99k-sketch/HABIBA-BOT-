"""Full institutional Watchlist -> authorization -> PAPER entry integration.

The exchange spy deliberately fails on every order/balance endpoint: a passing
test proves the full strategy path reaches the in-process PAPER position state
without submitting any CCXT order.
"""
from __future__ import annotations

import copy
import hashlib
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import ggpbot


LATEST_TS = 1_800_000_000_000
TIMEFRAME_MS = 900_000
SYMBOL = "BTC/USDT:USDT"
CANONICAL = "BTC"


class _NoLiveOrderExchange:
    def __init__(self):
        self.create_order_calls = []
        self.fetch_balance_calls = 0

    def market(self, symbol):
        return {"contractSize": 1.0}

    def amount_to_precision(self, symbol, amount):
        # Exchange-style downward amount quantization; never round above sizing.
        return f"{math.floor(float(amount) * 100_000_000) / 100_000_000:.8f}"

    def fetch_balance(self, *args, **kwargs):
        self.fetch_balance_calls += 1
        raise AssertionError("PAPER integration attempted a live balance endpoint")

    def create_order(self, *args, **kwargs):
        self.create_order_calls.append((args, kwargs))
        raise AssertionError("PAPER integration attempted a live CCXT order")


def _closed_frame():
    timestamps = np.arange(100, dtype=np.int64) * TIMEFRAME_MS
    timestamps += LATEST_TS - timestamps[-1]
    close = np.linspace(99.5, 100.2, 100)
    return pd.DataFrame({
        "timestamp": timestamps,
        "open": close - 0.05,
        "high": close + 0.25,
        "low": close - 0.25,
        "close": close,
        "volume": np.full(100, 1_000.0),
    })


def _watchlist_item(frame, side="BUY", *, gate_event_id="paper-event-1",
                    quality_timestamp=None, price=100.2, zone_id=None):
    timestamps = [int(value) for value in frame["timestamp"]]
    origin_ts = timestamps[-3]
    formation_ts = timestamps[-10]
    retest_ts = timestamps[-1]
    if zone_id is None:
        zone_id = hashlib.sha256(
            f"{CANONICAL}|ORDER_BLOCK|ORDER_BLOCK|{side}|99.5|100.5|{formation_ts}".encode()
        ).hexdigest()[:24]
    direction = "BULLISH" if side == "BUY" else "BEARISH"
    stop, tp1, tp2 = (
        (98.0, 102.0, 103.0) if side == "BUY" else (102.0, 98.0, 97.0)
    )
    event_id = "paper-event-1"
    gate = {
        "allowed": True,
        "mode": "INDEPENDENT_SETUP",
        "setup_type": "FAILED_AUCTION_REVERSAL",
        "event_id": gate_event_id,
        "origin_timestamp": origin_ts,
        "retest_timestamp": retest_ts,
        "max_event_age_bars": 48,
        "entry_zone_low": 99.5,
        "entry_zone_high": 100.5,
        "max_entry_zone_distance_atr": 1.5,
        "zone_id": zone_id,
        "entry_zone_source": "ORDER_BLOCK",
        "entry_zone_kind": "ORDER_BLOCK",
        "zone_identity": {
            "zone_id": zone_id, "source": "ORDER_BLOCK", "kind": "ORDER_BLOCK",
            "side": side, "low": 99.5, "high": 100.5,
            "formation_timestamp": formation_ts, "retest_timestamp": retest_ts,
            "event_id": gate_event_id, "setup_type": "FAILED_AUCTION_REVERSAL",
        },
        "zone_retest_event_id": gate_event_id,
        "zone_trade_mode": "TREND",
        "zone_formation_timestamp": formation_ts,
        "zone_quality_as_of_timestamp": (
            retest_ts if quality_timestamp is None else quality_timestamp
        ),
        "zone_quality": {
            "zone_id": zone_id,
            "side": side,
            "status": "VALID",
            "classification": f"STRONG {direction}",
            "score": 82.0,
            "zone_source": "ORDER_BLOCK",
            "zone_kind": "ORDER_BLOCK",
            "zone_low": 99.5,
            "zone_high": 100.5,
            "zone_formation_timestamp": formation_ts,
            "zone_exhausted": False,
        },
    }
    return {
        "symbol": SYMBOL,
        "exchange_symbol": SYMBOL,
        "side": side,
        "side_hints": [side],
        "decision_state": "ENTRY_READY",
        "decision_setup_type": "FAILED_AUCTION_REVERSAL",
        "setup_type": "FAILED_AUCTION_REVERSAL",
        "event_id": event_id,
        "origin_timestamp": origin_ts,
        "evidence": [
            "failed_auction_confirmed",
            "outside_acceptance_failed",
            "reclaim_confirmed",
            "closed_mss_confirmed",
            "directional_trigger_confirmed",
            f"post_mss_retest:{retest_ts}",
        ],
        "zone_retest_gate": gate,
        "structural_stop": stop,
        "entry_zone_low": 99.5,
        "entry_zone_high": 100.5,
        "score": 88.0,
        "market_intelligence": {},
        "order_block": None,
        "fvg": None,
        "support_resistance": {"supports": [], "resistances": []},
        "capital_allocation_tier": "STANDARD_50_PERCENT",
        "volume_confirmed": True,
        "price_for_test_only": price,
    }


def _patch_watchlist_path(monkeypatch, frame, item, *, price=100.2):
    consumed = []
    memory = {
        "_unified_watchlist_refresh_ok": True,
        "watchlist": {CANONICAL: item},
        "position_status": "FLAT",
    }
    monkeypatch.setattr(ggpbot, "MEMORY", memory)
    monkeypatch.setattr(ggpbot, "STATE", {
        "open": False, "recovery_hold": False, "execution_unresolved": False,
    })
    monkeypatch.setattr(ggpbot, "TRADE_STATE", {"in_position": False})
    monkeypatch.setattr(ggpbot, "RECOVERY_BLOCK_ENTRIES", False)
    monkeypatch.setattr(ggpbot, "daily_loss_cooldown_active", lambda: False)
    monkeypatch.setattr(ggpbot, "refresh_unified_institutional_watchlist", lambda: None)
    monkeypatch.setattr(ggpbot, "_integration_fetch_frame", lambda symbol: frame.copy())
    monkeypatch.setattr(
        ggpbot, "roro_validate_closed_frame",
        lambda data, **kwargs: data.copy(),
    )
    monkeypatch.setattr(ggpbot, "validate_dataframe", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        ggpbot, "roro_analyze_symbol_both",
        lambda *args, **kwargs: copy.deepcopy(item),
    )
    monkeypatch.setattr(ggpbot, "_enrich_with_existing_gpp_engines", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        ggpbot, "compute_atr",
        lambda data: pd.Series(np.full(len(data), 1.0), index=data.index),
    )
    monkeypatch.setattr(ggpbot, "get_ticker_safe", lambda symbol: price)
    monkeypatch.setattr(
        ggpbot, "compute_sl_tp",
        lambda _price, side, *_args, **_kwargs: (
            (98.0, 102.0, 103.0) if side == "BUY" else (102.0, 98.0, 97.0)
        ),
    )
    monkeypatch.setattr(ggpbot, "is_strong_candidate", lambda _item: False)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", None)
    monkeypatch.setattr(ggpbot, "_persist_trade_journal_start", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        ggpbot, "RORO_ENTRY_AUTHORITY",
        SimpleNamespace(consume=lambda event_id: consumed.append(event_id)),
    )
    return memory, consumed


@pytest.mark.parametrize("side,price", [("BUY", 100.2), ("SELL", 99.8)])
def test_ready_independent_watchlist_reaches_real_execute_entry_and_opens_paper_position(
    monkeypatch, side, price
):
    """Exercise the real authorization, final-proof, sizing and PAPER entry path."""
    frame = _closed_frame()
    item = _watchlist_item(frame, side=side, price=price)
    memory, consumed = _patch_watchlist_path(monkeypatch, frame, item, price=price)

    exchange = _NoLiveOrderExchange()
    paper_wallet = {"balance": 500.0, "position": None}
    monkeypatch.setattr(ggpbot, "PAPER_MODE", True)
    monkeypatch.setattr(ggpbot, "MODE_LIVE", False)
    monkeypatch.setattr(ggpbot, "paper", paper_wallet)
    monkeypatch.setattr(ggpbot, "ex", exchange)
    monkeypatch.setattr(ggpbot, "get_ohlcv_safe", lambda *args, **kwargs: frame.copy())
    monkeypatch.setattr(
        ggpbot, "compute_adx",
        lambda data: pd.Series(np.full(len(data), 25.0), index=data.index),
    )
    monkeypatch.setattr(
        ggpbot, "get_di_components",
        lambda data: (25.0, 10.0, None, None),
    )
    monkeypatch.setattr(
        ggpbot, "detect_structure_shift",
        lambda data: "bullish_shift" if side == "BUY" else "bearish_shift",
    )
    monkeypatch.setattr(
        ggpbot, "trend_engine",
        SimpleNamespace(get_trend_health=lambda data, direction: 5),
    )
    monkeypatch.setattr(
        ggpbot, "_thesis_engine",
        SimpleNamespace(build_thesis=lambda *args, **kwargs: SimpleNamespace(test_thesis=True)),
    )
    monkeypatch.setattr(ggpbot.MarketRegimeClassifier, "classify", lambda *args, **kwargs: "STRONG_TREND")
    monkeypatch.setattr(
        ggpbot.ConfidenceEngine, "calculate_initial_confidence",
        lambda *args, **kwargs: 80.0,
    )
    monkeypatch.setattr(
        ggpbot.ConfidenceEngine, "apply_institutional_modifiers",
        lambda confidence, *args, **kwargs: confidence,
    )
    monkeypatch.setattr(
        ggpbot.SmartMoneyEngine, "analyze_smart_money",
        lambda *args, **kwargs: {
            "smart_money_dominant": True,
            "distribution_risk": 0.0,
            "retail_euphoria": False,
            "banker_pressure": 60.0,
            "retailer_pressure": 40.0,
        },
    )
    monkeypatch.setattr(
        ggpbot.MomentumFlowEngine, "analyze_momentum_flow",
        lambda *args, **kwargs: {
            "trend_expansion": True,
            "momentum_decay": False,
            "continuation_strength": 60.0,
            "momentum_health": 30.0,
            "climax_risk": 0.0,
        },
    )
    monkeypatch.setattr(ggpbot._live_manager, "start_trade", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "update_position_dashboard", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "tg_entry", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "tg_close", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "update_stats", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)

    assert ggpbot.smart_opportunity_selection() is True

    state = ggpbot.STATE
    trade_state = ggpbot.TRADE_STATE
    assert state["open"] is True
    assert state["side"] == side
    assert state["current_symbol"] == SYMBOL
    assert state["qty"] > 0
    assert state["entry"] == price
    assert state["sl"] == (98.0 if side == "BUY" else 102.0)
    assert state["tp1_price"] == (102.0 if side == "BUY" else 98.0)
    assert state["tp2_price"] == (103.0 if side == "BUY" else 97.0)
    assert state["native_sl_status"] == "PAPER_SIMULATED"
    # The exact validated causal zone, quality snapshot, and event/retest
    # identity must survive the authorization-to-position handoff unchanged.
    assert state["entry_zone_id"] == item["zone_retest_gate"]["zone_id"]
    assert state["entry_zone_low"] == 99.5
    assert state["entry_zone_high"] == 100.5
    assert state["entry_zone_identity"]["zone_id"] == item["zone_retest_gate"]["zone_id"]
    assert state["entry_zone_identity"]["entry_timestamp"] > 0
    assert state["entry_zone_identity"]["event_id"] == "paper-event-1"
    assert state["trade_id"]
    assert state["position_leverage"] == ggpbot.LEVERAGE
    assert trade_state["in_position"] is True
    assert trade_state["symbol"] == SYMBOL
    assert trade_state["side"] == side
    assert paper_wallet["position"]["side"] == side
    assert paper_wallet["position"]["qty"] == state["qty"]
    assert item["entry_status"] == "EXECUTED_VIA_GGP_EXECUTE_ENTRY"
    assert consumed == ["paper-event-1"]
    assert memory["position_status"] == "FLAT"
    assert exchange.create_order_calls == []
    assert exchange.fetch_balance_calls == 0
    assert ggpbot._get_institutional_entry_context() == {}
    assert ggpbot._ENTRY_AUTHORITY_LOCAL.context is None
    assert ggpbot._INSTITUTIONAL_ENTRY_CONTEXT is None


@pytest.mark.parametrize(
    "failure,execution_price",
    [
        ("event_mismatch", 100.2),
        ("stale_quality", 100.2),
        ("zone_too_far", 102.2),
        ("zone_identity_mismatch", 100.2),
    ],
)
def test_independent_watchlist_rejects_bad_zone_capability_before_execute_entry(
    monkeypatch, failure, execution_price
):
    frame = _closed_frame()
    item = _watchlist_item(frame, side="BUY", price=execution_price)
    gate = item["zone_retest_gate"]
    if failure == "event_mismatch":
        gate["event_id"] = "different-event"
        gate["zone_retest_event_id"] = "different-event"
    elif failure == "stale_quality":
        gate["zone_quality_as_of_timestamp"] -= TIMEFRAME_MS
    elif failure == "zone_identity_mismatch":
        gate["zone_quality"]["zone_id"] = "another-zone"

    _patch_watchlist_path(monkeypatch, frame, item, price=execution_price)
    execute_calls = []
    monkeypatch.setattr(
        ggpbot, "execute_entry",
        lambda *args, **kwargs: execute_calls.append((args, kwargs)) or True,
    )

    assert ggpbot.smart_opportunity_selection() is False
    assert execute_calls == []
    assert item["decision_state"] == "NO_CHASE"
    assert item["rejection_reason"] == (
        "ENTRY_WINDOW_MISSED_EXECUTION_PRICE_OUTSIDE_CROSS_AND_INSTITUTIONAL_ZONE"
    )


@pytest.mark.parametrize(
    "mutation",
    ["wrong_side", "wrong_setup", "wrong_zone", "stale_quality", "missing_retest_candle",
     "retest_before_formation", "weak_zone", "moderate_without_scalp"],
)
def test_execute_entry_final_proof_rejects_mismatched_independent_evidence_before_risk_or_sizing(
    monkeypatch, mutation
):
    """Test Final Proof directly so every negative assertion reaches the intended gate."""
    from ggpbot import _final_entry_proof

    frame = _closed_frame()
    context_item = _watchlist_item(frame, side="BUY")
    gate = copy.deepcopy(context_item["zone_retest_gate"])
    context = {
        "setup_type": "FAILED_AUCTION_REVERSAL",
        "event_id": "paper-event-1",
        "symbol": CANONICAL,
        "exchange_symbol": SYMBOL,
        "side": "BUY",
        "independent_setup_gate": gate,
        "zone_retest_gate": gate,
        "final_entry_proof_required": True,
        "evidence": list(context_item["evidence"]),
        "closed_candle_frame": frame,
        "timeframe_ms": TIMEFRAME_MS,
    }
    if mutation == "wrong_side":
        context["side"] = "SELL"
    elif mutation == "wrong_setup":
        gate["setup_type"] = "LIQUIDITY_SWEEP_REVERSAL"
    elif mutation == "wrong_zone":
        gate["zone_quality"]["zone_id"] = "other-zone"
    elif mutation == "stale_quality":
        gate["zone_quality_as_of_timestamp"] -= TIMEFRAME_MS
    elif mutation == "missing_retest_candle":
        # Remove it from the frame, rather than shifting to another valid candle.
        gate["retest_timestamp"] -= TIMEFRAME_MS // 2
    elif mutation == "retest_before_formation":
        gate["zone_formation_timestamp"] = gate["retest_timestamp"] + TIMEFRAME_MS
    elif mutation == "weak_zone":
        gate["zone_quality"]["score"] = 48.0
        gate["zone_quality"]["classification"] = "WEAK BULLISH"
    elif mutation == "moderate_without_scalp":
        gate["zone_quality"]["score"] = 60.0
        gate["zone_quality"]["classification"] = "MODERATE BULLISH"
        gate["zone_trade_mode"] = "TREND"

    ok, reason = _final_entry_proof(
        context, "BUY", execution_price=100.2, atr_value=1.0
    )
    assert ok is False, f"{mutation} unexpectedly passed final proof: {reason}"


def test_final_proof_rejects_out_of_zone_price_on_exact_same_event_and_zone():
    from ggpbot import _final_entry_proof

    frame = _closed_frame()
    item = _watchlist_item(frame)
    gate = copy.deepcopy(item["zone_retest_gate"])
    context = {
        "setup_type": "FAILED_AUCTION_REVERSAL",
        "event_id": "paper-event-1",
        "symbol": CANONICAL,
        "exchange_symbol": SYMBOL,
        "side": "BUY",
        "independent_setup_gate": gate,
        "final_entry_proof_required": True,
        "evidence": list(item["evidence"]),
        "closed_candle_frame": frame,
        "timeframe_ms": TIMEFRAME_MS,
    }
    ok, reason = _final_entry_proof(
        context, "BUY", execution_price=102.2, atr_value=1.0
    )
    assert ok is False
    assert reason.startswith("independent_setup_entry_chased_zone=")



def test_diagnostic_same_watchlist_event_traces_entry_manager_and_verified_paper_close(monkeypatch):
    """Trace one event through the real PAPER entry, manager activation and close path.

    No strategy, sizing, leverage, SL/TP or exchange execution code is replaced.
    Only external market inputs and the manager's periodic decision calculation
    are controlled so this test can isolate the lifecycle hand-offs.
    """
    from types import SimpleNamespace

    frame = _closed_frame()
    item = _watchlist_item(frame, side="BUY", price=100.2)
    memory, consumed = _patch_watchlist_path(monkeypatch, frame, item, price=100.2)

    exchange = _NoLiveOrderExchange()
    paper_wallet = {"balance": 500.0, "position": None}
    monkeypatch.setattr(ggpbot, "PAPER_MODE", True)
    monkeypatch.setattr(ggpbot, "MODE_LIVE", False)
    monkeypatch.setattr(ggpbot, "paper", paper_wallet)
    monkeypatch.setattr(ggpbot, "ex", exchange)
    monkeypatch.setattr(ggpbot, "get_ohlcv_safe", lambda *args, **kwargs: frame.copy())
    monkeypatch.setattr(
        ggpbot, "compute_adx",
        lambda data: pd.Series(np.full(len(data), 25.0), index=data.index),
    )
    monkeypatch.setattr(ggpbot, "get_di_components", lambda data: (25.0, 10.0, None, None))
    monkeypatch.setattr(
        ggpbot, "detect_structure_shift",
        lambda data: "bullish_shift",
    )
    monkeypatch.setattr(
        ggpbot, "trend_engine",
        SimpleNamespace(get_trend_health=lambda data, direction: 5),
    )
    monkeypatch.setattr(
        ggpbot, "_thesis_engine",
        SimpleNamespace(build_thesis=lambda *args, **kwargs: SimpleNamespace(test_thesis=True)),
    )
    monkeypatch.setattr(ggpbot.MarketRegimeClassifier, "classify", lambda *args, **kwargs: "STRONG_TREND")
    monkeypatch.setattr(
        ggpbot.ConfidenceEngine, "calculate_initial_confidence",
        lambda *args, **kwargs: 80.0,
    )
    monkeypatch.setattr(
        ggpbot.ConfidenceEngine, "apply_institutional_modifiers",
        lambda confidence, *args, **kwargs: confidence,
    )
    monkeypatch.setattr(
        ggpbot.SmartMoneyEngine, "analyze_smart_money",
        lambda *args, **kwargs: {
            "smart_money_dominant": True, "distribution_risk": 0.0,
            "retail_euphoria": False, "banker_pressure": 60.0,
            "retailer_pressure": 40.0,
        },
    )
    monkeypatch.setattr(
        ggpbot.MomentumFlowEngine, "analyze_momentum_flow",
        lambda *args, **kwargs: {
            "trend_expansion": True, "momentum_decay": False,
            "continuation_strength": 60.0, "momentum_health": 30.0,
            "climax_risk": 0.0,
        },
    )

    trace = []
    logs = []
    management_events = []
    manager = ggpbot._live_manager
    original_lifecycle = manager.lifecycle_state
    monkeypatch.setattr(manager, "lifecycle_state", original_lifecycle)
    monkeypatch.setattr(manager, "last_management_ts", 0.0)
    monkeypatch.setattr(manager, "last_position_sync_ts", 0.0)
    monkeypatch.setattr(manager, "_last_liquidation_snapshot_ts", 0.0)
    monkeypatch.setattr(ggpbot, "PERF", dict(ggpbot.PERF))
    monkeypatch.setattr(ggpbot, "DASHBOARD_STATE", dict(ggpbot.DASHBOARD_STATE))
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", ggpbot._ACTIVE_TRADE)
    monkeypatch.setattr(ggpbot, "TRADE_MANAGEMENT_LOG", type(ggpbot.TRADE_MANAGEMENT_LOG)(max_items=30))
    original_authorize = ggpbot._entry_authorized_for
    original_proof = ggpbot._final_entry_proof
    original_sizer = ggpbot.calculate_position_size
    original_execute = ggpbot._original_execute_entry_for_journal
    original_start = manager.start_trade
    original_record_event = ggpbot.record_trade_management_event
    original_safe_close = ggpbot.safe_close_position

    def traced_authorize(symbol, side, entry_type):
        allowed = original_authorize(symbol, side, entry_type)
        trace.append(("AUTHORITY", "PASS" if allowed else "REJECT"))
        return allowed

    def traced_proof(context, side, execution_price=None, atr_value=None, now_ms=None):
        result = original_proof(context, side, execution_price, atr_value, now_ms)
        trace.append(("FINAL_ENTRY_PROOF", "PASS" if result[0] else result[1]))
        return result

    def traced_sizer(*args, **kwargs):
        result = original_sizer(*args, **kwargs)
        trace.append(("POSITION_SIZING", "PASS", result.quantity))
        return result

    def traced_execute(*args, **kwargs):
        trace.append(("EXECUTE_ENTRY", "CALLED"))
        result = original_execute(*args, **kwargs)
        trace.append(("EXECUTE_ENTRY", "OPENED" if result else "REJECTED"))
        return result

    def traced_start(*args, **kwargs):
        result = original_start(*args, **kwargs)
        trace.append(("LIVE_TRADE_MANAGER_START", manager.lifecycle_state.value))
        return result

    def traced_management_event(event_type, status="INFO", **fields):
        management_events.append((event_type, status, dict(fields)))
        return original_record_event(event_type, status, **fields)

    def traced_safe_close(symbol, qty=None, *, close_reason="BOT_STRICT_CLOSE"):
        result = original_safe_close(symbol, qty, close_reason=close_reason)
        trace.append((
            "PAPER_CLOSE_VERIFICATION", "PASS" if result and ggpbot.STATE.get("close_verified") else "FAIL",
            ggpbot.STATE.get("remaining_qty"),
        ))
        return result

    monkeypatch.setattr(ggpbot, "_entry_authorized_for", traced_authorize)
    monkeypatch.setattr(ggpbot, "_final_entry_proof", traced_proof)
    monkeypatch.setattr(ggpbot, "calculate_position_size", traced_sizer)
    monkeypatch.setattr(ggpbot, "_original_execute_entry_for_journal", traced_execute)
    monkeypatch.setattr(manager, "start_trade", traced_start)
    monkeypatch.setattr(ggpbot, "record_trade_management_event", traced_management_event)
    monkeypatch.setattr(ggpbot, "safe_close_position", traced_safe_close)
    monkeypatch.setattr(ggpbot, "log_execution", lambda message, *args, **kwargs: logs.append(str(message)))
    monkeypatch.setattr(ggpbot, "_persist_trade_journal_snapshot", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "update_position_dashboard", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "tg_entry", lambda *args, **kwargs: None)

    assert ggpbot.smart_opportunity_selection() is True
    # The outer journal wrapper is called before the inner execute_entry gates.
    # Assert gate order after excluding that wrapper-entry marker instead of
    # incorrectly requiring AUTHORITY to be the first overall trace event.
    gate_trace = [row for row in trace if row[0] != "EXECUTE_ENTRY"]
    assert gate_trace[0] == ("AUTHORITY", "PASS")
    assert gate_trace.index(("AUTHORITY", "PASS")) < gate_trace.index(("FINAL_ENTRY_PROOF", "PASS"))
    assert gate_trace.index(("FINAL_ENTRY_PROOF", "PASS")) < next(
        index for index, row in enumerate(gate_trace) if row[0] == "POSITION_SIZING"
    )
    assert ("FINAL_ENTRY_PROOF", "PASS") in trace
    assert any(row[0] == "POSITION_SIZING" and row[1] == "PASS" for row in trace)
    assert ("EXECUTE_ENTRY", "CALLED") in trace
    assert ("EXECUTE_ENTRY", "OPENED") in trace
    assert ("LIVE_TRADE_MANAGER_START", ggpbot.TradeLifecycleState.LIVE.value) in trace
    assert item["entry_status"] == "EXECUTED_VIA_GGP_EXECUTE_ENTRY"
    assert consumed == ["paper-event-1"]
    assert ggpbot.STATE["open"] is True
    assert ggpbot.TRADE_STATE["in_position"] is True
    assert manager.lifecycle_state is ggpbot.TradeLifecycleState.LIVE
    assert paper_wallet["position"]["qty"] == ggpbot.STATE["qty"]
    assert exchange.create_order_calls == []
    assert exchange.fetch_balance_calls == 0

    # Exercise the actual manager dispatcher. Only its periodic market-decision
    # calculation is replaced; the lifecycle, close decision handler and PAPER
    # close verification remain the production implementations.
    manager.last_management_ts = 0.0
    manager.last_position_sync_ts = 0.0
    def confirmed_open_snapshot(symbol):
        # The live manager now requires the exchange tri-state alongside the
        # snapshot; a non-None object alone is not proof of OPEN.
        manager.exchange_sync.last_fetch_status = "OPEN"
        return SimpleNamespace(
            symbol=symbol, side="BUY", contracts=ggpbot.STATE["remaining_qty"],
            liquidation_price=None, mark_price=100.2,
        )

    monkeypatch.setattr(
        manager.exchange_sync, "fetch_live_snapshot", confirmed_open_snapshot
    )
    monkeypatch.setattr(manager.exchange_sync, "reconcile", lambda *args, **kwargs: True)
    monkeypatch.setattr(ggpbot, "_liquidation_precedes_native_stop", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        manager, "_apply_management",
        lambda symbol, now: trace.append(("MANAGEMENT_DISPATCH", "REACHED", symbol)),
    )
    manager.manage_live_trade()
    assert ("MANAGEMENT_DISPATCH", "REACHED", SYMBOL) in trace

    # Close through the real LiveTradeManager decision handler and the real
    # verified PAPER reduction path, not by manually clearing STATE.
    manager._execute_decision(
        ggpbot.TradeDecision(
            ggpbot.TradeDecisionType.FULL_CLOSE,
            params={"close_reason": "DIAGNOSTIC_TEST_CLOSE"},
            reason="diagnostic lifecycle close",
        ),
        SYMBOL,
    )

    assert ("PAPER_CLOSE_VERIFICATION", "PASS", 0.0) in trace
    assert ggpbot.STATE["remaining_qty"] == 0.0
    assert ggpbot.STATE["open"] is False
    assert paper_wallet["position"] is None
    assert manager.lifecycle_state is ggpbot.TradeLifecycleState.CLOSED
    assert any(
        event == "STRICT_EXIT_VERIFIED" and status == "PAPER_SIMULATED"
        for event, status, _fields in management_events
    )
    assert exchange.create_order_calls == []
    assert exchange.fetch_balance_calls == 0

    # Keep the diagnostic concise and reproducible in pytest output on failure.
    assert [row[0] for row in trace].count("AUTHORITY") == 1
    assert [row[0] for row in trace].count("FINAL_ENTRY_PROOF") == 1
    assert any("[ENTRY_ADX_PASS]" in message for message in logs)
    assert manager.lifecycle_state is ggpbot.TradeLifecycleState.CLOSED

    # monkeypatch restores singleton manager lifecycle/timing attributes after the test.
