import pandas as pd

import ggp_institutional_bridge as bridge
from roro_institutional import (
    DecisionState,
    InstitutionalDecision,
    UnifiedEntryAuthority,
    _find_failed_auction,
    _is_rejection_confirmation,
    ReversalEngine,
    ContinuationEngine,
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



def test_rejection_confirmation_requires_directional_close_and_real_wick():
    bullish = pd.Series({"open": 101.0, "high": 102.0, "low": 99.0, "close": 101.8})
    bearish = pd.Series({"open": 101.8, "high": 102.0, "low": 99.0, "close": 101.0})
    weak_touch = pd.Series({"open": 101.0, "high": 102.0, "low": 99.0, "close": 100.2})
    assert _is_rejection_confirmation(bullish, "BUY", 100.0, 101.0)
    assert _is_rejection_confirmation(
        pd.Series({"open": 101.8, "high": 102.0, "low": 99.0, "close": 99.2}),
        "SELL", 100.0, 101.0,
    )
    assert not _is_rejection_confirmation(bearish, "BUY", 100.0, 101.0)
    assert not _is_rejection_confirmation(weak_touch, "BUY", 100.0, 101.0)


def test_failed_auction_can_enter_on_the_same_closed_rejection_retest(monkeypatch):
    import roro_institutional as institutional

    n = 63
    ts = [1_700_000_000_000 + i * 900_000 for i in range(n)]
    close = [100.2] * n
    open_ = [100.0] * n
    high = [100.5] * n
    low = [99.5] * n
    open_[59], high[59], low[59], close[59] = 98.0, 98.5, 97.5, 98.0
    open_[60], high[60], low[60], close[60] = 98.5, 101.2, 98.3, 100.8
    open_[61], high[61], low[61], close[61] = 100.9, 102.0, 100.7, 101.8
    open_[62], high[62], low[62], close[62] = 101.0, 102.0, 99.5, 101.8
    frame = pd.DataFrame({
        "timestamp": ts, "open": open_, "high": high, "low": low,
        "close": close, "volume": [1000.0] * n,
    })
    monkeypatch.setattr(institutional, "_find_failed_auction", lambda *_a, **_k: {
        "level": 98.0, "breach_idx": 59, "reclaim_idx": 60, "extreme_idx": 59,
    })
    monkeypatch.setattr(institutional, "_confirmed_pivots", lambda *_a, **_k: ([(55, 101.0)], []))
    monkeypatch.setattr(institutional, "_zone_retest_candidates", lambda *_a, **_k: [
        (100.0, 101.0, "ORDER_BLOCK", int(frame.timestamp.iloc[58])),
    ])

    decision = ReversalEngine().analyze("BTC/USDT", "BUY", frame)
    assert decision.state == DecisionState.ENTRY_READY.value
    assert decision.setup_type == "FAILED_AUCTION_REVERSAL"
    assert "post_mss_retest:ORDER_BLOCK" in decision.evidence
    assert "directional_trigger" in decision.evidence


def test_continuation_can_enter_on_same_closed_rejection_retest(monkeypatch):
    import roro_institutional as institutional

    n = 70
    ts = [1_700_000_000_000 + i * 900_000 for i in range(n)]
    close = [100.0 + 0.12 * i for i in range(n)]
    open_ = [value - 0.1 for value in close]
    high = [value + 0.5 for value in close]
    low = [value - 0.5 for value in close]
    volume = [100.0] * n
    open_[65], high[65], low[65], close[65], volume[65] = 106.0, 108.5, 105.5, 108.0, 200.0
    open_[69], high[69], low[69], close[69] = 109.5, 110.0, 108.5, 109.7
    frame = pd.DataFrame({
        "timestamp": ts, "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    })

    def pivots(history, **_kwargs):
        return ([(60, 105.0)], []) if len(history) > 60 else ([], [])

    monkeypatch.setattr(institutional, "_atr", lambda *_a, **_k: 1.0)
    monkeypatch.setattr(institutional, "_confirmed_pivots", pivots)
    monkeypatch.setattr(institutional, "_zone_retest_candidates", lambda *_a, **_k: [
        (109.3, 109.6, "ORDER_BLOCK", int(frame.timestamp.iloc[60])),
    ])

    decision = ContinuationEngine().analyze(
        "BTC/USDT", "BUY", frame,
        context={"location_first_required": True},
    )
    assert decision.state == DecisionState.ENTRY_READY.value
    assert decision.setup_type == "TREND_CONTINUATION_RETEST"
    assert "post_retest_trigger" in decision.evidence
