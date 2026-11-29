"""Regression tests for bounded BingX native-stop evidence reads."""
from bingx_protection import fetch_native_stop_evidence
from naiso_api_resilience import ApiResilience, CircuitOpenError


def test_native_stop_evidence_reads_once_and_reuses_short_cache():
    class Exchange:
        def __init__(self):
            self.unified_calls = 0
            self.raw_calls = []
        def market(self, symbol):
            return {"id": "BTC-USDT"}
        def fetch_open_orders(self, symbol):
            self.unified_calls += 1
            return []
        def swapV2PrivateGetTradeOpenOrders(self, params):
            self.raw_calls.append(params["type"])
            return {"code": 0, "data": {"orders": []}}

    exchange = Exchange()
    first = fetch_native_stop_evidence(exchange, "BTC/USDT:USDT")
    second = fetch_native_stop_evidence(exchange, "BTC/USDT:USDT")

    assert first[1] is True and second[1] is True
    assert exchange.unified_calls == 1
    assert exchange.raw_calls == ["STOP_MARKET", "TRIGGER_MARKET"]


def test_bingx_100410_opens_immediate_read_cooldown_without_retrying():
    clock = [100.0]
    resilience = ApiResilience(
        failure_threshold=10, cooldown_sec=30.0, monotonic_fn=lambda: clock[0],
        sleep_fn=lambda _: None,
    )
    exc = RuntimeError('BingX code=100410: too many requests')
    result = resilience.record_failure("swapV2PrivateGetTradeOpenOrders", exc)

    assert result.kind == "RATE_LIMITED"
    try:
        resilience.before_call("swapV2PrivateGetTradeOpenOrders")
    except CircuitOpenError:
        pass
    else:
        raise AssertionError("conditional read must be fenced during cooldown")

    clock[0] += 31.0
    resilience.before_call("swapV2PrivateGetTradeOpenOrders")
    metrics = resilience.metrics()
    assert metrics["endpoints"]["swapV2PrivateGetTradeOpenOrders"]["state"] == "HALF_OPEN"
