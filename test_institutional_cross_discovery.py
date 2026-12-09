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


def test_existing_global_scanner_pauses_before_market_requests_when_position_is_open(monkeypatch):
    import ggpbot
    monkeypatch.setitem(ggpbot.STATE, "open", True)
    monkeypatch.setitem(ggpbot.TRADE_STATE, "in_position", True)
    monkeypatch.setattr(ggpbot, "get_usdt_perp_symbols", lambda: (_ for _ in ()).throw(AssertionError("scanner requested symbols")))
    ggpbot.run_global_discovery_scanner()
    assert ggpbot.MEMORY["discovery_scanner"]["state"] == "PAUSED_FOR_POSITION"


def test_existing_watchlist_refresh_pauses_in_active_trade_mode(monkeypatch):
    import ggpbot
    monkeypatch.setitem(ggpbot.STATE, "open", True)
    monkeypatch.setitem(ggpbot.TRADE_STATE, "in_position", True)
    existing = {"BTC": {"decision_state": "ENTRY_READY"}}
    ggpbot.MEMORY["watchlist"] = existing
    monkeypatch.setattr(ggpbot, "update_unified_watchlist", lambda *a, **k: (_ for _ in ()).throw(AssertionError("watchlist analyzed")))
    assert ggpbot.refresh_unified_institutional_watchlist(force=True) is existing
