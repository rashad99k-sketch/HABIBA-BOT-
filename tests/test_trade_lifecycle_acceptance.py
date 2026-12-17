"""Durable lifecycle acceptance: partial fill -> TP1/trailing -> TP2 -> restart."""
from types import SimpleNamespace

from ggp_recovery import build_restored_management_state
from roro_trade_journal import TradeJournal


def test_partial_entry_tp1_trailing_tp2_and_restart_checkpoint(tmp_path):
    db_path = tmp_path / "lifecycle.sqlite3"
    journal = TradeJournal(str(db_path))
    trade_id = "LIFECYCLE-ACCEPTANCE-1"
    symbol = "BTC/USDT:USDT"

    planned = {
        "trade_id": trade_id,
        "synthetic_sl": 95.0,
        "sl": 95.0,
        "native_sl_original_price": 95.0,
        "tp1_price": 102.0,
        "tp2_price": 104.0,
        "initial_qty": 1.0,
        "qty": 1.0,
        "remaining_qty": 1.0,
        "position_mode": "ONE_WAY",
        "position_side": "BOTH",
    }
    journal.persist_entry_pending(
        trade_id=trade_id,
        client_order_id="GGP-LIFECYCLE-ENTRY",
        symbol=symbol,
        side="BUY",
        position_mode="ONE_WAY",
        position_side="BOTH",
        leverage=20,
        requested_qty=2.0,
        entry_ts=1_800_000_000.0,
        structural_stop=95.0,
        management_state=planned,
    )
    # The exchange partially fills the requested entry. Original position size
    # is the actual fill (1.0), not the still-unfilled order remainder (1.0).
    journal.record_execution(
        trade_id,
        exchange_order_id="ENTRY-EXCHANGE-1",
        filled_qty=1.0,
        remaining_qty=1.0,
        average_fill_price=100.0,
        actual_entry_price=100.0,
        status="PARTIAL_FILL",
    )
    journal.start_trade(trade_id, symbol, "BUY", "TREND_CONTINUATION", 1.0, 100.0, 95.0)

    entry_state = {
        **planned,
        "open": True,
        "current_symbol": symbol,
        "side": "BUY",
        "entry": 100.0,
        "actual_filled_qty": 1.0,
        "initial_qty": 1.0,
        "remaining_qty": 1.0,
        "exchange_qty": 1.0,
        "entry_execution_state": "PARTIAL_FILL",
        "native_sl_order_id": "NATIVE-SL-1",
        "native_sl_verified": True,
        "native_sl_status": "VERIFIED",
        "tp1_hit": False,
        "tp2_hit": False,
        "tp1_filled_qty": 0.0,
        "tp2_filled_qty": 0.0,
        "trail_activated": False,
        "trail_stop": 0.0,
        "be_done": False,
        "trade_lifecycle_state": "LIVE",
    }
    assert journal.save_snapshot(
        trade_id, entry_state, event_key="entry-verified", event_type="ENTRY_VERIFIED"
    )

    # TP1 is verified at half of the actual filled quantity. Profit protection
    # advances the internal synthetic/trailing stop; the original exchange-native
    # stop remains immutable and must be re-verified after a restart.
    after_tp1 = {
        **entry_state,
        "remaining_qty": 0.5,
        "exchange_qty": 0.5,
        "tp1_hit": True,
        "partial_closed": True,
        "tp1_filled_qty": 0.5,
        "tp1_execution_price": 102.0,
        "synthetic_sl": 100.1,
        "trail_activated": True,
        "trail_on": True,
        "trail_stop": 100.5,
        "be_done": True,
        "native_sl_original_price": 95.0,
        "native_sl_verified": True,
        "native_sl_status": "VERIFIED",
    }
    assert journal.save_snapshot(
        trade_id, after_tp1, event_key="tp1-trailing", event_type="TP1_AND_TRAILING"
    )

    # Emulate a process restart and reconstruct against the exchange's remaining
    # 0.5 contracts. A recorded TP1 is retained; no target or stop is fabricated.
    restarted = TradeJournal(str(db_path))
    row = restarted.get(trade_id)
    snapshot = SimpleNamespace(
        symbol=symbol, side="BUY", qty=0.5, entry_price=100.0
    )
    restored, missing = build_restored_management_state(
        row, snapshot, position_mode="ONE_WAY", position_side="BOTH"
    )
    assert missing == ()
    assert restored["actual_filled_qty"] == 1.0
    assert restored["remaining_qty"] == 0.5
    assert restored["tp1_hit"] is True
    assert restored["tp1_filled_qty"] == 0.5
    assert restored["synthetic_sl"] == 100.1
    assert restored["trail_activated"] is True
    assert restored["trail_stop"] == 100.5
    assert restored["native_sl_original_price"] == 95.0
    assert restored["native_sl_verified"] is False
    assert restored["native_sl_status"] == "RECOVERY_CHECK_PENDING"

    # Recovery must verify the native stop again before management resumes.
    restored["native_sl_verified"] = True
    restored["native_sl_status"] = "VERIFIED"
    after_tp2 = {
        **restored,
        "tp2_hit": True,
        "tp2_filled_qty": 0.5,
        "remaining_qty": 0.0,
        "exchange_qty": 0.0,
        "close_verified": True,
        "trade_lifecycle_state": "CLOSED",
    }
    assert restarted.save_snapshot(
        trade_id, after_tp2, event_key="tp2-full-close", event_type="TP2_FULL_CLOSE"
    )
    assert restarted.finalize_once(
        trade_id, "TP2", close_price=104.0, realized_pnl=2.0,
        confidence="EXCHANGE_CONFIRMED",
    )

    final_journal = TradeJournal(str(db_path))
    final_row = final_journal.get(trade_id)
    assert final_row["status"] == "CLOSED"
    assert final_row["finalized"] == 1
    assert final_row["remaining_qty"] == 0.0
    assert list(final_journal.open_trades()) == []
