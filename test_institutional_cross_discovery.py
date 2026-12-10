import numpy as np
import pandas as pd

from institutional_cross_discovery import discover_cross_events, scan_market_cross_events, expire_events


def frame(n=80):
    ts = 1_700_000_000_000 + np.arange(n) * 900_000
    close = np.full(n, 100.0)
    close[-4:] = [99.0, 98.0, 104.0, 106.0]
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({
        "timestamp": ts, "open": open_, "high": np.maximum(open_, close) + 0.5,
        "low": np.minimum(open_, close) - 0.5, "close": close,
        "volume": np.full(n, 100.0),
    })


def test_discovers_only_closed_cross_and_emits_a_stable_identity():
    data = frame()
    now = int(data.timestamp.iloc[-1] + 900_000)
    events, stats = discover_cross_events(data, "BTC/USDT:USDT", now_ms=now)
    assert stats["state"] == "OK"
    assert events
    event = events[-1]
    assert event.direction == "BUY"
    assert event.timeframe == "15m"
    assert event.event_id.endswith(str(event.cross_timestamp)[-20:]) is False
    assert event.cross_timestamp < now
    assert event.atr > 0


def test_forming_last_candle_is_ignored():
    data = frame()
    now = int(data.timestamp.iloc[-1] + 899_999)
    events, _ = discover_cross_events(data, "BTCUSDT", now_ms=now)
    assert all(event.cross_timestamp < data.timestamp.iloc[-1] for event in events)


def test_market_scan_is_bounded_and_repeated_scan_has_same_event_ids():
    calls = []
    data = frame()
    def fetch(symbol):
        calls.append(symbol)
        return data
    first, stats = scan_market_cross_events(["BTCUSDT", "ETHUSDT"], fetch, now_ms=int(data.timestamp.iloc[-1] + 900_000))
    second, _ = scan_market_cross_events(["BTCUSDT", "ETHUSDT"], fetch, now_ms=int(data.timestamp.iloc[-1] + 900_000))
    assert stats["symbols_scanned"] == 2
    assert len(calls) == 4
    assert {x["event_id"] for x in first} == {x["event_id"] for x in second}
    assert all(x["symbol"] in {"BTCUSDT", "ETHUSDT"} for x in first)


def test_expired_event_is_retained_as_history_but_not_active():
    event = {"event_id": "x", "event_status": "ACTIVE", "expires_at": 1000}
    active, expired = expire_events([event], now_ms=1001)
    assert active == []
    assert expired == 1
    assert event["event_status"] == "EXPIRED"


def test_market_scan_stops_before_fetch_when_trade_mode_is_active():
    calls = []
    data = frame()
    events, stats = scan_market_cross_events(["BTCUSDT", "ETHUSDT"],
        lambda symbol: calls.append(symbol) or data, should_stop=lambda: True)
    assert events == []
    assert calls == []
    assert stats["stopped_early"] is True


def test_scanner_allows_discovery_only_when_active_position_is_reconciled(monkeypatch):
    import ggpbot
    monkeypatch.setitem(ggpbot.STATE, "open", True)
    monkeypatch.setitem(ggpbot.TRADE_STATE, "in_position", True)
    monkeypatch.setitem(ggpbot.MEMORY, "position_status", "OPEN")
    assert ggpbot._scanner_eligibility() == (True, "ACTIVE_POSITION_DISCOVERY_ONLY")
    # Discovery permission must never authorize a second live entry.
    assert ggpbot._entry_authorized_for("BTC/USDT:USDT", "BUY", "RORO_INSTITUTIONAL") is False


def test_scanner_fails_closed_when_active_position_state_is_not_reconciled(monkeypatch):
    import ggpbot
    monkeypatch.setitem(ggpbot.STATE, "open", True)
    monkeypatch.setitem(ggpbot.TRADE_STATE, "in_position", True)
    monkeypatch.setitem(ggpbot.MEMORY, "position_status", "UNKNOWN")
    assert ggpbot._scanner_eligibility() == (False, "POSITION_STATE_UNVERIFIED")


def test_watchlist_refresh_continues_discovery_during_reconciled_active_trade(monkeypatch):
    import ggpbot
    monkeypatch.setitem(ggpbot.STATE, "open", True)
    monkeypatch.setitem(ggpbot.TRADE_STATE, "in_position", True)
    monkeypatch.setitem(ggpbot.MEMORY, "position_status", "OPEN")
    existing = {"BTC": {"decision_state": "WAITING_FOR_CONFIRMATION"}}
    ggpbot.MEMORY["watchlist"] = existing
    calls = []
    monkeypatch.setattr(ggpbot, "update_unified_watchlist", lambda *a, **k: calls.append(True) or existing)
    monkeypatch.setattr(ggpbot, "_integration_fetch_frame", lambda *_a, **_k: frame())
    monkeypatch.setattr(ggpbot, "_enrich_with_existing_gpp_engines", lambda *_a, **_k: {})
    assert ggpbot.refresh_unified_institutional_watchlist(force=True) is existing
    assert calls == [True]
    assert ggpbot.MEMORY["scanner_mode"] == "ACTIVE_TRADE_MANAGEMENT_WITH_DISCOVERY"


def _entry_authority_context(ggpbot, cross_event_id, institutional_event_id, cross_timestamp):
    symbol = "BTC/USDT:USDT"
    canonical = ggpbot.roro_canonical_symbol(symbol)
    pattern = "PATTERN_B_INSTITUTIONAL_TREND_CONTINUATION"
    return {
        "entry_authority": "UNIFIED_WATCHLIST",
        "setup_type": "TREND_CONTINUATION_RETEST",
        "entry_pattern": pattern,
        "institutional_event_id": institutional_event_id,
        "event_id": institutional_event_id,  # legacy internal alias
        "cross_event_id": cross_event_id,
        "ema9_vwap_cross": {
            "valid": True,
            "direction": "BULLISH",
            "cross_timestamp": cross_timestamp,
        },
        "candle_timeframe": str(ggpbot.INTERVAL),
        "symbol": canonical,
        "side": "BUY",
        "authorization": {
            "authority": "UNIFIED_WATCHLIST",
            "event_id": institutional_event_id,
            "institutional_event_id": institutional_event_id,
            "cross_event_id": cross_event_id,
            "entry_pattern": pattern,
            "cross_timestamp": cross_timestamp,
            "symbol": canonical,
            "side": "BUY",
        },
    }


def test_distinct_cross_and_institutional_event_ids_are_authorized(monkeypatch):
    import time
    import ggpbot

    now_ms = int(time.time() * 1000)
    cross_timestamp = now_ms - 60_000
    cross_event_id = "CROSS-independent-identity"
    institutional_event_id = "institutional-setup-independent-id"
    canonical = ggpbot.roro_canonical_symbol("BTC/USDT:USDT")
    monkeypatch.setitem(ggpbot.MEMORY, "ema9_vwap_cross_events", [{
        "event_id": cross_event_id,
        "symbol": canonical,
        "direction": "BUY",
        "timeframe": str(ggpbot.INTERVAL),
        "cross_timestamp": cross_timestamp,
        "event_status": "ACTIVE",
        "expires_at": now_ms + 900_000,
    }])
    ggpbot._ENTRY_AUTHORITY_LOCAL.context = _entry_authority_context(
        ggpbot, cross_event_id, institutional_event_id, cross_timestamp
    )
    try:
        assert ggpbot._validate_cross_event_authorization(
            ggpbot._get_institutional_entry_context(), canonical, "BUY"
        ) == (True, "CROSS_EVENT_VALID")
        assert ggpbot._entry_authorized_for(
            "BTC/USDT:USDT", "BUY", "RORO_INSTITUTIONAL"
        ) is True
    finally:
        ggpbot._ENTRY_AUTHORITY_LOCAL.context = None


def test_institutional_event_identity_mismatch_fails_closed(monkeypatch):
    import time
    import ggpbot

    now_ms = int(time.time() * 1000)
    cross_timestamp = now_ms - 60_000
    cross_event_id = "CROSS-independent-identity"
    canonical = ggpbot.roro_canonical_symbol("BTC/USDT:USDT")
    monkeypatch.setitem(ggpbot.MEMORY, "ema9_vwap_cross_events", [{
        "event_id": cross_event_id,
        "symbol": canonical,
        "direction": "BUY",
        "timeframe": str(ggpbot.INTERVAL),
        "cross_timestamp": cross_timestamp,
        "event_status": "ACTIVE",
        "expires_at": now_ms + 900_000,
    }])
    context = _entry_authority_context(
        ggpbot, cross_event_id, "institutional-setup-id", cross_timestamp
    )
    context["event_id"] = "different-institutional-id"
    ggpbot._ENTRY_AUTHORITY_LOCAL.context = context
    try:
        assert ggpbot._entry_authorized_for(
            "BTC/USDT:USDT", "BUY", "RORO_INSTITUTIONAL"
        ) is False
    finally:
        ggpbot._ENTRY_AUTHORITY_LOCAL.context = None


def test_cross_event_identity_is_not_substituted_by_institutional_event_id(monkeypatch):
    import time
    import ggpbot

    now_ms = int(time.time() * 1000)
    cross_timestamp = now_ms - 60_000
    canonical = ggpbot.roro_canonical_symbol("BTC/USDT:USDT")
    monkeypatch.setitem(ggpbot.MEMORY, "ema9_vwap_cross_events", [{
        "event_id": "CROSS-real-event",
        "symbol": canonical,
        "direction": "BUY",
        "timeframe": str(ggpbot.INTERVAL),
        "cross_timestamp": cross_timestamp,
        "event_status": "ACTIVE",
        "expires_at": now_ms + 900_000,
    }])
    context = _entry_authority_context(
        ggpbot, "institutional-setup-id-used-by-mistake", "institutional-setup-id",
        cross_timestamp
    )
    ggpbot._ENTRY_AUTHORITY_LOCAL.context = context
    try:
        assert ggpbot._entry_authorized_for(
            "BTC/USDT:USDT", "BUY", "RORO_INSTITUTIONAL"
        ) is False
    finally:
        ggpbot._ENTRY_AUTHORITY_LOCAL.context = None

def test_watchlist_cross_identity_survives_fresh_analysis_and_reaches_execute_entry(monkeypatch):
    """Exercise Watchlist -> fresh analysis -> authorization -> execute_entry boundary."""
    import time
    import ggpbot

    now_ms = int(time.time() * 1000)
    symbol = "BTC/USDT:USDT"
    canonical = ggpbot.roro_canonical_symbol(symbol)
    institutional_event_id = "institutional-setup-integration-1"
    cross_event_id = "ema9-vwap-cross-integration-1"
    cross_timestamp = now_ms - 60_000
    pattern = "PATTERN_B_INSTITUTIONAL_TREND_CONTINUATION"
    cross_meta = {"valid": True, "direction": "BULLISH", "cross_timestamp": cross_timestamp}
    event = {
        "event_id": cross_event_id, "symbol": canonical, "direction": "BUY",
        "timeframe": str(ggpbot.INTERVAL), "cross_timestamp": cross_timestamp,
        "event_status": "ACTIVE", "expires_at": now_ms + 900_000,
    }
    monkeypatch.setitem(ggpbot.MEMORY, "ema9_vwap_cross_events", [event])
    item = {
        "symbol": canonical, "exchange_symbol": symbol, "side": "BUY",
        "decision_state": "ENTRY_READY", "event_id": institutional_event_id,
        "cross_event_id": cross_event_id, "ema9_vwap_cross": dict(cross_meta),
        "entry_pattern": pattern, "setup_type": "TREND_CONTINUATION_RETEST",
        "decision_setup_type": "TREND_CONTINUATION_RETEST",
        "structural_stop": 98.0, "price": 100.0, "atr": 1.0, "score": 90.0,
        "order_block": {"valid": True, "distance_atr": 0.2, "strength": 8.0,
                        "low": 99.0, "high": 100.5, "impulse_timestamp": cross_timestamp},
        "evidence": ["retest:confirmed"],
    }
    monkeypatch.setitem(ggpbot.MEMORY, "watchlist", {canonical: item})
    monkeypatch.setitem(ggpbot.MEMORY, "_unified_watchlist_refresh_ok", True)
    monkeypatch.setitem(ggpbot.MEMORY, "position_status", "FLAT")
    monkeypatch.setitem(ggpbot.STATE, "open", False)
    monkeypatch.setitem(ggpbot.TRADE_STATE, "in_position", False)
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", False)
    monkeypatch.setattr(ggpbot, "RECOVERY_BLOCK_ENTRIES", False)
    monkeypatch.setattr(ggpbot, "daily_loss_cooldown_active", lambda: False)
    monkeypatch.setattr(ggpbot, "refresh_unified_institutional_watchlist", lambda: None)
    monkeypatch.setattr(ggpbot, "_integration_fetch_frame", lambda *_a, **_k: frame())
    monkeypatch.setattr(ggpbot, "roro_validate_closed_frame", lambda df, **_k: df)
    monkeypatch.setattr(ggpbot, "validate_dataframe", lambda *_a, **_k: True)
    monkeypatch.setattr(ggpbot, "_roro_timeframe_seconds", lambda *_a, **_k: 900)
    monkeypatch.setattr(ggpbot, "roro_analyze_symbol_both", lambda *_a, **_k: {
        "decision_state": "ENTRY_READY", "side": "BUY", "event_id": institutional_event_id,
        "ema9_vwap_cross": dict(cross_meta), "entry_pattern": pattern,
        "setup_type": "TREND_CONTINUATION_RETEST",
        "decision_setup_type": "TREND_CONTINUATION_RETEST",
        "structural_stop": 98.0, "price": 100.0, "atr": 1.0, "score": 90.0,
        "order_block": dict(item["order_block"]), "evidence": ["retest:confirmed"],
    })
    monkeypatch.setattr(ggpbot, "_enrich_with_existing_gpp_engines", lambda *_a, **_k: {})
    monkeypatch.setattr(ggpbot, "compute_atr", lambda df: pd.Series([1.0] * len(df), index=df.index))
    monkeypatch.setattr(ggpbot, "get_ticker_safe", lambda *_a, **_k: 100.0)
    monkeypatch.setattr(ggpbot, "validate_location_zone", lambda *_a, **_k: {"valid": True})
    monkeypatch.setattr(ggpbot, "compute_sl_tp", lambda *_a, **_k: (98.0, 101.0, 102.0))
    monkeypatch.setattr(ggpbot, "is_strong_candidate", lambda *_a, **_k: False)
    monkeypatch.setattr(ggpbot, "_persist_trade_journal_start", lambda *_a, **_k: None)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", None)
    monkeypatch.setattr(ggpbot.RORO_ENTRY_AUTHORITY, "consume", lambda *_a, **_k: None)

    messages = []
    monkeypatch.setattr(ggpbot, "log_execution", lambda message, *a, **k: messages.append(str(message)))
    calls = []
    def execute_entry_spy(*args, **kwargs):
        context = ggpbot._get_institutional_entry_context()
        calls.append((args, dict(context)))
        assert context["event_id"] == institutional_event_id
        assert context["institutional_event_id"] == institutional_event_id
        assert context["cross_event_id"] == cross_event_id
        assert context["authorization"]["event_id"] == institutional_event_id
        assert context["authorization"]["cross_event_id"] == cross_event_id
        assert ggpbot._entry_authorized_for(symbol, "BUY", "RORO_INSTITUTIONAL") is True
        return True
    monkeypatch.setattr(ggpbot, "execute_entry", execute_entry_spy)

    result = ggpbot.smart_opportunity_selection()
    assert result is True, "\\n".join(messages)
    assert len(calls) == 1
    assert item["cross_event_id"] == cross_event_id
