import pytest

from roro_trade_journal import TradeJournal


def test_macd_entry_reservation_is_atomic_and_single_position(tmp_path):
    journal = TradeJournal(str(tmp_path / "journal.sqlite3"))

    assert journal.reserve_entry_event(
        event_id="macd-event-1", trade_id="trade-1",
        symbol="BTC/USDT:USDT", side="BUY",
        metadata={"institutional_event_id": "inst-1"},
    )
    assert journal.is_entry_event_reserved(
        "macd-event-1", "trade-1", "BTC/USDT:USDT", "BUY"
    )
    assert journal.pending_entry_events()[0]["metadata"]["institutional_event_id"] == "inst-1"

    # A second event cannot reserve while the single-position permit is pending.
    assert not journal.reserve_entry_event(
        event_id="macd-event-2", trade_id="trade-2",
        symbol="ETH/USDT:USDT", side="SELL",
    )
    assert len(journal.pending_entry_events()) == 1


def test_macd_entry_reservation_requires_exact_symbol_side_and_trade(tmp_path):
    journal = TradeJournal(str(tmp_path / "journal.sqlite3"))
    assert journal.reserve_entry_event(
        event_id="macd-event-1", trade_id="trade-1",
        symbol="BTC/USDT:USDT", side="BUY",
    )

    assert not journal.is_entry_event_reserved(
        "macd-event-1", "trade-1", "ETH/USDT:USDT", "BUY"
    )
    assert not journal.is_entry_event_reserved(
        "macd-event-1", "trade-1", "BTC/USDT:USDT", "SELL"
    )
    assert not journal.is_entry_event_reserved(
        "macd-event-1", "different-trade", "BTC/USDT:USDT", "BUY"
    )


def test_macd_reservation_cannot_be_resolved_by_another_trade(tmp_path):
    journal = TradeJournal(str(tmp_path / "journal.sqlite3"))
    assert journal.reserve_entry_event(
        event_id="macd-event-1", trade_id="trade-1",
        symbol="BTC/USDT:USDT", side="BUY",
    )

    assert not journal.resolve_entry_event_reservation(
        "macd-event-1", "trade-2", outcome="EXECUTED", consume=True
    )
    assert journal.is_entry_event_reserved(
        "macd-event-1", "trade-1", "BTC/USDT:USDT", "BUY"
    )
    assert len(journal.pending_entry_events()) == 1


def test_macd_reservation_resolves_once_and_persists_consumed_event(tmp_path):
    journal = TradeJournal(str(tmp_path / "journal.sqlite3"))
    assert journal.reserve_entry_event(
        event_id="macd-event-1", trade_id="trade-1",
        symbol="BTC/USDT:USDT", side="BUY",
    )

    assert journal.resolve_entry_event_reservation(
        "macd-event-1", "trade-1", outcome="EXECUTED", consume=True
    )
    assert journal.pending_entry_events() == []
    assert journal.is_event_consumed("macd-event-1")
    assert not journal.is_entry_event_reserved(
        "macd-event-1", "trade-1", "BTC/USDT:USDT", "BUY"
    )
    # Idempotent only for the same durable trade identity.
    assert journal.resolve_entry_event_reservation(
        "macd-event-1", "trade-1", outcome="EXECUTED", consume=True
    )
    assert not journal.resolve_entry_event_reservation(
        "macd-event-1", "trade-2", outcome="EXECUTED", consume=True
    )


@pytest.mark.parametrize(
    "values",
    [
        {"event_id": "", "trade_id": "trade", "symbol": "BTC/USDT:USDT", "side": "BUY"},
        {"event_id": "event", "trade_id": "", "symbol": "BTC/USDT:USDT", "side": "BUY"},
        {"event_id": "event", "trade_id": "trade", "symbol": "", "side": "BUY"},
        {"event_id": "event", "trade_id": "trade", "symbol": "BTC/USDT:USDT", "side": "HOLD"},
    ],
)
def test_macd_reservation_rejects_invalid_identity(tmp_path, values):
    journal = TradeJournal(str(tmp_path / "journal.sqlite3"))
    with pytest.raises(ValueError, match="invalid_entry_event_reservation"):
        journal.reserve_entry_event(**values)
