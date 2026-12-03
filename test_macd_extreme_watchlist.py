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


def test_production_entry_authority_requires_macd_event_and_unified_watchlist():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "ggpbot.py").read_text(encoding="utf-8")
    gate_start = source.index("def _entry_authorized_for(")
    gate_end = source.index("\\ndef smart_opportunity_selection(", gate_start)
    gate = source[gate_start:gate_end]
    assert 'context.get("entry_authority") == "UNIFIED_WATCHLIST"' in gate
    assert 'context.get("macd_extreme_event_id")' in gate
    assert 'context.get("macd_cross_side")' in gate
    assert 'str(entry_type or "").upper() == "RORO_INSTITUTIONAL"' in gate


def test_macd_events_are_merged_into_existing_institutional_analyzer():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "ggp_institutional_bridge.py").read_text(encoding="utf-8")
    assert '("macd_extreme_candidates", memory.get("macd_extreme_candidates", []), None)' in source
    assert 'entry["macd_cross_side"] = side' in source
    assert 'results = [row for row in results if str(row.get("side") or "").upper() == macd_side]' in source


def test_open_position_has_only_one_production_call_site():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "ggpbot.py").read_text(encoding="utf-8")
    assert source.count("def open_position(") == 1
    assert source.count("open_position(side, qty, symbol") == 1
    assert "order = open_position(side, qty, symbol" in source
