import pytest


def _valid_ob():
    return {
        "kind": "ORDER_BLOCK",
        "low": 99.0,
        "high": 100.0,
        "available_timestamp": 1_000_000,
        "direction": "BULLISH",
        "zone_definition": "BULLISH_LOW_TO_OPEN",
        "strength": 8.0,
        "valid": True,
        "status": "FRESH",
        "validation": {"valid": True, "status": "FRESH", "fill_pct": 0.0},
    }


def test_location_authority_accepts_only_live_validated_order_blocks():
    from location_authority import validate_location_zone

    valid = validate_location_zone(
        _valid_ob(), "BUY", 100.5, 1.0, 1_000_000, 900_000,
    )
    assert valid["valid"] is True

    invalidated = _valid_ob()
    invalidated.update({
        "valid": False,
        "status": "INVALIDATED",
        "validation": {"valid": False, "status": "INVALIDATED"},
    })
    rejected = validate_location_zone(
        invalidated, "BUY", 100.5, 1.0, 1_000_000, 900_000,
    )
    assert rejected["valid"] is False
    assert rejected["reason"] == "order_block_not_active_or_invalidated"


def test_location_authority_rejects_fully_mitigated_or_unverified_order_blocks():
    from location_authority import validate_location_zone

    fully_mitigated = _valid_ob()
    fully_mitigated.update({
        "status": "FULLY_MITIGATED",
        "validation": {"valid": False, "status": "FULLY_MITIGATED"},
    })
    rejected = validate_location_zone(
        fully_mitigated, "BUY", 100.5, 1.0, 1_000_000, 900_000,
    )
    assert rejected["valid"] is False
    assert rejected["reason"] == "order_block_not_actionable"

    unverified = _valid_ob()
    unverified.pop("validation")
    rejected = validate_location_zone(
        unverified, "BUY", 100.5, 1.0, 1_000_000, 900_000,
    )
    assert rejected["valid"] is False
    assert rejected["reason"] == "order_block_lifecycle_unverified"


def test_macd_entry_reservation_survives_journal_reopen_and_is_one_time(tmp_path):
    from roro_trade_journal import TradeJournal

    path = str(tmp_path / "journal.sqlite")
    first = TradeJournal(path)
    assert first.reserve_entry_event(
        event_id="macd-event-1",
        trade_id="trade-1",
        symbol="BTC/USDT:USDT",
        side="BUY",
        metadata={"institutional_event_id": "setup-1"},
    )
    assert not first.reserve_entry_event(
        event_id="macd-event-1",
        trade_id="trade-2",
        symbol="BTC/USDT:USDT",
        side="BUY",
    )
    # A different event cannot reserve a second simultaneous entry slot.
    assert not first.reserve_entry_event(
        event_id="macd-event-2",
        trade_id="trade-2",
        symbol="ETH/USDT:USDT",
        side="SELL",
    )

    # Re-opening the SQLite journal simulates a process restart.
    restarted = TradeJournal(path)
    pending = restarted.pending_entry_events()
    assert len(pending) == 1
    assert pending[0]["event_id"] == "macd-event-1"
    assert pending[0]["trade_id"] == "trade-1"
    assert pending[0]["metadata"]["institutional_event_id"] == "setup-1"

    assert restarted.resolve_entry_event_reservation(
        "macd-event-1", "trade-1", outcome="FAILED_FINAL", consume=True,
    )
    assert restarted.pending_entry_events() == []
    assert restarted.is_event_consumed("macd-event-1")
    assert not restarted.reserve_entry_event(
        event_id="macd-event-1",
        trade_id="trade-3",
        symbol="BTC/USDT:USDT",
        side="BUY",
    )


def test_pending_macd_reservation_is_retained_when_recovery_is_unknown(monkeypatch, tmp_path):
    import ggpbot
    from roro_trade_journal import TradeJournal

    journal = TradeJournal(str(tmp_path / "recovery.sqlite"))
    assert journal.reserve_entry_event(
        event_id="macd-event-unknown",
        trade_id="trade-unknown",
        symbol="ETH/USDT:USDT",
        side="SELL",
    )
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)

    assert ggpbot._reconcile_pending_macd_entry_events("EXCHANGE_STATE_UNKNOWN") is False
    assert len(journal.pending_entry_events()) == 1

    assert ggpbot._reconcile_pending_macd_entry_events("PAPER_RECONCILED_FLAT") is True
    assert journal.pending_entry_events() == []
    assert journal.is_event_consumed("macd-event-unknown")


def test_paper_open_position_never_reads_private_balance_or_submits_exchange_order(monkeypatch):
    import ggpbot

    calls = {"create_order": 0, "fetch_balance": 0}

    def forbidden_create_order(*args, **kwargs):
        calls["create_order"] += 1
        raise AssertionError("PAPER_MODE must never submit a real exchange order")

    def forbidden_fetch_balance(*args, **kwargs):
        calls["fetch_balance"] += 1
        raise AssertionError("PAPER_MODE must use the simulated wallet balance")

    monkeypatch.setattr(ggpbot, "PAPER_MODE", True)
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", False)
    monkeypatch.setattr(ggpbot, "_entry_authorized_for", lambda *args: True)
    monkeypatch.setitem(ggpbot.paper, "balance", 1000.0)
    monkeypatch.setitem(ggpbot.STATE, "open", False)
    monkeypatch.setitem(ggpbot.STATE, "execution_unresolved", False)
    monkeypatch.setitem(ggpbot.STATE, "recovery_hold", False)
    monkeypatch.setattr(ggpbot.ex, "market", lambda symbol: {"contractSize": 1.0, "limits": {}}, raising=False)
    monkeypatch.setattr(ggpbot.ex, "amount_to_precision", lambda symbol, amount: str(amount), raising=False)
    monkeypatch.setattr(ggpbot.ex, "fetch_ticker", lambda symbol: {"last": 100.0}, raising=False)
    monkeypatch.setattr(ggpbot.ex, "create_order", forbidden_create_order, raising=False)
    monkeypatch.setattr(ggpbot.ex, "fetch_balance", forbidden_fetch_balance, raising=False)
    monkeypatch.setattr(ggpbot, "safe_api_call", lambda fn, *args, **kwargs: fn(*args, **kwargs))
    monkeypatch.setattr(ggpbot, "dynamic_spread_tolerance", lambda symbol: 10.0)
    monkeypatch.setattr(ggpbot, "get_spread_bps", lambda symbol: 1.0)

    try:
        order = ggpbot.open_position(
            "BUY", 1.0, "BTC/USDT", stop_loss=99.0,
            trade_id="paper-safe-trade", management_state={},
        )
        assert order is not None
        assert order["paper"] is True
        assert order["filled"] == pytest.approx(1.0)
        assert order["average"] == pytest.approx(100.0)
        assert calls == {"create_order": 0, "fetch_balance": 0}
    finally:
        ggpbot._ACTIVE_TRADE = False


def test_safe_api_call_blocks_order_writes_in_paper_mode(monkeypatch):
    import ggpbot

    calls = []

    def create_order(*args, **kwargs):
        calls.append((args, kwargs))
        return {"id": "should-not-exist"}

    monkeypatch.setattr(ggpbot, "PAPER_MODE", True)
    with pytest.raises(RuntimeError, match="PAPER_MODE_ORDER_WRITE_BLOCKED"):
        ggpbot.safe_api_call(create_order)
    assert calls == []



def test_paper_realized_pnl_updates_contract_aware_wallet_and_persists(tmp_path, monkeypatch):
    import ggpbot
    from roro_trade_journal import TradeJournal

    journal = TradeJournal(str(tmp_path / "paper-wallet.sqlite"))
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "PAPER_MODE", True)
    monkeypatch.setitem(ggpbot.paper, "balance", 1000.0)
    monkeypatch.setitem(ggpbot.paper, "position", {"remaining_qty": 2.0, "contract_size": 10.0})
    monkeypatch.setitem(ggpbot.STATE, "open", True)
    monkeypatch.setitem(ggpbot.STATE, "side", "BUY")
    monkeypatch.setitem(ggpbot.STATE, "entry", 100.0)
    monkeypatch.setitem(ggpbot.STATE, "remaining_qty", 2.0)
    monkeypatch.setitem(ggpbot.STATE, "last_close_realized_pnl", 0.0)
    monkeypatch.setitem(ggpbot.TRADE_STATE, "qty", 2.0)
    monkeypatch.setattr(ggpbot, "get_ticker_safe", lambda symbol: 101.0)
    monkeypatch.setattr(ggpbot, "_persist_trade_journal_snapshot", lambda force=False: True)

    assert ggpbot._verified_market_reduce_impl(
        "BTC/USDT", qty=1.0, close_reason="TP1",
    ) is True
    assert ggpbot.paper["balance"] == pytest.approx(1010.0)
    assert ggpbot.paper["position"]["remaining_qty"] == pytest.approx(1.0)
    saved = journal.get_runtime_state("paper_wallet_v1", default=None, strict=True)
    assert saved["balance"] == pytest.approx(1010.0)

    # A restart must restore the persisted equity, not reset to the template seed.
    ggpbot.paper["balance"] = 20.0
    assert ggpbot._restore_paper_wallet() is True
    assert ggpbot.paper["balance"] == pytest.approx(1010.0)


def test_paper_wallet_seeds_once_from_config_when_no_persisted_balance_exists(monkeypatch, tmp_path):
    import ggpbot
    from roro_trade_journal import TradeJournal

    journal = TradeJournal(str(tmp_path / "paper-wallet-seed.sqlite"))
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "PAPER_INITIAL_BALANCE_USDT", 20.0)
    monkeypatch.setitem(ggpbot.paper, "balance", 999.0)

    assert ggpbot._restore_paper_wallet() is True
    assert ggpbot.paper["balance"] == pytest.approx(20.0)
    assert journal.get_runtime_state("paper_wallet_v1")["balance"] == pytest.approx(20.0)
