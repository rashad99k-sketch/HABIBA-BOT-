"""Regression coverage for event-priority MACD institutional Watchlist processing."""
from ggp_institutional_bridge import update_unified_watchlist


def _analysis(side, state="WAITING_FOR_RETEST", reason="waiting_for_post_mss_retest"):
    return {
        "symbol": "BTC", "exchange_symbol": "BTC/USDT:USDT", "side": side,
        "decision_state": state, "entry_status": state,
        "decision_reason": reason, "rejection_reasons": [],
        "event_id": None, "structural_stop": None, "score": 50,
        "golden_zone": {"score": 50}, "icons": {},
    }


def test_active_macd_cross_is_analyzed_before_generic_rotation(monkeypatch):
    import ggp_institutional_bridge as bridge

    analyzed = []
    monkeypatch.setattr(
        bridge, "analyze_symbol",
        lambda symbol, side, frame: (analyzed.append((symbol, side)) or _analysis(side)),
    )
    memory = {
        "macd_extreme_candidates": [{
            "symbol": "BTC/USDT:USDT", "side": "BUY",
            "macd_event_id": "macd-event-1", "cross_timestamp": 1_700_000_000_000,
        }],
        "scanner_v2_sell": [{"symbol": "ETH/USDT:USDT", "side": "SELL"}],
        "watchlist": {},
    }

    result = update_unified_watchlist(
        memory, lambda _symbol: object(), max_items=10, batch_size=1,
    )

    # MACD work is first and directional; the generic candidate still gets
    # its normal two-sided institutional analysis in the same refresh.
    assert analyzed == [
        ("BTC/USDT:USDT", "BUY"),
        ("ETH/USDT:USDT", "BUY"),
        ("ETH/USDT:USDT", "SELL"),
    ]
    row = result["BTC"]
    assert row["macd_event_id"] == "macd-event-1"
    assert row["macd_label"] == "MACD BUY EXTREME CROSS"
    assert row["icons"]["macd_cross"] == "🟢"
    assert row["icons"]["macd_lifecycle"] == "🔄"
    assert row["macd_analysis_status"] == "WAITING_FOR_RETEST"
    assert "ETH" in result
    assert result["ETH"]["macd_event_id"] in (None, "")


def test_institutionally_rejected_macd_cross_is_removed_from_active_watchlist(monkeypatch):
    import ggp_institutional_bridge as bridge

    monkeypatch.setattr(
        bridge, "analyze_symbol",
        lambda _symbol, side, _frame: _analysis(
            side, state="REJECTED", reason="institutional_zone_failed",
        ),
    )
    memory = {
        "macd_extreme_candidates": [{
            "symbol": "ETH/USDT:USDT", "side": "SELL",
            "macd_event_id": "macd-event-rejected", "cross_timestamp": 1_700_000_000_000,
        }],
        "watchlist": {},
    }

    result = update_unified_watchlist(
        memory, lambda _symbol: object(), max_items=10, batch_size=1,
    )

    assert "ETH" not in result
    assert "macd-event-rejected" in memory["macd_extreme_terminal_events"]
    assert memory["macd_extreme_terminal_events"]["macd-event-rejected"]["state"] == "REJECTED"
    assert memory["macd_extreme_candidates"] == []
