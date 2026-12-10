import pandas as pd
import pytest

import ggpbot


def _prepare_entry(monkeypatch, adx_value):
    logs = []
    frame = pd.DataFrame({"close": [100.0] * 40})
    monkeypatch.setattr(ggpbot, "_entry_authorized_for", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(ggpbot, "daily_loss_cooldown_active", lambda: False)
    monkeypatch.setattr(ggpbot, "_get_institutional_entry_context", lambda: {})
    monkeypatch.setattr(ggpbot, "validate_trade_geometry", lambda **_kwargs: None)
    monkeypatch.setattr(ggpbot, "PAPER_MODE", True)
    monkeypatch.setattr(ggpbot, "MODE_LIVE", False)
    monkeypatch.setattr(ggpbot, "get_ohlcv_safe", lambda *_args, **_kwargs: frame)
    monkeypatch.setattr(
        ggpbot,
        "compute_adx",
        lambda _frame: None if adx_value is None else pd.Series([float(adx_value)]),
    )
    monkeypatch.setattr(
        ggpbot, "log_execution",
        lambda message, *_args, **_kwargs: logs.append(str(message)),
    )
    return logs


def _attempt_entry():
    return ggpbot.execute_entry(
        "BUY", "BTC/USDT:USDT", 100.0, 99.0, 102.0, 103.0,
        80.0, "ADX preflight regression", 1.0,
        "STANDARD", "RORO_INSTITUTIONAL", "STANDARD",
    )


def test_adx_below_18_blocks_before_balance_sizing_or_orderbook(monkeypatch):
    logs = _prepare_entry(monkeypatch, 12.0)
    calls = {"balance": 0, "orderbook": 0}

    def unexpected_balance(*_args, **_kwargs):
        calls["balance"] += 1
        raise AssertionError("balance/sizing path must not run below ADX floor")

    def unexpected_orderbook(*_args, **_kwargs):
        calls["orderbook"] += 1
        raise AssertionError("orderbook path must not run below ADX floor")

    monkeypatch.setattr(ggpbot, "get_available_balance_snapshot", unexpected_balance)
    monkeypatch.setattr(ggpbot, "fetch_orderbook", unexpected_orderbook)

    assert _attempt_entry() is False
    assert calls == {"balance": 0, "orderbook": 0}
    assert any("[ENTRY_BLOCKED_ADX]" in line and "ADX=12.00" in line for line in logs)
    assert not any("[ENTRY_ADX_PASS]" in line for line in logs)
    assert not any("[SIZING_REJECT]" in line for line in logs)


def test_adx_exactly_18_passes_floor_before_sizing_continues(monkeypatch):
    logs = _prepare_entry(monkeypatch, 18.0)
    calls = {"balance": 0}

    def stop_at_sizing(*_args, **_kwargs):
        calls["balance"] += 1
        raise RuntimeError("SIZING_PATH_REACHED")

    monkeypatch.setattr(ggpbot, "get_available_balance_snapshot", stop_at_sizing)

    assert _attempt_entry() is False
    assert calls["balance"] == 1
    assert any("[ENTRY_ADX_PASS]" in line and "ADX=18.00" in line for line in logs)
    assert any("SIZING_PATH_REACHED" in line for line in logs)


@pytest.mark.parametrize("adx_value", [None, float("nan")])
def test_unavailable_or_non_finite_adx_fails_closed_before_sizing(monkeypatch, adx_value):
    logs = _prepare_entry(monkeypatch, adx_value)
    calls = {"balance": 0}

    def unexpected_balance(*_args, **_kwargs):
        calls["balance"] += 1
        raise AssertionError("unavailable ADX must fail closed before sizing")

    monkeypatch.setattr(ggpbot, "get_available_balance_snapshot", unexpected_balance)

    assert _attempt_entry() is False
    assert calls["balance"] == 0
    assert any("[ENTRY_BLOCKED_ADX]" in line and "UNAVAILABLE" in line for line in logs)
