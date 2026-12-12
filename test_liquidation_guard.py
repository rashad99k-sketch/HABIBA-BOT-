"""Focused regression tests for the post-entry BingX liquidation guard."""
import os
import time
from types import SimpleNamespace

os.environ.setdefault("PAPER_MODE", "true")
os.environ.setdefault("BINGX_API_KEY", "")
os.environ.setdefault("BINGX_API_SECRET", "")

import pytest
import ggpbot


@pytest.fixture
def guard_state(monkeypatch):
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    ggpbot.STATE.update({
        "open": True,
        "current_symbol": "BTC/USDT:USDT",
        "side": "BUY",
        "entry": 100.0,
        "native_sl_original_price": 95.0,
        "native_sl_verified": True,
        "recovery_hold": False,
        "execution_unresolved": False,
        "close_reconciliation_required": False,
        "close_verified": False,
        "liquidation_price": 0.0,
        "liquidation_price_updated_at": 0.0,
    })
    monkeypatch.setattr(ggpbot, "_live_manager", None, raising=False)
    monkeypatch.setattr(ggpbot, "record_trade_management_event", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "finalize_trade_with_reality", lambda *a, **k: None)
    calls = []

    def close(symbol, *, close_reason):
        calls.append((symbol, close_reason))
        ggpbot.STATE["close_verified"] = True
        return True

    monkeypatch.setattr(ggpbot, "safe_close_position", close)
    return calls


def _snapshot(*, side="BUY", liquidation=96.0, updated_at=None, source="bingx_tristate_rest",
              entry=100.0, symbol="BTC/USDT:USDT", qty=1.0):
    return SimpleNamespace(
        symbol=symbol, side=side, entry_price=entry, qty=qty,
        liquidation_price=liquidation,
        updated_at=time.time() if updated_at is None else updated_at,
        source=source,
    )


def test_buy_closes_only_when_liquidation_is_before_native_stop(guard_state):
    assert ggpbot._liquidation_precedes_native_stop(
        "BTC/USDT:USDT", _snapshot(side="BUY", liquidation=96.0)
    ) is True
    assert len(guard_state) == 1
    assert guard_state[0][1] == "LIQUIDATION_PRECEDES_NATIVE_STOP_LOSS"


def test_buy_does_not_close_when_stop_is_before_liquidation(guard_state):
    assert ggpbot._liquidation_precedes_native_stop(
        "BTC/USDT:USDT", _snapshot(side="BUY", liquidation=94.0)
    ) is False
    assert guard_state == []


def test_sell_closes_only_when_liquidation_is_before_native_stop(guard_state):
    ggpbot.STATE.update({"side": "SELL", "native_sl_original_price": 105.0})
    assert ggpbot._liquidation_precedes_native_stop(
        "BTC/USDT:USDT", _snapshot(side="SELL", liquidation=104.0)
    ) is True
    assert len(guard_state) == 1


@pytest.mark.parametrize("snapshot_kwargs", [
    {"liquidation": 96.0, "updated_at": -30.0},
    {"liquidation": 96.0, "source": "unknown-cache"},
    {"liquidation": 96.0, "symbol": "ETH/USDT:USDT"},
    {"liquidation": 96.0, "entry": 110.0},
    {"liquidation": 0.0},
    {"liquidation": 96.0, "qty": 0.0},
])
def test_invalid_or_stale_snapshot_never_closes(guard_state, snapshot_kwargs):
    if snapshot_kwargs.get("updated_at") == -30.0:
        snapshot_kwargs = {**snapshot_kwargs, "updated_at": time.time() - 30.0}
    assert ggpbot._liquidation_precedes_native_stop(
        "BTC/USDT:USDT", _snapshot(**snapshot_kwargs)
    ) is False
    assert guard_state == []


def test_unverified_native_stop_never_falls_back_to_synthetic_stop(guard_state):
    ggpbot.STATE.update({"native_sl_verified": False, "sl": 95.0})
    assert ggpbot._liquidation_precedes_native_stop(
        "BTC/USDT:USDT", _snapshot(liquidation=96.0)
    ) is False
    ggpbot.STATE.update({"native_sl_verified": True, "native_sl_original_price": 0.0, "sl": 95.0})
    assert ggpbot._liquidation_precedes_native_stop(
        "BTC/USDT:USDT", _snapshot(liquidation=96.0)
    ) is False
    assert guard_state == []


def test_unresolved_execution_or_recovery_hold_never_sends_another_close(guard_state):
    snap = _snapshot(liquidation=96.0)
    ggpbot.STATE["execution_unresolved"] = True
    assert ggpbot._liquidation_precedes_native_stop("BTC/USDT:USDT", snap) is False
    ggpbot.STATE.update({"execution_unresolved": False, "recovery_hold": True})
    assert ggpbot._liquidation_precedes_native_stop("BTC/USDT:USDT", snap) is False
    assert guard_state == []


def test_failed_close_verification_does_not_claim_success(guard_state, monkeypatch):
    def uncertain_close(symbol, *, close_reason):
        ggpbot.STATE["close_verified"] = False
        return False

    monkeypatch.setattr(ggpbot, "safe_close_position", uncertain_close)
    assert ggpbot._liquidation_precedes_native_stop(
        "BTC/USDT:USDT", _snapshot(liquidation=96.0)
    ) is False
