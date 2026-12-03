from macd_extreme_watchlist import MacdExtremeWatchlist


def test_macd_watchlist_event_is_reserved_once():
    watchlist = MacdExtremeWatchlist()
    event = {
        "event_id": "event-1", "symbol": "BTC/USDT:USDT",
        "side": "BUY", "cross_timestamp": 1_000_000,
    }
    watchlist.events[event["event_id"]] = event
    assert watchlist.candidates()[0]["side"] == "BUY"
    assert watchlist.update_state("event-1", "INSTITUTIONAL_ANALYSIS")
    assert watchlist.update_state("event-1", "REJECTED", "weak_zone")
    assert watchlist.candidates() == []
    assert "event-1" in watchlist.consumed


def test_macd_watchlist_restore_requires_fresh_revalidation():
    watchlist = MacdExtremeWatchlist()
    snapshot = {
        "schema_version": 1, "saved_at": 1,
        "events": [{
            "event_id": "event-2", "symbol": "ETH/USDT:USDT",
            "side": "SELL", "cross_timestamp": 1_000_000,
            "decision_state": "ENTRY_READY",
        }],
        "consumed": {},
    }
    assert watchlist.restore(snapshot, now_ms=1_000_000 + 900_000) == 1
    row = watchlist.candidates()[0]
    assert row["decision_state"] == "WAITING_FOR_CONFIRMATION"
    assert row["fresh_revalidation_required"] is True


def test_macd_watchlist_rejects_malformed_snapshot():
    watchlist = MacdExtremeWatchlist()
    assert watchlist.restore([], now_ms=10_000_000) == 0
