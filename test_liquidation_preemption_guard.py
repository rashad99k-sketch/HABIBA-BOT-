"""Regression tests for the verified BingX liquidation-before-native-SL guard."""
import os
import time
from types import SimpleNamespace

os.environ.setdefault("PAPER_MODE", "true")
os.environ.setdefault("BINGX_API_KEY", "")
os.environ.setdefault("BINGX_API_SECRET", "")

import pytest
import ggpbot


@pytest.fixture
def live_guard_state(monkeypatch, request):
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    defaults = dict(ggpbot.STATE)
    request.addfinalizer(lambda: (ggpbot.STATE.clear(), ggpbot.STATE.update(defaults)))
    ggpbot.STATE.update({
        "open": True,
        "current_symbol": "BTC/USDT:USDT",
        "side": "BUY",
        "entry": 100.0,
        "remaining_qty": 1.0,
        "exchange_qty": 1.0,
        "native_sl_original_price": 95.0,
        "native_sl_verified": True,
        "recovery_hold": False,
        "execution_unresolved": False,
        "close_reconciliation_required": False,
        "close_verified": False,
    })
    return ggpbot.STATE


def snapshot(*, side="BUY", liquidation=96.0, mark=97.0, updated_at=None,
             source="bingx_tristate_rest", symbol="BTC/USDT:USDT",
             entry=100.0, qty=1.0):
    return SimpleNamespace(
        source=source, symbol=symbol, side=side, entry_price=entry,
        qty=qty, liquidation_price=liquidation, mark_price=mark,
        updated_at=time.time() if updated_at is None else updated_at,
    )


@pytest.mark.parametrize(
    "side,entry,liquidation,stop,expected",
    [
        ("BUY", 100, 96, 95, True),
        ("BUY", 100, 94, 95, False),
        ("BUY", 100, 100, 95, False),
        ("SELL", 100, 104, 105, True),
        ("SELL", 100, 106, 105, False),
        ("SELL", 100, 100, 105, False),
        ("UNKNOWN", 100, 96, 95, False),
        ("BUY", 100, float("nan"), 95, False),
        ("SELL", 100, 104, float("inf"), False),
    ],
)
def test_liquidation_precedes_stop_geometry(side, entry, liquidation, stop, expected):
    assert ggpbot.liquidation_precedes_stop_loss(
        side, entry, liquidation, stop
    ) is expected


def test_buy_decision_closes_when_liquidation_precedes_verified_native_sl(live_guard_state):
    result = ggpbot._liquidation_preemption_decision(
        "BTC/USDT:USDT", snapshot(side="BUY", liquidation=96, mark=97)
    )
    assert result["danger"] is True
    assert result["reason"] == "LIQUIDATION_PRECEDES_VERIFIED_NATIVE_SL"


def test_sell_decision_closes_when_liquidation_precedes_verified_native_sl(live_guard_state):
    live_guard_state.update({"side": "SELL", "native_sl_original_price": 105.0})
    result = ggpbot._liquidation_preemption_decision(
        "BTC/USDT:USDT",
        snapshot(side="SELL", liquidation=104, mark=103),
    )
    assert result["danger"] is True


def test_safe_geometry_does_not_close(live_guard_state):
    result = ggpbot._liquidation_preemption_decision(
        "BTC/USDT:USDT", snapshot(liquidation=94, mark=97)
    )
    assert result["danger"] is False
    assert result["reason"] == "NATIVE_SL_PRECEDES_LIQUIDATION"


@pytest.mark.parametrize("kwargs", [
    {"liquidation": 0.0},
    {"updated_at": 0.0},
    {"source": "cache"},
    {"symbol": "ETH/USDT:USDT"},
    {"side": "SELL"},
    {"entry": 110.0},
    {"qty": 2.0},
    {"mark": 0.0},
])
def test_bad_or_mismatched_exchange_snapshot_fails_closed(live_guard_state, kwargs):
    result = ggpbot._liquidation_preemption_decision(
        "BTC/USDT:USDT", snapshot(**kwargs)
    )
    assert result["danger"] is False
    assert result["reason"] in {"BINGX_SNAPSHOT_INVALID_OR_STALE", "BINGX_SNAPSHOT_UNTRUSTED"}


def test_stale_snapshot_fails_closed(live_guard_state):
    result = ggpbot._liquidation_preemption_decision(
        "BTC/USDT:USDT", snapshot(updated_at=time.time() - 20)
    )
    assert result["danger"] is False


@pytest.mark.parametrize("state_update", [
    {"native_sl_verified": False},
    {"native_sl_original_price": 0.0},
    {"recovery_hold": True},
    {"execution_unresolved": True},
    {"close_reconciliation_required": True},
])
def test_recovery_or_unverified_stop_blocks_liquidation_action(live_guard_state, state_update):
    live_guard_state.update(state_update)
    result = ggpbot._liquidation_preemption_decision(
        "BTC/USDT:USDT", snapshot()
    )
    assert result["danger"] is False


def test_live_manager_guard_uses_verified_close_path_and_finalizes(live_guard_state, monkeypatch):
    calls = []
    manager = SimpleNamespace(
        last_liquidation_guard_ts=0.0,
        exchange_sync=SimpleNamespace(fetch_live_snapshot=lambda symbol: snapshot()),
        lifecycle_state=ggpbot.TradeLifecycleState.LIVE,
    )
    monkeypatch.setattr(ggpbot, "safe_close_position",
                        lambda symbol, close_reason: calls.append((symbol, close_reason)) or True)
    live_guard_state["close_verified"] = True
    monkeypatch.setattr(ggpbot, "record_trade_management_event", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "finalize_trade_with_reality", lambda *a, **k: calls.append(("finalized", a[0])))
    monkeypatch.setattr(ggpbot, "DASHBOARD_STATE", {"live_trade_mode": True, "logs": []})
    assert ggpbot.LiveTradeManager._liquidation_guard(manager, "BTC/USDT:USDT", time.time()) is True
    assert calls[0] == ("BTC/USDT:USDT", "LIQUIDATION_PRECEDES_NATIVE_STOP_LOSS")
    assert calls[1] == ("finalized", "BTC/USDT:USDT")
    assert manager.lifecycle_state == ggpbot.TradeLifecycleState.CLOSED


def test_unverified_close_does_not_finalize_or_retry(live_guard_state, monkeypatch):
    calls = []
    manager = SimpleNamespace(
        last_liquidation_guard_ts=0.0,
        exchange_sync=SimpleNamespace(fetch_live_snapshot=lambda symbol: snapshot()),
        lifecycle_state=ggpbot.TradeLifecycleState.LIVE,
    )
    monkeypatch.setattr(ggpbot, "safe_close_position",
                        lambda symbol, close_reason: calls.append((symbol, close_reason)) or False)
    live_guard_state["close_verified"] = False
    monkeypatch.setattr(ggpbot, "record_trade_management_event", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "finalize_trade_with_reality",
                        lambda *a, **k: pytest.fail("must not finalize an unverified close"))
    assert ggpbot.LiveTradeManager._liquidation_guard(manager, "BTC/USDT:USDT", time.time()) is True
    assert len(calls) == 1



def test_unknown_snapshot_does_not_send_close_or_finalize(live_guard_state, monkeypatch):
    calls = []
    manager = SimpleNamespace(
        last_liquidation_guard_ts=0.0,
        exchange_sync=SimpleNamespace(
            fetch_live_snapshot=lambda symbol: (_ for _ in ()).throw(RuntimeError("exchange unavailable"))
        ),
        lifecycle_state=ggpbot.TradeLifecycleState.LIVE,
    )
    monkeypatch.setattr(ggpbot, "record_trade_management_event", lambda *a, **k: calls.append(("event", a[0])))
    monkeypatch.setattr(ggpbot, "safe_close_position",
                        lambda *a, **k: calls.append(("close", a[0])) or True)
    monkeypatch.setattr(ggpbot, "finalize_trade_with_reality",
                        lambda *a, **k: pytest.fail("UNKNOWN snapshot must never finalize"))
    assert ggpbot.LiveTradeManager._liquidation_guard(manager, "BTC/USDT:USDT", time.time()) is False
    assert not any(item[0] == "close" for item in calls)
