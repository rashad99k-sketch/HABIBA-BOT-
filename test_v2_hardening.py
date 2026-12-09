import threading
import time

import pandas as pd


def test_scanner_eligibility_blocks_unknown_and_recovery_states(monkeypatch):
    import ggpbot

    monkeypatch.setitem(ggpbot.STATE, "open", False)
    monkeypatch.setitem(ggpbot.TRADE_STATE, "in_position", False)
    monkeypatch.setattr(ggpbot, "RECOVERY_BLOCK_ENTRIES", False)
    for status in ("UNKNOWN", "OPEN_RECOVERY_PENDING", "MULTIPLE_OPEN", "EXCHANGE_SYNC_FAILED"):
        monkeypatch.setitem(ggpbot.MEMORY, "position_status", status)
        allowed, reason = ggpbot._scanner_eligibility()
        assert not allowed
        assert reason == f"POSITION_STATUS_{status}"


def test_scanner_eligibility_allows_reconciled_flat(monkeypatch):
    import ggpbot

    monkeypatch.setitem(ggpbot.STATE, "open", False)
    monkeypatch.setitem(ggpbot.TRADE_STATE, "in_position", False)
    monkeypatch.setattr(ggpbot, "RECOVERY_BLOCK_ENTRIES", False)
    monkeypatch.setitem(ggpbot.MEMORY, "position_status", "FLAT")
    for key in ("execution_unresolved", "recovery_hold", "position_sync_failed", "close_unverified"):
        monkeypatch.setitem(ggpbot.STATE, key, False)
    allowed, reason = ggpbot._scanner_eligibility()
    assert (allowed, reason) == (True, "FLAT_RECONCILED")


def test_scanner_cache_metrics_are_thread_safe_and_hits_do_not_fetch(monkeypatch):
    import ggpbot

    frame = pd.DataFrame({"timestamp": [1], "open": [1.0], "high": [1.1],
                          "low": [0.9], "close": [1.0], "volume": [10.0]})
    calls = []
    monkeypatch.setattr(ggpbot, "get_ohlcv_safe", lambda *args, **kwargs: calls.append(1) or frame)
    with ggpbot._SCANNER_FRAME_CACHE_LOCK:
        ggpbot._SCANNER_FRAME_CACHE.clear()
        for key in ggpbot._SCANNER_CACHE_METRICS:
            ggpbot._SCANNER_CACHE_METRICS[key] = 0
    first = ggpbot._get_scanner_frame("BTC/USDT", 150)
    assert first is not None
    barrier = threading.Barrier(12)

    def worker():
        barrier.wait()
        assert ggpbot._get_scanner_frame("BTC/USDT", 150) is not None

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    metrics = ggpbot._scanner_cache_metrics_snapshot()
    assert metrics["fetches"] == 1
    assert metrics["hits"] == 12
    assert len(calls) == 1


def test_cross_event_identity_rejects_wrong_symbol_and_expired_event(monkeypatch):
    import ggpbot

    now_ms = int(time.time() * 1000)
    event = {
        "event_id": "CROSS-test",
        "symbol": "BTC/USDT",
        "direction": "BUY",
        "timeframe": "15m",
        "cross_timestamp": now_ms - 900_000,
        "expires_at": now_ms + 900_000,
        "event_status": "ACTIVE",
    }
    monkeypatch.setitem(ggpbot.MEMORY, "ema9_vwap_cross_events", [event])
    context = {
        "event_backed": True,
        "cross_event_id": "CROSS-test",
        "event_id": "CROSS-test",
        "candle_timeframe": "15m",
        "ema9_vwap_cross": {"cross_timestamp": event["cross_timestamp"]},
    }
    ok, reason = ggpbot._validate_cross_event_authorization(context, "ETH/USDT", "BUY")
    assert (ok, reason) == (False, "CROSS_EVENT_SYMBOL_MISMATCH")
    event["expires_at"] = now_ms - 1
    ok, reason = ggpbot._validate_cross_event_authorization(
        context, ggpbot.roro_canonical_symbol("BTC/USDT"), "BUY"
    )
    assert (ok, reason) == (False, "CROSS_EVENT_EXPIRED")
