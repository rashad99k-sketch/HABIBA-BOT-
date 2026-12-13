"""PAPER-mode order isolation: direct low-level calls must never hit CCXT create_order."""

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
    cross_event_id = "BUY:EMA9_SESSION_VWAP:1700000000000:RETEST:1700000900000:TRIGGER:1700000900000:ZONE:test-zone"
    context = {
        "entry_authority": "UNIFIED_WATCHLIST",
        "entry_type": "RORO_INSTITUTIONAL",
        "setup_type": "TREND_CONTINUATION_RETEST",
        "event_id": "paper-direct-call-test-event",
        "cross_event_id": cross_event_id,
        "symbol": canonical,
        "side": "BUY",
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
