"""Regression tests for UNKNOWN-safe exchange position synchronization."""
from __future__ import annotations

import copy
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("PAPER_MODE", "true")
os.environ.setdefault("BINGX_API_KEY", "")
os.environ.setdefault("BINGX_API_SECRET", "")

import ggpbot


SYMBOL = "BTC/USDT:USDT"


@pytest.fixture
def isolated_live_position_state(monkeypatch):
    state_before = copy.deepcopy(ggpbot.STATE)
    trade_before = copy.deepcopy(ggpbot.TRADE_STATE)
    memory_before = copy.deepcopy(ggpbot.MEMORY)
    dashboard_before = copy.deepcopy(ggpbot.DASHBOARD_STATE)
    block_before = ggpbot.RECOVERY_BLOCK_ENTRIES
    manager_before = {
        "last_management_ts": ggpbot._live_manager.last_management_ts,
        "last_position_sync_ts": ggpbot._live_manager.last_position_sync_ts,
        "_last_liquidation_snapshot_ts": ggpbot._live_manager._last_liquidation_snapshot_ts,
        "lifecycle_state": ggpbot._live_manager.lifecycle_state,
    }

    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "MODE_LIVE", True)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", None)
    monkeypatch.setattr(ggpbot, "_persist_trade_journal_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "_attempt_runtime_trade_recovery", lambda *a, **k: False)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *a, **k: None)

    ggpbot.STATE.clear()
    ggpbot.STATE.update(state_before)
    ggpbot.STATE.update({
        "open": True,
        "current_symbol": SYMBOL,
        "side": "BUY",
        "entry": 100.0,
        "qty": 2.0,
        "initial_qty": 2.0,
        "remaining_qty": 2.0,
        "trade_id": "sync-test-trade",
        "recovery_hold": False,
        "recovery_reason": "",
        "execution_unresolved": False,
        "close_reconciliation_required": False,
        "emergency_exit": False,
        "external_close_detected": False,
    })
    ggpbot.TRADE_STATE.clear()
    ggpbot.TRADE_STATE.update(trade_before)
    ggpbot.TRADE_STATE.update({"in_position": True, "symbol": SYMBOL, "side": "BUY", "qty": 2.0})
    ggpbot.MEMORY.clear()
    ggpbot.MEMORY.update(memory_before)
    ggpbot.MEMORY.update({"position_status": "OPEN", "recovery_status": ""})
    ggpbot.DASHBOARD_STATE.clear()
    ggpbot.DASHBOARD_STATE.update(dashboard_before)
    ggpbot.RECOVERY_BLOCK_ENTRIES = False

    yield

    ggpbot.STATE.clear()
    ggpbot.STATE.update(state_before)
    ggpbot.TRADE_STATE.clear()
    ggpbot.TRADE_STATE.update(trade_before)
    ggpbot.MEMORY.clear()
    ggpbot.MEMORY.update(memory_before)
    ggpbot.DASHBOARD_STATE.clear()
    ggpbot.DASHBOARD_STATE.update(dashboard_before)
    ggpbot.RECOVERY_BLOCK_ENTRIES = block_before
    ggpbot._live_manager.last_management_ts = manager_before["last_management_ts"]
    ggpbot._live_manager.last_position_sync_ts = manager_before["last_position_sync_ts"]
    ggpbot._live_manager._last_liquidation_snapshot_ts = manager_before["_last_liquidation_snapshot_ts"]
    ggpbot._live_manager.lifecycle_state = manager_before["lifecycle_state"]


def test_unknown_position_read_preserves_open_exposure_and_blocks_new_entries(
    monkeypatch, isolated_live_position_state
):
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state", lambda symbol: ("UNKNOWN", None))

    result = ggpbot.sync_position_state(SYMBOL)

    assert result == (None, None, None, None)
    assert ggpbot.STATE["open"] is True
    assert ggpbot.STATE["current_symbol"] == SYMBOL
    assert ggpbot.STATE["remaining_qty"] == 2.0
    assert ggpbot.STATE["recovery_hold"] is True
    assert ggpbot.STATE["recovery_reason"] == "EXCHANGE_POSITION_STATE_UNKNOWN"
    assert ggpbot.MEMORY["position_status"] == "UNKNOWN"
    assert ggpbot.MEMORY["recovery_status"] == "EXCHANGE_POSITION_STATE_UNKNOWN"
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is True
    assert ggpbot.DASHBOARD_STATE["live_trade_mode"] is False


def test_position_api_exception_is_unknown_not_flat_and_does_not_escape_sync(
    monkeypatch, isolated_live_position_state
):
    def broken_fetch(symbol):
        raise ConnectionError("simulated BingX outage")

    monkeypatch.setattr(ggpbot, "fetch_position_tri_state", broken_fetch)

    result = ggpbot.sync_position_state(SYMBOL)

    assert result == (None, None, None, None)
    assert ggpbot._exchange_sync.last_fetch_status == "UNKNOWN"
    assert ggpbot.STATE["open"] is True
    assert ggpbot.STATE["remaining_qty"] == 2.0
    assert ggpbot.STATE["recovery_hold"] is True
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is True
    assert ggpbot.MEMORY["position_status"] == "UNKNOWN"


def test_invalid_open_snapshot_is_downgraded_to_unknown_and_held(
    monkeypatch, isolated_live_position_state
):
    monkeypatch.setattr(
        ggpbot, "fetch_position_tri_state",
        lambda symbol: ("OPEN", {"symbol": SYMBOL, "contracts": 0.0}),
    )

    ggpbot.sync_position_state(SYMBOL)

    assert ggpbot._exchange_sync.last_fetch_status == "UNKNOWN"
    assert ggpbot.STATE["open"] is True
    assert ggpbot.STATE["recovery_hold"] is True
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is True


def test_confirmed_open_snapshot_updates_exchange_owned_position_fields(
    monkeypatch, isolated_live_position_state
):
    position = {
        "symbol": SYMBOL,
        "side": "long",
        "contracts": 1.5,
        "entryPrice": 100.25,
        "markPrice": 101.0,
        "unrealizedPnl": 1.125,
        "initialMargin": 7.51875,
        "leverage": 20.0,
        "liquidationPrice": 80.0,
    }
    monkeypatch.setattr(
        ggpbot, "fetch_position_tri_state", lambda symbol: ("OPEN", position)
    )

    result = ggpbot.sync_position_state(SYMBOL)

    assert result[0] == pytest.approx(101.0)
    assert result[1] == pytest.approx(1.125)
    assert ggpbot.STATE["open"] is True
    assert ggpbot.STATE["remaining_qty"] == pytest.approx(1.5)
    assert ggpbot.STATE["entry"] == pytest.approx(100.25)
    assert ggpbot.STATE["exchange_state"] == "OPEN"
    assert ggpbot.MEMORY["position_status"] == "OPEN"


def test_only_confirmed_flat_can_clear_an_open_local_position(
    monkeypatch, isolated_live_position_state
):
    cleared = []

    def clear_confirmed_flat(symbol):
        cleared.append(symbol)
        ggpbot.STATE["open"] = False
        ggpbot.TRADE_STATE["in_position"] = False
        ggpbot.RECOVERY_BLOCK_ENTRIES = False
        ggpbot.MEMORY["position_status"] = "FLAT"
        return True

    monkeypatch.setattr(ggpbot, "_clear_confirmed_flat", clear_confirmed_flat)
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state", lambda symbol: ("FLAT", None))

    result = ggpbot.sync_position_state(SYMBOL)

    assert result == (None, None, None, None)
    assert cleared == [SYMBOL]
    assert ggpbot.STATE["open"] is False
    assert ggpbot.TRADE_STATE["in_position"] is False


def test_unknown_without_local_trade_blocks_entries_until_flat_is_confirmed(
    monkeypatch, isolated_live_position_state
):
    ggpbot.STATE.update({"open": False, "current_symbol": None, "recovery_hold": False})
    ggpbot.TRADE_STATE.update({"in_position": False, "symbol": SYMBOL})
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state", lambda symbol: ("UNKNOWN", None))

    ggpbot.sync_position_state(SYMBOL)

    assert ggpbot.RECOVERY_BLOCK_ENTRIES is True
    assert ggpbot.MEMORY["position_status"] == "UNKNOWN"

    monkeypatch.setattr(ggpbot, "fetch_position_tri_state", lambda symbol: ("FLAT", None))
    ggpbot.sync_position_state(SYMBOL)

    assert ggpbot.MEMORY["position_status"] == "FLAT"
    assert ggpbot.MEMORY["recovery_status"] == "RECONCILED_FLAT"
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is False


def test_live_manager_does_not_finalize_trade_when_snapshot_none_means_unknown(
    monkeypatch, isolated_live_position_state
):
    ggpbot.STATE.update({
        "native_sl_verified": True,
        "roe_pct": 0.0,
        "adx_live": 20.0,
        "execution_unresolved": False,
        "close_reconciliation_required": False,
    })
    ggpbot._live_manager.last_management_ts = 0.0
    ggpbot._live_manager._last_liquidation_snapshot_ts = 0.0
    cleared = []
    monkeypatch.setattr(
        ggpbot, "_clear_confirmed_flat",
        lambda *args, **kwargs: cleared.append((args, kwargs)),
    )

    def unknown_snapshot(symbol):
        ggpbot._live_manager.exchange_sync.last_fetch_status = "UNKNOWN"
        return None

    monkeypatch.setattr(
        ggpbot._live_manager.exchange_sync, "fetch_live_snapshot", unknown_snapshot
    )

    ggpbot._live_manager.manage_live_trade()

    assert ggpbot.STATE["open"] is True
    assert ggpbot.STATE["current_symbol"] == SYMBOL
    assert ggpbot.MEMORY["position_status"] == "UNKNOWN"
    assert ggpbot.MEMORY["recovery_status"] == "EXCHANGE_POSITION_STATE_UNKNOWN"
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is True
    assert cleared == []
