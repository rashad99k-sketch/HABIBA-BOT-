import pandas as pd

import ggp_institutional_bridge as bridge
from roro_institutional import (
    DecisionState,
    InstitutionalDecision,
    UnifiedEntryAuthority,
    _find_failed_auction,
    _failed_auction_trigger_volume_valid,
    _zone_retest_candidates,
    ReversalEngine,
)
from roro_trade_journal import TradeJournal


def _flat_frame(n=70):
    ts = [1_700_000_000_000 + i * 900_000 for i in range(n)]
    close = [100.0 + ((i % 6) - 3) * 0.25 for i in range(n)]
    frame = pd.DataFrame({
        "timestamp": ts,
        "open": [v - 0.05 for v in close],
        "high": [v + 0.50 for v in close],
        "low": [v - 0.50 for v in close],
        "close": close,
        "volume": [1000.0] * n,
    })
    # Confirmed sell-side swing low at index 55, then acceptance below and reclaim.
    frame.loc[55, ["open", "high", "low", "close"]] = [91.0, 92.0, 90.0, 91.0]
    frame.loc[54, "low"] = 94.0
    frame.loc[56, "low"] = 94.0
    frame.loc[63, ["open", "high", "low", "close"]] = [89.5, 90.0, 88.0, 88.5]
    frame.loc[64, ["open", "high", "low", "close"]] = [88.8, 92.0, 88.5, 91.5]
    return frame


def _failed_auction_sell_frame():
    frame = _flat_frame()
    # Sweep above the accepted reference, then reclaim below it.
    frame.loc[63, ["open", "high", "low", "close"]] = [111.0, 112.0, 110.2, 111.5]
    frame.loc[64, ["open", "high", "low", "close"]] = [110.5, 111.0, 108.5, 109.5]
    # Closed bearish MSS below the prior protected swing low.
    frame.loc[65, ["open", "high", "low", "close"]] = [96.0, 97.0, 92.0, 94.0]
    frame.loc[66, ["open", "high", "low", "close"]] = [94.2, 96.0, 93.8, 95.0]
    frame.loc[67, ["open", "high", "low", "close"]] = [96.0, 97.0, 95.5, 96.0]
    # Retest into the bearish order block, followed by a later bearish trigger.
    frame.loc[68, ["open", "high", "low", "close"]] = [100.2, 100.5, 99.0, 99.5]
    frame.loc[69, ["open", "high", "low", "close"]] = [99.8, 100.0, 97.0, 98.0]
    return frame


def test_failed_auction_requires_outside_acceptance_then_reclaim():
    frame = _flat_frame()
    event = _find_failed_auction(frame, "BUY", atr=1.0)
    assert event is not None
    assert event["level"] == 90.0
    assert event["breach_idx"] == 63
    assert event["reclaim_idx"] == 64
    assert event["extreme_idx"] == 63


def test_failed_auction_does_not_trigger_without_reclaim():
    frame = _flat_frame()
    for i in (64, 65, 66, 67, 68, 69):
        frame.loc[i, ["open", "high", "low", "close"]] = [88.4, 89.5, 87.8, 88.2]
    event = _find_failed_auction(frame, "BUY", atr=1.0)
    assert event is None


def test_authority_decision_is_pure_until_execution_consumes_event():
    authority = UnifiedEntryAuthority()
    candidate = InstitutionalDecision(
        DecisionState.ENTRY_READY.value, "TREND_CONTINUATION_RETEST", "BUY",
        "confirmed", ("bos", "retest", "trigger"), (), "event-1", 100, 101, 99, 80,
    )
    waiting = InstitutionalDecision(DecisionState.REJECTED.value, "LIQUIDITY_SWEEP_REVERSAL", "BUY", "none")
    assert authority.decide(candidate, waiting).state == DecisionState.ENTRY_READY.value
    # Re-evaluating the same signal must not consume it before an order is accepted.
    assert authority.decide(candidate, waiting).state == DecisionState.ENTRY_READY.value
    assert authority.consume("event-1") is True
    assert authority.decide(candidate, waiting).reason == "duplicate_event"


def test_consumed_event_persists_across_journal_reopen(tmp_path):
    db_path = tmp_path / "trade_journal.sqlite3"
    journal = TradeJournal(str(db_path))
    journal.start_trade("trade-1", "BTC/USDT:USDT", "BUY", "TREND", 1, 100, 98)
    assert journal.consume_event("event-1", "trade-1") is True
    assert journal.consume_event("event-1", "trade-1") is False
    reopened = TradeJournal(str(db_path))
    assert reopened.is_event_consumed("event-1") is True
    assert reopened.is_event_consumed("event-2") is False


def test_open_trade_snapshot_restores_profit_and_pending_close_state_after_reopen(tmp_path):
    db_path = tmp_path / "restart_recovery.sqlite3"
    journal = TradeJournal(str(db_path))
    journal.start_trade("restart-1", "ETH/USDT:USDT", "SELL", "TREND_CONTINUATION", 2.0, 2000.0, 2040.0)
    state = {
        "open": True, "trade_id": "restart-1", "current_symbol": "ETH/USDT:USDT", "side": "SELL",
        "entry": 2000.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 1.0,
        "synthetic_sl": 2040.0, "native_sl_original_price": 2040.0,
        "native_sl_order_id": "sl-123", "tp1_price": 1980.0, "tp2_price": 1940.0,
        "tp1_hit": True, "tp1_filled_qty": 1.0, "tp2_hit": False,
        "trail_activated": True, "trail_stop": 1985.0, "be_done": True,
        "profit_mode": "TREND_RIDE", "exchange_state": "OPEN",
        "pending_close_order_id": None, "execution_unresolved": False,
    }
    journal.save_snapshot("restart-1", state, event_key="restart-state-1")
    reopened = TradeJournal(str(db_path))
    row = list(reopened.open_trades())[0]
    assert row["state"]["tp1_hit"] is True
    assert row["state"]["tp1_filled_qty"] == 1.0
    assert row["state"]["trail_stop"] == 1985.0
    assert row["state"]["profit_mode"] == "TREND_RIDE"
    assert row["remaining_qty"] == 1.0


def test_active_watchlist_candidates_are_merged_even_when_scanners_drop_them():
    memory = {"watchlist": {
        "BTC": {
            "symbol": "BTC/USDT:USDT",
            "exchange_symbol": "BTC/USDT:USDT",
            "side": "BUY",
            "decision_state": DecisionState.WAITING_FOR_RETEST.value,
            "last_update": 1_700_000_000.0,
        }
    }}
    merged = bridge.merge_candidates(memory)
    assert "BTC" in merged
    assert "unified_watchlist_active" in merged["BTC"]["sources"]


def test_temporary_market_data_failure_keeps_candidate_waiting_not_unknown():
    memory = {"watchlist": {
        "BTC": {
            "symbol": "BTC/USDT:USDT",
            "exchange_symbol": "BTC/USDT:USDT",
            "side": "BUY",
            "decision_state": DecisionState.ENTRY_READY.value,
            "event_id": "old-event",
            "structural_stop": 98.0,
            "last_update": 1_700_000_000.0,
        }
    }}
    bridge.update_unified_watchlist(memory, lambda _symbol: None, max_items=20, batch_size=20)
    candidate = memory["watchlist"]["BTC"]
    assert candidate["decision_state"] == DecisionState.WAITING_FOR_CONFIRMATION.value
    assert candidate["data_quality"] == "DATA_UNAVAILABLE"
    assert candidate["event_id"] is None
    assert candidate["structural_stop"] is None
    assert candidate["data_unavailable_since"] > 0


def test_active_candidate_is_reanalyzed_in_both_directions_without_scanner_feed(monkeypatch):
    memory = {"watchlist": {
        "ETH": {
            "symbol": "ETH/USDT:USDT",
            "exchange_symbol": "ETH/USDT:USDT",
            "side": "BUY",
            "decision_state": DecisionState.WAITING_FOR_RETEST.value,
            "last_update": 1_700_000_000.0,
        }
    }}
    calls = []
    def fake_analyze(symbol, side, frame):
        calls.append((symbol, side))
        return {
            "symbol": symbol, "side": side,
            "decision_state": DecisionState.WAITING_FOR_RETEST.value,
            "decision_setup_type": "TREND_CONTINUATION_RETEST",
            "score": 50, "golden_zone": {"score": 5},
            "last_update": 1_700_000_100.0,
        }
    monkeypatch.setattr(bridge, "analyze_symbol", fake_analyze)
    bridge.update_unified_watchlist(memory, lambda _symbol: object(), max_items=20, batch_size=20)
    assert ("ETH/USDT:USDT", "BUY") in calls
    assert ("ETH/USDT:USDT", "SELL") in calls
    assert memory["watchlist"]["ETH"]["decision_state"] == DecisionState.WAITING_FOR_RETEST.value



def test_failed_auction_requires_minimum_trigger_volume():
    assert _failed_auction_trigger_volume_valid({"volume_ratio": 0.85}) is True
    assert _failed_auction_trigger_volume_valid({"volume_ratio": 0.5162}) is False


def test_failed_auction_missing_trigger_volume_fails_closed():
    assert _failed_auction_trigger_volume_valid({}) is False
    assert _failed_auction_trigger_volume_valid({"volume_ratio": None}) is False


def test_fully_filled_or_invalidated_fvg_is_not_a_retest_zone():
    for status in ("FULLY_FILLED", "INVALIDATED"):
        zones = _zone_retest_candidates({
            "location_first_required": True,
            "fvg": {"status": status, "direction": "BEARISH", "lower": 99.0,
                    "upper": 101.0, "timestamp": 1_700_000_000_000},
        }, fallback_level=100.0, atr=1.0, side="SELL")
        assert not any(zone[2] == "FVG" for zone in zones)



def test_failed_auction_volume_gate_blocks_weak_trigger_at_engine_level(monkeypatch):
    engine = ReversalEngine()
    frame = _failed_auction_sell_frame()
    monkeypatch.setattr("roro_institutional._find_failed_auction", lambda *_a, **_k: {
        "level": 110.0, "breach_idx": 63, "reclaim_idx": 64, "extreme_idx": 63,
    })
    monkeypatch.setattr(
        "roro_institutional._confirmed_pivots",
        lambda *_a, **_k: ([(20, 105.0)], [(30, 95.0)]),
    )
    monkeypatch.setattr(
        "roro_institutional._zone_retest_candidates",
        lambda *_a, **_k: [(99.0, 101.0, "ORDER_BLOCK", None)],
    )
    decision = engine.analyze("LINK/USDT:USDT", "SELL", frame, context={
        "volume_ratio": 0.5162, "location_first_required": False,
    })
    assert decision.setup_type == "FAILED_AUCTION_REVERSAL"
    assert decision.state == DecisionState.WAITING_FOR_CONFIRMATION.value
    assert decision.reason == "failed_auction_trigger_volume_weak"


def test_failed_auction_without_post_mss_retest_never_becomes_entry_ready(monkeypatch):
    engine = ReversalEngine()
    monkeypatch.setattr("roro_institutional._find_failed_auction", lambda *_a, **_k: {
        "level": 110.0, "breach_idx": 63, "reclaim_idx": 64, "extreme_idx": 63,
    })
    monkeypatch.setattr("roro_institutional._confirmed_pivots",
                        lambda *_a, **_k: ([(20, 105.0)], [(30, 95.0)]))
    monkeypatch.setattr("roro_institutional._zone_retest_candidates", lambda *_a, **_k: [])
    decision = engine.analyze("LINK/USDT:USDT", "SELL", _failed_auction_sell_frame(), context={
        "volume_ratio": 1.0, "location_first_required": True,
    })
    assert decision.state == DecisionState.WAITING_FOR_RETEST.value
    assert decision.state != DecisionState.ENTRY_READY.value


def test_failed_auction_setup_identity_is_derived_by_production_engine(monkeypatch):
    engine = ReversalEngine()
    frame = _failed_auction_sell_frame()
    monkeypatch.setattr("roro_institutional._find_failed_auction", lambda *_a, **_k: {
        "level": 110.0, "breach_idx": 63, "reclaim_idx": 64, "extreme_idx": 63,
    })
    monkeypatch.setattr(
        "roro_institutional._confirmed_pivots",
        lambda *_a, **_k: ([(20, 105.0)], [(30, 95.0)]),
    )
    monkeypatch.setattr(
        "roro_institutional._zone_retest_candidates",
        lambda *_a, **_k: [(99.0, 101.0, "ORDER_BLOCK", None)],
    )
    context = {"volume_ratio": 1.0, "location_first_required": False}
    decision = engine.analyze("LINK/USDT:USDT", "SELL", frame, context=context)
    repeated = engine.analyze("LINK/USDT:USDT", "SELL", frame, context=context)
    assert decision.state == DecisionState.ENTRY_READY.value
    assert decision.setup_type == "FAILED_AUCTION_REVERSAL"
    assert decision.setup_identity
    assert decision.setup_identity == repeated.setup_identity


def test_new_sweep_reclaim_gets_a_distinct_setup_identity(monkeypatch):
    engine = ReversalEngine()
    frame = _failed_auction_sell_frame()
    event = {"level": 110.0, "breach_idx": 63, "reclaim_idx": 64, "extreme_idx": 63}
    monkeypatch.setattr("roro_institutional._find_failed_auction", lambda *_a, **_k: dict(event))
    monkeypatch.setattr("roro_institutional._confirmed_pivots",
                        lambda *_a, **_k: ([(20, 105.0)], [(30, 95.0)]))
    monkeypatch.setattr("roro_institutional._zone_retest_candidates",
                        lambda *_a, **_k: [(99.0, 101.0, "ORDER_BLOCK", None)])
    context = {"volume_ratio": 1.0, "location_first_required": False}
    first = engine.analyze("LINK/USDT:USDT", "SELL", frame, context=context)
    frame.loc[61, ["open", "high", "low", "close"]] = [111.0, 112.0, 110.2, 111.5]
    frame.loc[62, ["open", "high", "low", "close"]] = [110.5, 111.0, 108.5, 109.5]
    event.update({"breach_idx": 61, "reclaim_idx": 62, "extreme_idx": 61})
    second = engine.analyze("LINK/USDT:USDT", "SELL", frame, context=context)
    assert first.setup_identity
    assert second.setup_identity
    assert first.setup_identity != second.setup_identity



def test_setup_dedupe_is_idempotent_after_confirmed_failed_attempt(tmp_path):
    journal = TradeJournal(str(tmp_path / "failed_attempt_setup.sqlite3"))
    setup_identity = "same-link-failed-auction"
    assert journal.consume_setup(setup_identity, "trade-attempt-1") is True
    assert journal.is_setup_consumed(setup_identity) is True
    # Retrying with a newly generated authorization event cannot submit again.
    assert journal.consume_setup(setup_identity, "trade-attempt-2") is False
