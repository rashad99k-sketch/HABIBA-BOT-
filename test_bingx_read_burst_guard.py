"""Regression tests for bounded BingX native-stop evidence reads."""
from bingx_protection import fetch_native_stop_evidence
from naiso_api_resilience import ApiResilience, CircuitOpenError


def test_native_stop_evidence_uses_one_unified_and_two_authoritative_reads():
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
    assert first[1] is True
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
    assert metrics["endpoints"]["bingx.swap.openOrders"]["state"] == "HALF_OPEN"



def test_bingx_open_order_aliases_share_one_cooldown():
    from naiso_api_resilience import normalize_api_endpoint

    canonical = normalize_api_endpoint("fetch_open_orders")
    assert canonical == "bingx.swap.openOrders"
    assert normalize_api_endpoint("swapV2PrivateGetTradeOpenOrders") == canonical
    assert normalize_api_endpoint(
        "unbound_method", ({"symbol": "ROSE-USDT", "type": "STOP_MARKET"},)
    ) == canonical
    assert normalize_api_endpoint(
        "unbound_method", ({"symbol": "ROSE-USDT", "type": "TRIGGER_MARKET"},)
    ) == canonical


def test_bingx_frequency_disabled_period_is_rate_limited():
    from naiso_api_resilience import classify_api_error

    exc = RuntimeError(
        "bingx code:100410:The endpoint trigger frequency limit rule "
        "is currently in the disabled period"
    )
    result = classify_api_error(exc, method="bingx.swap.openOrders")
    assert result.kind == "RATE_LIMITED"
    assert result.retryable is True


def test_unbound_conditional_read_alias_opens_shared_circuit():
    from naiso_api_resilience import normalize_api_endpoint

    clock = [100.0]
    resilience = ApiResilience(
        failure_threshold=10, cooldown_sec=30.0,
        monotonic_fn=lambda: clock[0], sleep_fn=lambda _: None,
    )
    key = normalize_api_endpoint(
        "unbound_method", ({"symbol": "ROSE-USDT", "type": "STOP_MARKET"},)
    )
    result = resilience.record_failure(
        key, RuntimeError("bingx code:100410 frequency limit disabled period")
    )
    assert result.kind == "RATE_LIMITED"
    try:
        resilience.before_call(normalize_api_endpoint("fetch_open_orders"))
    except CircuitOpenError:
        pass
    else:
        raise AssertionError("all BingX open-order aliases must share cooldown")



def test_safe_api_call_records_read_failure_with_canonical_endpoint_key():
    from pathlib import Path

    source = Path(__file__).with_name("ggpbot.py").read_text(encoding="utf-8")
    start = source.index("def safe_api_call(")
    end = source.index("\ndef ", start + 5)
    safe_call = source[start:end]
    assert "endpoint_method = normalize_api_endpoint(method_name, args, kwargs)" in safe_call
    assert "resilience.record_failure(endpoint_method, e)" in safe_call



def test_safe_api_call_uses_classified_rate_limit_without_falling_back_to_text_guess():
    from pathlib import Path

    source = Path(__file__).with_name("ggpbot.py").read_text(encoding="utf-8")
    start = source.index("def safe_api_call(")
    end = source.index("\n# ========== TELEGRAM", start)
    safe_call = source[start:end]
    assert "failure_kind = resilience.record_failure(endpoint_method, e)" in safe_call
    assert "if failure_kind is None:" in safe_call
    assert 'is_rate_limited = ("rate limit" in str(e).lower() or "100410" in str(e))' in safe_call
    assert "failure_kind.kind == \"RATE_LIMITED\"" in safe_call


def test_safe_api_call_fences_real_aliases_after_100410(monkeypatch):
    import ggpbot
    from naiso_api_resilience import ApiResilience, CircuitOpenError

    clock = [100.0]
    resilience = ApiResilience(
        failure_threshold=10, cooldown_sec=30.0,
        monotonic_fn=lambda: clock[0], sleep_fn=lambda _: None,
    )
    monkeypatch.setattr(ggpbot, "API_RESILIENCE", resilience)
    monkeypatch.setattr(ggpbot, "rate_limit", lambda _func: None)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)

    calls = {"raw": 0, "unified": 0}

    def raw_read(params):
        calls["raw"] += 1
        raise RuntimeError(
            "bingx code:100410:The endpoint trigger frequency limit rule "
            "is currently in the disabled period"
        )

    raw_read.__name__ = "unbound_method"

    def unified_read():
        calls["unified"] += 1
        return []

    unified_read.__name__ = "fetch_open_orders"

    try:
        ggpbot.safe_api_call(raw_read, {"symbol": "ROSE-USDT", "type": "STOP_MARKET"})
    except RuntimeError as exc:
        assert "100410" in str(exc)
    else:
        raise AssertionError("100410 must propagate without retry")

    # A different CCXT alias must hit the same circuit before reaching the exchange.
    try:
        ggpbot.safe_api_call(unified_read)
    except CircuitOpenError:
        pass
    else:
        raise AssertionError("unified alias must be blocked by raw conditional-read cooldown")

    assert calls == {"raw": 1, "unified": 0}



def test_safe_api_call_does_not_retry_conditional_read_without_resilience(monkeypatch):
    import ggpbot

    monkeypatch.setattr(ggpbot, "API_RESILIENCE", None)
    monkeypatch.setattr(ggpbot, "rate_limit", lambda _func: None)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)
    calls = []

    def raw_read(params):
        calls.append(dict(params))
        raise RuntimeError(
            "bingx code:100410:The endpoint trigger frequency limit rule "
            "is currently in the disabled period"
        )

    raw_read.__name__ = "unbound_method"
    try:
        ggpbot.safe_api_call(
            raw_read, {"symbol": "ROSE-USDT", "type": "STOP_MARKET"}
        )
    except RuntimeError as exc:
        assert "100410" in str(exc)
    else:
        raise AssertionError("conditional read must fail without retry after 100410")

    assert len(calls) == 1
