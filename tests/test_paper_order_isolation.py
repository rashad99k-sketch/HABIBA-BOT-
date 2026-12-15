"""PAPER-mode order isolation: direct low-level calls must never hit CCXT create_order."""

import pandas as pd
import ggpbot


class _ExchangeSpy:
    def __init__(self):
        self.create_order_calls = []

    def market(self, symbol):
        return {"contractSize": 1.0}

    def amount_to_precision(self, symbol, amount):
        return str(amount)

    def fetch_balance(self):
        return {"free": {"USDT": 1_000.0}}

    def fetch_ticker(self, symbol):
        return {"last": 100.0}

    def create_order(self, *args, **kwargs):
        self.create_order_calls.append((args, kwargs))
        raise AssertionError("PAPER mode attempted a real exchange order")


def test_direct_open_position_in_paper_mode_never_submits_exchange_order(monkeypatch):
    exchange = _ExchangeSpy()
    symbol = "BTC/USDT:USDT"
    canonical = ggpbot.roro_canonical_symbol(symbol)
    cross_event_id = "BUY:EMA50_EMA100:1700000000000"
    zone_id = "paper-zone-1"
    latest_ts = 1_800_000_000_000
    breakout_ts = latest_ts - 900_000
    cross_ts = latest_ts - 1_800_000
    context = {
        "entry_authority": "UNIFIED_WATCHLIST",
        "entry_type": "RORO_INSTITUTIONAL",
        "setup_type": "INSTITUTIONAL_GOLDEN_CROSS",
        "event_id": "paper-direct-call-test-event",
        "cross_event_id": cross_event_id,
        "golden_cross_event_id": cross_event_id,
        "symbol": canonical,
        "side": "BUY",
        "final_entry_proof_required": True,
        "timeframe_ms": 900_000,
        "closed_candle_frame": pd.DataFrame({"timestamp": [cross_ts, breakout_ts, latest_ts]}),
        "golden_cross": {
            "state": "ENTRY_READY",
            "cross": {"status": "CONFIRMED", "cross_timestamp": cross_ts,
                      "cross_event_id": cross_event_id},
            "zone": {"zone_id": zone_id, "low": 99.5, "high": 100.5},
            "zone_quality": {"score": 85},
            "zone_event_id": zone_id,
            "retest": {"timestamp": latest_ts, "breakout_timestamp": breakout_ts,
                       "confirmed": True},
            "confirmations": {"macd": True, "tsi": True, "adx": True,
                              "volume": True, "momentum": True},
        },
        "zone_retest_gate": {"allowed": True, "cross_event_id": cross_event_id,
                             "zone_event_id": zone_id},
        "authorization": {
            "authority": "UNIFIED_WATCHLIST",
            "event_id": "paper-direct-call-test-event",
            "cross_event_id": cross_event_id,
            "symbol": canonical,
            "side": "BUY",
        },
    }

    monkeypatch.setattr(ggpbot, "PAPER_MODE", True)
    monkeypatch.setattr(ggpbot, "ex", exchange)
    monkeypatch.setattr(ggpbot, "_get_institutional_entry_context", lambda: context)
    monkeypatch.setattr(ggpbot, "safe_api_call", lambda fn, *a, **kw: fn(*a, **kw))
    monkeypatch.setattr(ggpbot, "dynamic_spread_tolerance", lambda _symbol: 0.10)
    monkeypatch.setattr(ggpbot, "get_spread_bps", lambda _symbol: 0.01)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *a, **kw: None)
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", False)

    try:
        result = ggpbot.open_position(
            "BUY", 0.25, symbol, stop_loss=95.0,
            trade_id="paper-direct-call-test",
        )
        assert result is not None
        assert result["paper"] is True
        assert result["status"] == "closed"
        assert result["filled"] == 0.25
        assert result["average"] == 100.0
        assert exchange.create_order_calls == []
    finally:
        # open_position intentionally retains the lock after a returned fill;
        # restore module state so this isolation test cannot affect other tests.
        ggpbot._ACTIVE_TRADE = False
