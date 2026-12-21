"""End-to-end recovery, immutable-native-protection and capital-policy scenarios.

These drive the real GGP code paths (startup recovery, runtime recovery, the
verified market close, the fixed native-stop policy and the sizing engine)
against a deterministic mock exchange. No network or live keys are used.
"""
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("PAPER_MODE", "true")
os.environ.setdefault("BINGX_API_KEY", "")
os.environ.setdefault("BINGX_API_SECRET", "")

import ggpbot
from bingx_execution import (
    BingXPositionModeAdapter, ExecutionState, PositionMode, TradeExecutionService,
)
from ggp_position_sizing import (
    allocation_for_classification, calculate_position_size, effective_sizing_classification,
    is_strong_candidate,
)
from ggp_recovery import build_restored_management_state, reconcile_entry_fill, resolve_position_identity
from roro_trade_journal import TradeJournal


# --------------------------------------------------------------------------- #
# Mock exchange
# --------------------------------------------------------------------------- #
class MockExchange:
    """Minimal CCXT-BingX-shaped exchange with switchable behaviour."""

    def __init__(self, *, hedged=True, position=None, open_orders=None, entry_order=None,
                 balance=1000.0, cancel_replace=True, fail_cancel=False, close_reduces_to=None):
        self.hedged = hedged
        self.position = position
        self.open_orders = list(open_orders or [])
        self.entry_order = entry_order
        self.balance = balance
        self.cancel_replace = cancel_replace
        # Model "endpoint not available" the way a real exchange does: the method
        # is absent, so getattr(...) returns None rather than a callable that raises.
        if not cancel_replace:
            self.swapV1PrivatePostTradeCancelReplace = None
        self.fail_cancel = fail_cancel
        self.close_reduces_to = close_reduces_to
        self.create_calls = []
        self.cancel_calls = []
        self.cancel_replace_calls = []
        self._markets = {
            "BTC/USDT:USDT": {"id": "BTC-USDT", "contractSize": 1.0,
                              "limits": {"amount": {"min": 0.0001}, "cost": {"min": 1.0}}},
            "DOT/USDT:USDT": {"id": "DOT-USDT", "contractSize": 1.0,
                              "limits": {"amount": {"min": 0.0001}, "cost": {"min": 1.0}}},
        }

    # market data -----------------------------------------------------------
    def load_markets(self):
        return self._markets

    def market(self, symbol):
        return self._markets.get(symbol) or {
            "id": symbol.split("/")[0] + "-USDT", "contractSize": 1.0,
            "limits": {"amount": {"min": 0.0}, "cost": {"min": 0.0}}}

    def amount_to_precision(self, symbol, amount):
        return float(amount)

    def fetch_balance(self, params=None):
        return {"free": {"USDT": self.balance}}

    def fetch_ticker(self, symbol, params=None):
        # Mark price used by the native-stop PRECHECK directional sanity.
        mark = None
        if isinstance(self.position, dict):
            mark = self.position.get("markPrice")
        return {"last": mark, "close": mark}

    # position / mode -------------------------------------------------------
    def fetch_position_mode(self, symbol=None):
        return {"hedged": self.hedged}

    def fetch_positions(self, symbols=None):
        return [self.position] if self.position else []

    # orders ----------------------------------------------------------------
    def fetch_open_orders(self, symbol=None, since=None, limit=None, params=None):
        return list(self.open_orders)

    def swapV2PrivateGetTradeOpenOrders(self, params=None):
        return {"code": 0, "data": {"orders": []}}

    def create_order(self, symbol, kind, side, amount, price=None, params=None):
        self.create_calls.append((symbol, kind, side, amount, params or {}))
        if kind == "STOP_MARKET":
            order_id = f"sl-{len(self.create_calls)}"
            self.open_orders.append({
                "id": order_id, "status": "open", "symbol": symbol, "type": "STOP_MARKET",
                "side": side, "positionSide": (params or {}).get("positionSide", "BOTH"),
                "stopPrice": (params or {}).get("stopPrice"), "quantity": amount,
            })
            return {"id": order_id, "status": "open"}
        return {"id": "mk-1", "status": "closed", "filled": amount, "remaining": 0.0,
                "average": 100.0}

    def cancel_order(self, order_id, symbol=None, params=None):
        self.cancel_calls.append((str(order_id), symbol))
        if self.fail_cancel:
            raise RuntimeError("cancel rejected")
        self.open_orders = [o for o in self.open_orders if str(o.get("id")) != str(order_id)]
        return {"id": order_id, "status": "canceled"}

    def swapV1PrivatePostTradeCancelReplace(self, params=None):
        if not self.cancel_replace:
            raise AttributeError("cancelReplace not supported by this account")
        self.cancel_replace_calls.append(params)
        old = str((params or {}).get("cancelOrderId"))
        self.open_orders = [o for o in self.open_orders if str(o.get("id")) != old]
        new_id = "sl-replaced"
        self.open_orders.append({
            "id": new_id, "status": "open", "symbol": "BTC/USDT:USDT", "type": "STOP_MARKET",
            "side": (params or {}).get("side", "SELL").lower(),
            "positionSide": (params or {}).get("positionSide", "BOTH"),
            "stopPrice": (params or {}).get("stopPrice"),
            "quantity": (params or {}).get("quantity"),
        })
        return {"code": 0, "data": {"replaceResult": "true", "newOrderResponse": {"orderId": new_id}}}

    def fetch_order(self, order_id, symbol=None, params=None):
        if self.entry_order and str(order_id) in {str(self.entry_order.get("id")),
                                                  str(self.entry_order.get("clientOrderId"))}:
            return self.entry_order
        return None

    def fetch_closed_orders(self, symbol=None, since=None, limit=None):
        return []

    def fetch_orders(self, symbol=None, since=None, limit=None):
        return []

    def fetch_my_trades(self, symbol=None, since=None, limit=None, params=None):
        return []


def _long_position(qty=2.0, entry=100.0, mark=101.0):
    return {"symbol": "BTC/USDT:USDT", "side": "long", "contracts": qty, "entryPrice": entry,
            "markPrice": mark, "unrealizedPnl": (mark - entry) * qty, "initialMargin": entry * qty / 20,
            "leverage": 20.0, "info": {"positionSide": "LONG", "positionAmt": str(qty),
                                       "avgPrice": str(entry)}}


def _short_position(qty=2.0, entry=100.0, mark=99.0):
    return {"symbol": "BTC/USDT:USDT", "side": "short", "contracts": qty, "entryPrice": entry,
            "markPrice": mark, "unrealizedPnl": (entry - mark) * qty, "initialMargin": entry * qty / 20,
            "leverage": 20.0, "info": {"positionSide": "SHORT", "positionAmt": str(-qty),
                                       "avgPrice": str(entry)}}


def _native_stop(qty=2.0, trigger=95.0, position_side="LONG", side="SELL", order_id="111"):
    return {"id": order_id, "status": "NEW", "symbol": "BTC-USDT", "type": "STOP_MARKET",
            "side": side, "positionSide": position_side, "stopPrice": str(trigger), "origQty": str(qty)}


def _fresh_state():
    """Reset the live STATE dict to its defaults for an isolated scenario."""
    template = dict(ggpbot.STATE)
    ggpbot.STATE.clear()
    for key in template:
        ggpbot.STATE[key] = None
    for flag in ("open", "recovery_hold", "execution_unresolved", "close_reconciliation_required",
                 "close_verified", "native_sl_verified", "tp1_hit", "tp2_hit", "be_done",
                 "trail_activated", "partial_closed"):
        ggpbot.STATE[flag] = False
    if hasattr(ggpbot, "_POSITION_SYNC_LAST_BY_SYMBOL"):
        ggpbot._POSITION_SYNC_LAST_BY_SYMBOL.clear()
    ggpbot.RECOVERY_BLOCK_ENTRIES = True


def _seed_journal(tmp_path, *, side="BUY", position_mode="HEDGE", position_side="LONG",
                  filled=2.0, entry=100.0, sl=95.0, tp1=105.0, tp2=110.0,
                  snapshot=True, snapshot_overrides=None, pending_state=None):
    journal = TradeJournal(str(Path(tmp_path) / "trade.sqlite3"))
    trade_id = "T-SCEN"
    journal.persist_entry_pending(
        trade_id=trade_id, client_order_id="GGP-CLIENT", symbol="BTC/USDT:USDT", side=side,
        position_mode=position_mode, position_side=position_side, leverage=20, requested_qty=filled,
        entry_ts=time.time(), status="ENTRY_PENDING", structural_stop=sl,
        management_state={"trade_id": trade_id, "synthetic_sl": sl, "sl": sl,
                          "native_sl_original_price": sl, "tp1_price": tp1, "tp2_price": tp2,
                          "initial_qty": filled, "qty": filled, "remaining_qty": filled})
    if pending_state is None:
        journal.record_execution(trade_id, exchange_order_id="E-1", filled_qty=filled,
                                 remaining_qty=0.0, average_fill_price=entry,
                                 actual_entry_price=entry, status="FILLED")
    journal.start_trade(trade_id, "BTC/USDT:USDT", side, "TREND", filled, entry, sl)
    if snapshot:
        state = {
            "open": True, "side": side, "entry": entry, "qty": filled, "initial_qty": filled,
            "exchange_qty": filled, "remaining_qty": filled, "sl": sl,
            "current_symbol": "BTC/USDT:USDT", "tp1_price": tp1, "tp2_price": tp2,
            "synthetic_sl": sl, "synthetic_tp1": tp1, "native_sl_original_price": sl,
            "trade_id": trade_id, "position_mode": position_mode, "position_side": position_side,
            "native_sl_order_id": "111", "native_sl_verified": True, "native_sl_status": "VERIFIED",
            "recovery_hold": False, "tp1_hit": False, "tp2_hit": False, "be_done": False,
            "trail_activated": False, "trail_stop": 0.0, "max_price": entry, "min_price": entry,
            "entry_time": time.time(), "trade_lifecycle_state": "LIVE",
        }
        if snapshot_overrides:
            state.update(snapshot_overrides)
        journal.save_snapshot(trade_id, state, event_key="entry-state:1", event_type="ENTRY_STATE")
    return journal, trade_id


@pytest.fixture(autouse=True)
def _live_mode(monkeypatch):
    """Force LIVE code paths with a mock exchange for every scenario."""
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "MODE_LIVE", True)
    yield


# --------------------------------------------------------------------------- #
# 1 & 2: restart with a live position (complete + incomplete management data)
# --------------------------------------------------------------------------- #
def test_restart_live_position_with_complete_state_restores(tmp_path, monkeypatch):
    journal, _ = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_long_position(),
                                                   open_orders=[_native_stop()]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["recovery_hold"] is False
    assert ggpbot.STATE["native_sl_status"] == "VERIFIED"
    assert ggpbot.STATE["actual_filled_qty"] == 2.0
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is False


def test_restart_restores_saved_tp_be_and_trailing_stages_without_reset(tmp_path, monkeypatch):
    journal, _ = _seed_journal(tmp_path, snapshot_overrides={
        "tp1_hit": True, "tp2_hit": False, "be_done": True,
        "trail_activated": True, "trail_on": True, "trail_stop": 102.5,
        "max_price": 108.0, "min_price": 99.0,
    })
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_long_position(qty=1.0),
                                                   open_orders=[_native_stop(qty=1.0)]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["remaining_qty"] == pytest.approx(1.0)
    assert ggpbot.STATE["tp1_hit"] is True
    assert ggpbot.STATE["tp2_hit"] is False
    assert ggpbot.STATE["be_done"] is True
    assert ggpbot.STATE["trail_activated"] is True
    assert ggpbot.STATE["trail_stop"] == pytest.approx(102.5)
    assert ggpbot.STATE["max_price"] == pytest.approx(108.0)


def test_restart_live_position_with_incomplete_state_holds(tmp_path, monkeypatch):
    journal, _ = _seed_journal(tmp_path, snapshot_overrides={"tp2_price": 0.0})
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_long_position(),
                                                   open_orders=[_native_stop()]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is False
    assert ggpbot.STATE["recovery_hold"] is True
    assert "persisted_tp2" in str(ggpbot.STATE["recovery_reason"])
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is True


# --------------------------------------------------------------------------- #
# 3 & 5: missing native SL and symbol-format tolerance
# --------------------------------------------------------------------------- #
def test_missing_native_sl_keeps_recovery_hold(tmp_path, monkeypatch):
    journal, _ = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_long_position(), open_orders=[]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is False
    assert ggpbot.STATE["recovery_hold"] is True
    assert "native_sl_missing" in str(ggpbot.STATE["recovery_reason"])


def test_native_sl_verifies_across_symbol_format_difference(tmp_path, monkeypatch):
    # Journal uses CCXT "BTC/USDT:USDT"; BingX open order uses raw "BTC-USDT".
    journal, _ = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_long_position(),
                                                   open_orders=[_native_stop()]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["native_sl_status"] == "VERIFIED"


# --------------------------------------------------------------------------- #
# 4: protection read failure must not be treated as verified
# --------------------------------------------------------------------------- #
def test_protection_read_failure_is_not_verified(tmp_path, monkeypatch):
    class BrokenRead(MockExchange):
        def fetch_open_orders(self, symbol=None, since=None, limit=None, params=None):
            raise RuntimeError("network down")

        def swapV2PrivateGetTradeOpenOrders(self, params=None):
            raise RuntimeError("network down")

    journal, _ = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", BrokenRead(position=_long_position()))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is False
    assert ggpbot.STATE["native_sl_verified"] is False
    assert ggpbot.STATE["recovery_hold"] is True


# --------------------------------------------------------------------------- #
# 6 & 7: Hedge/One-Way LONG and SHORT identity
# --------------------------------------------------------------------------- #
def test_hedge_long_and_short_identity_resolution():
    row = {"position_mode": "HEDGE", "position_side": "LONG"}
    assert resolve_position_identity(row, {"info": {"positionSide": "LONG"}},
                                     exchange_mode="HEDGE", trade_side="BUY") == ("HEDGE", "LONG", None)
    assert resolve_position_identity(row, {"info": {"positionSide": "LONG"}},
                                     exchange_mode="HEDGE", trade_side="SELL")[2] is not None
    assert resolve_position_identity({"position_mode": "HEDGE", "position_side": "SHORT"},
                                     {"info": {"positionSide": "SHORT"}},
                                     exchange_mode="HEDGE", trade_side="SELL") == ("HEDGE", "SHORT", None)


def test_one_way_long_and_short_use_both():
    assert resolve_position_identity({"position_mode": "ONE_WAY", "position_side": "BOTH"},
                                     {"info": {}}, exchange_mode="ONE_WAY", trade_side="BUY") == ("ONE_WAY", "BOTH", None)
    assert resolve_position_identity({"position_mode": "ONE_WAY", "position_side": "BOTH"},
                                     {"info": {}}, exchange_mode="ONE_WAY", trade_side="SELL") == ("ONE_WAY", "BOTH", None)
    # A persisted hedge leg can never be reinterpreted as one-way BOTH.
    assert resolve_position_identity({"position_mode": "ONE_WAY", "position_side": "LONG"},
                                     {"info": {}}, exchange_mode="ONE_WAY", trade_side="BUY")[2] is not None


# --------------------------------------------------------------------------- #
# 8, 9, 10: partial TP1, TP1 failure+retry, TP2 after TP1
# --------------------------------------------------------------------------- #
def test_partial_tp1_fill_with_exchange_evidence_reconciles(tmp_path, monkeypatch):
    # Journal recorded 1.0 remaining; BingX proves 0.5 AND a filled bot TP1 reduce
    # order is present in the closed-orders history. Only then is TP1 promoted.
    # The recorded close-order id is stored in the JOURNAL SNAPSHOT (not in STATE)
    # so this also proves recovery reads evidence from the journal.
    journal, _ = _seed_journal(tmp_path, snapshot_overrides={
        "remaining_qty": 1.0, "bot_close_order_ids": ["close-tp1"]})

    class WithTp1Evidence(MockExchange):
        def fetch_closed_orders(self, symbol=None, since=None, limit=None):
            return [{"id": "close-tp1", "status": "closed", "side": "sell",
                     "filled": 1.0, "average": 105.0, "symbol": "BTC-USDT",
                     "info": {"orderId": "close-tp1", "type": "MARKET",
                              "positionSide": "LONG", "symbol": "BTC-USDT"}}]

    ex = WithTp1Evidence(position=_long_position(qty=0.5), open_orders=[_native_stop(qty=0.5)])
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    # Deliberately leave STATE.bot_close_order_ids empty: evidence must come from
    # the journal, not from the live (pre-restart) STATE.
    assert not ggpbot.STATE.get("bot_close_order_ids")
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["remaining_qty"] == 0.5
    assert ggpbot.STATE["tp1_hit"] is True


def test_tp1_evidence_rejects_wrong_position_side(tmp_path, monkeypatch):
    # The recorded close order is filled and matches the side/quantity but belongs
    # to the opposite hedge leg: it must NOT be accepted as this trade's TP1.
    journal, _ = _seed_journal(tmp_path, snapshot_overrides={"remaining_qty": 1.0})

    class WrongLegEvidence(MockExchange):
        def fetch_closed_orders(self, symbol=None, since=None, limit=None):
            return [{"id": "close-tp1", "status": "closed", "side": "sell",
                     "filled": 1.0, "average": 105.0,
                     "info": {"orderId": "close-tp1", "type": "MARKET", "positionSide": "SHORT"}}]

    ex = WrongLegEvidence(position=_long_position(qty=0.5), open_orders=[_native_stop(qty=0.5)])
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE["bot_close_order_ids"] = ["close-tp1"]
    assert ggpbot.startup_trade_recovery() is False
    assert ggpbot.STATE["tp1_hit"] is False
    assert "unverified_position_reduction_requires_tp1_fill_evidence" in str(ggpbot.STATE["recovery_reason"])


def test_tp1_evidence_rejects_wrong_fill_quantity(tmp_path, monkeypatch):
    # A filled bot close order with a quantity far from the expected 50% TP1 size is
    # not a TP1 fill (e.g. a small partial or a different close).
    journal, _ = _seed_journal(tmp_path, snapshot_overrides={"remaining_qty": 1.0})

    class WrongQtyEvidence(MockExchange):
        def fetch_closed_orders(self, symbol=None, since=None, limit=None):
            return [{"id": "close-tp1", "status": "closed", "side": "sell",
                     "filled": 0.1, "average": 105.0,
                     "info": {"orderId": "close-tp1", "type": "MARKET", "positionSide": "LONG"}}]

    ex = WrongQtyEvidence(position=_long_position(qty=0.5), open_orders=[_native_stop(qty=0.5)])
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE["bot_close_order_ids"] = ["close-tp1"]
    assert ggpbot.startup_trade_recovery() is False
    assert ggpbot.STATE["tp1_hit"] is False


def test_manual_or_external_reduction_is_not_relabelled_as_tp1(tmp_path, monkeypatch):
    # Journal recorded 1.0 remaining; BingX proves 0.5 but there is NO evidence of a
    # bot TP1 order. This could be a manual/external close, so recovery must Hold
    # rather than silently record TP1 and change the management stage.
    journal, _ = _seed_journal(tmp_path, snapshot_overrides={"remaining_qty": 1.0})
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    # MockExchange.fetch_closed_orders returns [] by default -> no TP1 evidence.
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_long_position(qty=0.5),
                                                   open_orders=[_native_stop(qty=0.5)]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is False
    assert ggpbot.STATE["recovery_hold"] is True
    assert "unverified_position_reduction_requires_tp1_fill_evidence" in str(ggpbot.STATE["recovery_reason"])
    assert ggpbot.STATE["tp1_hit"] is False
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is True


def test_recorded_tp1_hit_before_crash_still_restores(tmp_path, monkeypatch):
    # The journal itself already recorded tp1_hit before the crash: no re-derivation
    # is needed, and the reduced remainder is restored without holding.
    journal, _ = _seed_journal(tmp_path, snapshot_overrides={"remaining_qty": 1.0,
                                                             "tp1_hit": True})
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_long_position(qty=0.5),
                                                   open_orders=[_native_stop(qty=0.5)]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["tp1_hit"] is True
    assert ggpbot.STATE["remaining_qty"] == 0.5


def test_tp1_close_failure_then_retry_is_idempotent(tmp_path, monkeypatch):
    journal, trade_id = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)

    class CloseFailsOnce(MockExchange):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.calls = 0

        def create_order(self, symbol, kind, side, amount, price=None, params=None):
            if kind == "market":
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("transient network error")
            return super().create_order(symbol, kind, side, amount, price, params)

    ex = CloseFailsOnce(position=_long_position(), open_orders=[_native_stop()])
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE.update({"open": True, "side": "BUY", "current_symbol": "BTC/USDT:USDT",
                         "entry": 100.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 2.0,
                         "trade_id": trade_id, "native_sl_order_id": "111"})
    # First attempt is ambiguous: it must NOT be treated as success and must block.
    assert ggpbot.safe_close_position("BTC/USDT:USDT", close_reason="TP1") is False
    assert ggpbot.STATE["execution_unresolved"] is True
    # A second blind MARKET close is refused while the outcome is unresolved.
    assert ggpbot.safe_close_position("BTC/USDT:USDT", close_reason="TP1") is False


def test_close_preflight_blocks_subminimum_exchange_residual_without_market_write(monkeypatch):
    class BingXMinimumExchange(MockExchange):
        def __init__(self):
            super().__init__(position={
                "symbol": "LTC/USDT:USDT", "side": "long", "contracts": 0.05,
                "entryPrice": 40.0, "markPrice": 43.91,
                "info": {"positionSide": "LONG", "positionAmt": "0.05"},
            })
            self._markets["LTC/USDT:USDT"] = {
                "id": "LTC-USDT", "contractSize": 1.0,
                "limits": {"amount": {"min": 0.1}, "cost": {"min": 0.0}},
                "info": {"tradeMinQuantity": "0.1"},
            }

    ex = BingXMinimumExchange()
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE.update({
        "open": True, "side": "BUY", "current_symbol": "LTC/USDT:USDT",
        "entry": 40.0, "qty": 1.0, "initial_qty": 1.0,
        "remaining_qty": 1.0, "mark_price": 43.91,
    })

    assert ggpbot.safe_close_position("LTC/USDT:USDT", close_reason="TP2") is False
    assert ex.create_calls == []
    assert ggpbot.STATE["execution_unresolved"] is False
    assert ggpbot.STATE["close_reconciliation_required"] is False
    assert ggpbot.STATE["recovery_hold"] is False
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is False
    assert "below BingX minimum amount" in ggpbot.STATE["close_blocked_reason"]


def test_close_quantity_preflight_returns_exchange_precision_normalization(monkeypatch):
    class PrecisionExchange(MockExchange):
        def market(self, symbol):
            return {
                "id": "LTC-USDT", "contractSize": 1.0,
                "limits": {"amount": {"min": 0.1}, "cost": {"min": 0.0}},
                "precision": {"amount": 0.1},
                "info": {"tradeMinQuantity": "0.1"},
            }

        def amount_to_precision(self, symbol, amount):
            return f"{round(float(amount), 1):.1f}"

    monkeypatch.setattr(ggpbot, "ex", PrecisionExchange())
    ggpbot.STATE["remaining_qty"] = 0.26
    normalized, error = ggpbot._close_quantity_preflight(
        "LTC/USDT:USDT", 0.26, before=0.26, position={}
    )
    assert error is None
    assert normalized == 0.2
    assert normalized <= 0.26


def test_explicit_bingx_close_rejection_is_reconciled_without_unresolved_state(monkeypatch):
    class RejectingExchange(MockExchange):
        def create_order(self, symbol, kind, side, amount, price=None, params=None):
            self.create_calls.append((symbol, kind, side, amount, params or {}))
            if kind == "market":
                raise ggpbot.ccxt.InvalidOrder("bingx rejected close quantity")
            return super().create_order(symbol, kind, side, amount, price, params)

    ex = RejectingExchange(position=_long_position(qty=2.0))
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE.update({
        "open": True, "side": "BUY", "current_symbol": "BTC/USDT:USDT",
        "entry": 100.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 2.0,
    })

    assert ggpbot.safe_close_position("BTC/USDT:USDT", close_reason="TP2") is False
    assert len([call for call in ex.create_calls if call[1] == "market"]) == 1
    assert ggpbot.STATE["execution_unresolved"] is False
    assert ggpbot.STATE["close_reconciliation_required"] is False
    assert ggpbot.STATE["close_rejection_kind"] == "EXCHANGE_REJECTED"
    # The cooldown prevents a duplicate close attempt in the next management tick.
    assert ggpbot.safe_close_position("BTC/USDT:USDT", close_reason="TP2") is False
    assert len([call for call in ex.create_calls if call[1] == "market"]) == 1


def test_tp2_runs_only_after_tp1_is_verified(tmp_path, monkeypatch):
    journal, trade_id = _seed_journal(tmp_path, snapshot_overrides={"tp1_hit": True,
                                                                   "remaining_qty": 1.0})
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_long_position(qty=1.0),
                                                   open_orders=[_native_stop(qty=1.0)]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["tp1_hit"] is True
    assert ggpbot.STATE["tp2_hit"] is False


# --------------------------------------------------------------------------- #
# 11: duplicate runtime event must not double-act
# --------------------------------------------------------------------------- #
def test_runtime_recovery_is_idempotent_on_repeat_call(tmp_path, monkeypatch):
    journal, _ = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_long_position(),
                                                   open_orders=[_native_stop()]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is True
    first_hold = ggpbot.STATE["recovery_hold"]
    # A second immediate recovery call must not corrupt the verified state.
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["recovery_hold"] == first_hold is False
    assert ggpbot.STATE["native_sl_status"] == "VERIFIED"


# --------------------------------------------------------------------------- #
# 12 & 13: timeout after close and accepted-but-still-open close
# --------------------------------------------------------------------------- #
def test_close_timeout_blocks_and_does_not_resubmit(tmp_path, monkeypatch):
    journal, trade_id = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)

    class TimeoutClose(MockExchange):
        def create_order(self, symbol, kind, side, amount, price=None, params=None):
            if kind == "market":
                self.create_calls.append((symbol, kind, side, amount, params or {}))
                raise TimeoutError("timeout after submission")
            return super().create_order(symbol, kind, side, amount, price, params)

    ex = TimeoutClose(position=_long_position(), open_orders=[_native_stop()])
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE.update({"open": True, "side": "BUY", "current_symbol": "BTC/USDT:USDT",
                         "entry": 100.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 2.0,
                         "trade_id": trade_id})
    assert ggpbot.safe_close_position("BTC/USDT:USDT", close_reason="TP1") is False
    assert len([c for c in ex.create_calls if c[1] == "market"]) == 1
    assert ggpbot.STATE["execution_unresolved"] is True
    assert ggpbot.STATE["pending_close_client_order_id"]
    assert ggpbot.STATE["pending_close_before_qty"] == 2.0


def test_close_timeout_persists_client_identity_and_recovers_accepted_order(monkeypatch):
    class AcceptedAfterLostResponse(MockExchange):
        def __init__(self):
            super().__init__(position=_long_position(qty=1.0))
            self.close_order = None

        def fetch_order(self, order_id, symbol=None, params=None):
            if self.close_order and (
                str(order_id) == str(self.close_order.get("clientOrderId"))
                or str(order_id) == str(self.close_order.get("id"))
            ):
                return self.close_order
            return super().fetch_order(order_id, symbol, params)

    ex = AcceptedAfterLostResponse()
    ex.close_order = {"id": "close-42", "clientOrderId": "GGP-C-T-SCEN-abc123",
                      "status": "closed", "filled": 1.0, "average": 102.0}
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE.update({
        "open": True, "side": "BUY", "current_symbol": "BTC/USDT:USDT",
        "entry": 100.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 2.0,
        "execution_unresolved": True, "close_reconciliation_required": True,
        "pending_close_order_id": None, "pending_close_client_order_id": "GGP-C-T-SCEN-abc123",
        "pending_close_reason": "TP1", "pending_close_before_qty": 2.0,
        "pending_close_requested_qty": 1.0, "pending_close_started_at": time.time(),
    })
    snap = SimpleNamespace(qty=1.0)
    assert ggpbot._resolve_pending_close_from_snapshot("BTC/USDT:USDT", snap) is True
    assert ggpbot.STATE["execution_unresolved"] is False
    assert ggpbot.STATE["close_reconciliation_required"] is False
    assert ggpbot.STATE["pending_close_order_id"] is None
    assert ggpbot.STATE["pending_close_client_order_id"] is None
    assert ggpbot.STATE["remaining_qty"] == 1.0
    assert ggpbot.STATE["tp1_hit"] is True


def test_close_reconciliation_keeps_hold_when_exchange_cannot_find_client_order(monkeypatch):
    ex = MockExchange(position=_long_position(qty=2.0))
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE.update({
        "open": True, "execution_unresolved": True, "close_reconciliation_required": True,
        "pending_close_client_order_id": "GGP-C-UNKNOWN-123",
        "pending_close_reason": "TP1", "pending_close_before_qty": 2.0,
    })
    assert ggpbot._resolve_pending_close_from_snapshot(
        "BTC/USDT:USDT", SimpleNamespace(qty=2.0)
    ) is False
    assert ggpbot.STATE["execution_unresolved"] is True
    assert ggpbot.STATE["close_reconciliation_required"] is True


def test_close_reconciliation_recovers_after_temporary_api_outage(monkeypatch):
    class FlakyLookup(MockExchange):
        def __init__(self):
            super().__init__(position=_long_position(qty=1.5))
            self.lookups = 0

        def fetch_order(self, order_id, symbol=None, params=None):
            self.lookups += 1
            # safe_api_call performs three bounded attempts for read-only
            # exchange calls. Model a full transient outage window, then recovery.
            if self.lookups <= 3:
                raise RuntimeError("temporary API outage")
            return {"id": "close-flaky", "clientOrderId": "GGP-C-RECOVER-1",
                    "status": "closed", "filled": 0.5, "average": 101.0}

        def fetch_open_orders(self, symbol=None, since=None, limit=None, params=None):
            # A transient empty listing is not authoritative. The subsequent
            # direct lookup is the exchange evidence needed to resolve this order.
            return []

        def fetch_closed_orders(self, symbol=None, since=None, limit=None):
            return []

    ex = FlakyLookup()
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE.update({
        "open": True, "execution_unresolved": True, "close_reconciliation_required": True,
        "pending_close_client_order_id": "GGP-C-RECOVER-1",
        "pending_close_reason": "TP1", "pending_close_before_qty": 2.0,
        "pending_close_requested_qty": 1.0, "initial_qty": 2.0,
    })
    snap = SimpleNamespace(qty=1.5)
    assert ggpbot._resolve_pending_close_from_snapshot("BTC/USDT:USDT", snap) is False
    assert ggpbot.STATE["execution_unresolved"] is True
    assert ggpbot._resolve_pending_close_from_snapshot("BTC/USDT:USDT", snap) is True
    assert ggpbot.STATE["execution_unresolved"] is False
    assert ggpbot.STATE["remaining_qty"] == 1.5
    assert ggpbot.STATE["tp1_hit"] is False


def test_close_reconciliation_rejects_order_fill_position_delta_mismatch(monkeypatch):
    class MismatchedFill(MockExchange):
        def fetch_order(self, order_id, symbol=None, params=None):
            return {"id": "close-mismatch", "clientOrderId": "GGP-C-MISMATCH-1",
                    "status": "closed", "filled": 0.25, "average": 101.0}

    monkeypatch.setattr(ggpbot, "ex", MismatchedFill(position=_long_position(qty=1.5)))
    _fresh_state()
    ggpbot.STATE.update({
        "open": True, "execution_unresolved": True, "close_reconciliation_required": True,
        "pending_close_client_order_id": "GGP-C-MISMATCH-1",
        "pending_close_reason": "TP1", "pending_close_before_qty": 2.0,
        "pending_close_requested_qty": 1.0, "initial_qty": 2.0,
    })
    assert ggpbot._resolve_pending_close_from_snapshot(
        "BTC/USDT:USDT", SimpleNamespace(qty=1.5)
    ) is False
    assert ggpbot.STATE["execution_unresolved"] is True
    assert ggpbot.STATE["pending_close_client_order_id"] == "GGP-C-MISMATCH-1"


def test_close_reconciliation_rejects_missing_authoritative_fill_quantity(monkeypatch):
    class MissingFill(MockExchange):
        def fetch_order(self, order_id, symbol=None, params=None):
            return {"id": "close-no-fill-data", "clientOrderId": "GGP-C-NOFILL-1",
                    "status": "closed", "average": 101.0}

    monkeypatch.setattr(ggpbot, "ex", MissingFill(position=_long_position(qty=1.5)))
    _fresh_state()
    ggpbot.STATE.update({
        "open": True, "execution_unresolved": True, "close_reconciliation_required": True,
        "pending_close_client_order_id": "GGP-C-NOFILL-1",
        "pending_close_reason": "TP1", "pending_close_before_qty": 2.0,
        "pending_close_requested_qty": 1.0, "initial_qty": 2.0,
    })
    assert ggpbot._resolve_pending_close_from_snapshot(
        "BTC/USDT:USDT", SimpleNamespace(qty=1.5)
    ) is False
    assert ggpbot.STATE["execution_unresolved"] is True


def test_rejected_close_without_position_delta_releases_execution_gate(monkeypatch):
    class RejectedLookup(MockExchange):
        def fetch_order(self, order_id, symbol=None, params=None):
            return {"id": "close-rejected", "clientOrderId": "GGP-C-REJECT-1",
                    "status": "rejected", "filled": 0.0}

    monkeypatch.setattr(ggpbot, "ex", RejectedLookup(position=_long_position(qty=2.0)))
    _fresh_state()
    ggpbot.STATE.update({
        "open": True, "execution_unresolved": True, "close_reconciliation_required": True,
        "pending_close_client_order_id": "GGP-C-REJECT-1",
        "pending_close_reason": "TP1", "pending_close_before_qty": 2.0,
    })
    assert ggpbot._resolve_pending_close_from_snapshot(
        "BTC/USDT:USDT", SimpleNamespace(qty=2.0)
    ) is True
    assert ggpbot.STATE["execution_unresolved"] is False
    assert ggpbot.STATE["pending_close_client_order_id"] is None


def test_restart_recovers_persisted_pending_close_by_client_id(tmp_path, monkeypatch):
    journal, _ = _seed_journal(tmp_path, snapshot_overrides={
        "execution_unresolved": True, "close_reconciliation_required": True,
        "pending_close_order_id": None, "pending_close_client_order_id": "GGP-C-RESTART-1",
        "pending_close_reason": "TP1", "pending_close_before_qty": 2.0,
        "pending_close_requested_qty": 1.0, "pending_close_started_at": time.time(),
    })
    class RestartLookup(MockExchange):
        def fetch_order(self, order_id, symbol=None, params=None):
            if str(order_id) == "GGP-C-RESTART-1":
                return {"id": "close-restart", "clientOrderId": "GGP-C-RESTART-1",
                        "status": "closed", "filled": 1.0, "average": 105.0}
            return None

    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    monkeypatch.setattr(ggpbot, "ex", RestartLookup(
        position=_long_position(qty=1.0), open_orders=[_native_stop(qty=1.0)]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["execution_unresolved"] is False
    assert ggpbot.STATE["tp1_hit"] is True
    assert ggpbot.STATE["remaining_qty"] == 1.0


def test_accepted_close_that_leaves_position_open_is_not_verified(tmp_path, monkeypatch):
    journal, trade_id = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)

    class NoDeltaClose(MockExchange):
        def create_order(self, symbol, kind, side, amount, price=None, params=None):
            if kind == "market":
                self.create_calls.append((symbol, kind, side, amount, params or {}))
                return {"id": "mk-nodelta", "status": "closed", "filled": amount, "average": 100.0}
            return super().create_order(symbol, kind, side, amount, price, params)

        def fetch_order(self, order_id, symbol=None, params=None):
            if str(order_id) == "mk-nodelta":
                return {"id": "mk-nodelta", "status": "closed", "filled": 0.0}
            return super().fetch_order(order_id, symbol, params)

    # The exchange still reports the full 2.0 position, so no reduction happened.
    ex = NoDeltaClose(position=_long_position(qty=2.0), open_orders=[_native_stop()])
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    ggpbot.STATE.update({"open": True, "side": "BUY", "current_symbol": "BTC/USDT:USDT",
                         "entry": 100.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 2.0,
                         "trade_id": trade_id})
    assert ggpbot.safe_close_position("BTC/USDT:USDT", close_reason="TP1") is False
    assert ggpbot.STATE["close_verified"] is False


# --------------------------------------------------------------------------- #
# 14: native SL modification failure must keep protection honest
# --------------------------------------------------------------------------- #
def test_native_sl_move_failure_retains_previous_protection(tmp_path, monkeypatch):
    # Post-entry modification is intentionally a no-op: the original verified
    # BingX stop remains unchanged and no order-management API is called.
    journal, trade_id = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    ex = MockExchange(hedged=True, position=_long_position(), open_orders=[_native_stop()],
                      cancel_replace=False, fail_cancel=True)
    monkeypatch.setattr(ggpbot, "ex", ex)
    ggpbot.STATE.update({"open": True, "side": "BUY", "current_symbol": "BTC/USDT:USDT",
                         "entry": 100.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 2.0,
                         "trade_id": trade_id, "position_mode": "HEDGE", "position_side": "LONG",
                         "native_sl_order_id": "111", "native_sl_verified": True,
                         "native_sl_status": "VERIFIED", "native_sl_original_price": 95.0,
                         "recovery_hold": False})
    assert ggpbot.move_native_stop_on_exchange("BTC/USDT:USDT", 100.5, 2.0,
                                               reason="BREAKEVEN") is False
    assert ggpbot.STATE["native_sl_verified"] is True
    assert ggpbot.STATE["native_sl_status"] == "VERIFIED"
    assert ggpbot.STATE["native_sl_original_price"] == pytest.approx(95.0)
    assert ggpbot.STATE["recovery_hold"] is False
    assert ggpbot.STATE["native_sl_order_id"] == "111"
    assert ex.cancel_calls == []
    assert ex.cancel_replace_calls == []
    assert ex.create_calls == []
    assert len(ex.open_orders) == 1


def test_native_sl_move_attempt_never_cancels_or_replaces_original_stop(tmp_path, monkeypatch):
    # Even if an exchange mock would allow Cancel/Replace, the production
    # policy forbids post-entry native-stop movement.
    journal, trade_id = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)

    ex = MockExchange(hedged=True, position=_long_position(),
                      open_orders=[_native_stop(order_id="111")], cancel_replace=True)
    monkeypatch.setattr(ggpbot, "ex", ex)
    ggpbot.STATE.update({"open": True, "side": "BUY", "current_symbol": "BTC/USDT:USDT",
                         "entry": 100.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 2.0,
                         "trade_id": trade_id, "position_mode": "HEDGE", "position_side": "LONG",
                         "native_sl_order_id": "111", "native_sl_verified": True,
                         "native_sl_status": "VERIFIED", "native_sl_original_price": 95.0,
                         "recovery_hold": False})
    assert ggpbot.move_native_stop_on_exchange("BTC/USDT:USDT", 100.5, 2.0,
                                               reason="BREAKEVEN") is False
    assert ggpbot.STATE["recovery_hold"] is False
    assert ggpbot.STATE["native_sl_verified"] is True
    assert ggpbot.STATE["native_sl_order_id"] == "111"
    assert ggpbot.STATE["native_sl_original_price"] == pytest.approx(95.0)
    assert ex.cancel_calls == []
    assert ex.cancel_replace_calls == []
    assert ex.create_calls == []
    assert [order["id"] for order in ex.open_orders] == ["111"]


def test_native_sl_move_attempt_leaves_journal_protection_unchanged(tmp_path, monkeypatch):
    journal, trade_id = _seed_journal(tmp_path)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    ex = MockExchange(hedged=True, position=_long_position(), open_orders=[_native_stop()])
    monkeypatch.setattr(ggpbot, "ex", ex)
    ggpbot.STATE.update({"open": True, "side": "BUY", "current_symbol": "BTC/USDT:USDT",
                         "entry": 100.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 2.0,
                         "trade_id": trade_id, "position_mode": "HEDGE", "position_side": "LONG",
                         "native_sl_order_id": "111", "native_sl_verified": True,
                         "native_sl_status": "VERIFIED", "native_sl_original_price": 95.0,
                         "recovery_hold": False})
    assert ggpbot.move_native_stop_on_exchange("BTC/USDT:USDT", 100.5, 2.0,
                                               reason="BREAKEVEN") is False
    row = journal.get(trade_id)
    assert row["state"]["native_sl_original_price"] == pytest.approx(95.0)
    assert row["state"]["native_sl_order_id"] == "111"
    assert ex.cancel_replace_calls == []
    assert [order["id"] for order in ex.open_orders] == ["111"]


# --------------------------------------------------------------------------- #
# 15: journal recovery after restart
# --------------------------------------------------------------------------- #
def test_journal_survives_restart_and_reloads_state(tmp_path, monkeypatch):
    journal, trade_id = _seed_journal(tmp_path, snapshot_overrides={"tp1_hit": True,
                                                                   "remaining_qty": 1.0})
    # Re-open the same file to emulate a process restart.
    reopened = TradeJournal(str(Path(tmp_path) / "trade.sqlite3"))
    row = reopened.get(trade_id)
    assert row["state"]["tp1_hit"] is True
    assert row["remaining_qty"] == 1.0
    assert row["state"]["synthetic_sl"] == 95.0


# --------------------------------------------------------------------------- #
# Trade-lock lifecycle: a lock is released only by safe full-close finalization
# --------------------------------------------------------------------------- #
def test_verified_full_close_finalizer_releases_active_trade_lock(monkeypatch):
    _fresh_state()
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "MODE_LIVE", True)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", None)
    monkeypatch.setattr(ggpbot, "tg_close", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "clear_position_dashboard", lambda: None)
    monkeypatch.setattr(ggpbot, "update_stats", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", True)
    ggpbot.RECOVERY_BLOCK_ENTRIES = False
    ggpbot.MEMORY["position_status"] = "FLAT"
    ggpbot.STATE.update({
        "open": True, "close_verified": True, "current_symbol": "BTC/USDT:USDT",
        "side": "BUY", "entry": 100.0, "qty": 0.0, "initial_qty": 1.0,
        "remaining_qty": 0.0, "exchange_qty": 0.0, "trade_id": None,
        "entry_time": time.time(), "last_close_fill_price": 101.0,
        "last_close_realized_pnl": 1.0, "last_close_pnl_source": "BINGX_ORDER_REALIZED_PNL",
        "last_close_pnl_complete": True, "last_close_reason": "TEST_VERIFIED_CLOSE",
        "execution_unresolved": False, "close_reconciliation_required": False,
        "recovery_hold": False, "initial_margin": 5.0,
    })
    ggpbot.TRADE_STATE.update({"in_position": True, "symbol": "BTC/USDT:USDT"})
    try:
        result = ggpbot.finalize_trade_with_reality("BTC/USDT:USDT", "TEST_VERIFIED_CLOSE")
        assert result[0] == pytest.approx(1.0)
        assert result[1] == pytest.approx(20.0)
        assert ggpbot.STATE["open"] is False
        assert ggpbot.TRADE_STATE["in_position"] is False
        assert ggpbot._ACTIVE_TRADE is False
    finally:
        ggpbot.RECOVERY_BLOCK_ENTRIES = False
        ggpbot.MEMORY["position_status"] = "FLAT"
        ggpbot._ACTIVE_TRADE = False


@pytest.mark.parametrize("blocked_flag", [
    "execution_unresolved", "close_reconciliation_required", "recovery_hold",
])
def test_verified_full_close_retains_lock_if_recovery_gate_remains(monkeypatch, blocked_flag):
    _fresh_state()
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "MODE_LIVE", True)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", None)
    monkeypatch.setattr(ggpbot, "tg_close", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "clear_position_dashboard", lambda: None)
    monkeypatch.setattr(ggpbot, "update_stats", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", True)
    ggpbot.RECOVERY_BLOCK_ENTRIES = False
    ggpbot.MEMORY["position_status"] = "FLAT"
    ggpbot.STATE.update({
        "open": True, "close_verified": True, "current_symbol": "BTC/USDT:USDT",
        "side": "BUY", "entry": 100.0, "qty": 0.0, "initial_qty": 1.0,
        "remaining_qty": 0.0, "exchange_qty": 0.0, "trade_id": None,
        "entry_time": time.time(), "last_close_fill_price": 101.0,
        "last_close_realized_pnl": 1.0, "last_close_pnl_source": "BINGX_ORDER_REALIZED_PNL",
        "last_close_pnl_complete": True, "last_close_reason": "TEST_VERIFIED_CLOSE",
        "execution_unresolved": False, "close_reconciliation_required": False,
        "recovery_hold": False, "initial_margin": 5.0,
    })
    ggpbot.STATE[blocked_flag] = True
    ggpbot.TRADE_STATE.update({"in_position": True, "symbol": "BTC/USDT:USDT"})
    try:
        ggpbot.finalize_trade_with_reality("BTC/USDT:USDT", "TEST_VERIFIED_CLOSE")
        assert ggpbot.STATE["open"] is False
        assert ggpbot._ACTIVE_TRADE is True
    finally:
        ggpbot.STATE[blocked_flag] = False
        ggpbot.RECOVERY_BLOCK_ENTRIES = False
        ggpbot.MEMORY["position_status"] = "FLAT"
        ggpbot._ACTIVE_TRADE = False


def test_open_position_reports_held_trade_lock_without_releasing_it(monkeypatch):
    _fresh_state()
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", True)
    messages = []
    monkeypatch.setattr(ggpbot, "log_execution", lambda message, *args, **kwargs: messages.append(str(message)))
    assert ggpbot.open_position("BUY", 1.0, "BTC/USDT:USDT") is None
    assert ggpbot._ACTIVE_TRADE is True
    assert any("[ENTRY_LOCKED]" in message for message in messages)


# --------------------------------------------------------------------------- #
# 16: no new entries while Recovery Hold is active
# --------------------------------------------------------------------------- #
def test_no_new_entry_during_recovery_hold(monkeypatch):
    monkeypatch.setattr(ggpbot, "refresh_unified_institutional_watchlist", lambda: None)
    ggpbot.RECOVERY_BLOCK_ENTRIES = True
    ggpbot.STATE.update({"open": True, "recovery_hold": True})
    assert ggpbot.smart_opportunity_selection() is False


def test_no_new_entry_when_position_status_unknown(monkeypatch):
    monkeypatch.setattr(ggpbot, "refresh_unified_institutional_watchlist", lambda: None)
    ggpbot.RECOVERY_BLOCK_ENTRIES = False
    ggpbot.STATE.update({"open": False})
    ggpbot.MEMORY["position_status"] = "UNKNOWN"
    try:
        assert ggpbot.smart_opportunity_selection() is False
    finally:
        ggpbot.MEMORY["position_status"] = "FLAT"


# --------------------------------------------------------------------------- #
# 17 & 18: Medium = 50% and Strong = 60% of available balance at 20x
# --------------------------------------------------------------------------- #
def test_medium_allocation_is_fifty_percent_of_available_balance():
    result = calculate_position_size(
        classification="TREND", available_balance=1000.0, entry_price=100.0,
        stop_price=99.99, side="BUY", leverage=20, contract_size=1.0)
    assert result.allocation_pct == pytest.approx(0.50)
    assert result.target_margin == pytest.approx(500.0)
    assert result.target_notional == pytest.approx(10000.0)
    assert result.margin_required == pytest.approx(500.0)
    assert allocation_for_classification("TREND")[0] == pytest.approx(0.50)


def test_strong_allocation_is_sixty_percent_only_with_authorization():
    result = calculate_position_size(
        classification="SNIPER", available_balance=1000.0, entry_price=100.0,
        stop_price=99.99, side="BUY", leverage=20, contract_size=1.0)
    assert result.allocation_pct == pytest.approx(0.60)
    assert result.target_margin == pytest.approx(600.0)
    assert result.margin_required == pytest.approx(600.0)
    # A bare SNIPER label without Watchlist authorization is downgraded to 50%.
    assert effective_sizing_classification("SNIPER", strong_tier_authorized=False) == "TREND"


def test_strong_tier_requires_independent_evidence_not_label():
    weak = {"score": 90, "volume_confirmed": False,
            "market_structure": {"confirmed": True},
            "order_block": {"strength": 6, "distance_atr": 1.0, "status": "FRESH"},
            "decision_setup_type": "REVERSAL_ENGINE"}
    strong = {**weak, "volume_confirmed": True}
    assert is_strong_candidate(strong) is True
    assert is_strong_candidate(weak) is False


# --------------------------------------------------------------------------- #
# 19 & 20: contract size / precision respected; stop loss is reported, not capped
# --------------------------------------------------------------------------- #
def test_contract_size_and_precision_are_respected():
    result = calculate_position_size(
        classification="TREND", available_balance=1000.0, entry_price=100.0,
        stop_price=100.01, side="SELL", leverage=20, contract_size=0.01)
    assert result.quantity * result.contract_size * 100 == pytest.approx(result.final_notional)
    assert result.final_notional == pytest.approx(result.target_notional)
    assert result.margin_required == pytest.approx(result.target_margin)


def test_wide_stop_does_not_reduce_the_authorized_margin_allocation():
    result = calculate_position_size(
        classification="SNIPER", available_balance=10.0, entry_price=100.0,
        stop_price=99.0, side="BUY", leverage=20, contract_size=1.0)
    # A wide technical stop changes reported loss, never the approved position size.
    assert result.margin_required == pytest.approx(result.target_margin)
    assert result.final_notional == pytest.approx(result.target_notional)
    assert result.estimated_risk_pct > 1.0
    assert result.estimated_loss_at_stop > 0


# --------------------------------------------------------------------------- #
# Entry-fill reconciliation (the RECOVERY_HOLD root-cause fix)
# --------------------------------------------------------------------------- #
def test_entry_fill_reconciliation_uses_only_exchange_evidence():
    row = {"trade_id": "T", "symbol": "BTC/USDT:USDT", "side": "BUY", "state": {}}
    order = {"id": "E-1", "status": "closed", "filled": 1.5, "average": 100.25}
    updates, error = reconcile_entry_fill(row, order, exchange_open_qty=1.5)
    assert error is None
    assert updates["actual_filled_qty"] == 1.5
    assert updates["entry"] == 100.25
    # No fill evidence -> no fabricated quantity.
    updates, error = reconcile_entry_fill(row, {"status": "closed", "filled": 0})
    assert not updates and error


def test_entry_pending_with_proven_fill_does_not_stay_in_hold(tmp_path, monkeypatch):
    # Row crashed before the post-fill checkpoint: actual_filled_qty is missing,
    # but the exchange entry order proves the fill. Recovery must NOT hold.
    journal, trade_id = _seed_journal(tmp_path, snapshot_overrides={
        "actual_filled_qty": 0.0, "entry_execution_state": "ENTRY_PENDING"})
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    ex = MockExchange(position=_long_position(), open_orders=[_native_stop()],
                      entry_order={"id": "E-1", "clientOrderId": "GGP-CLIENT",
                                   "status": "closed", "filled": 2.0, "average": 100.0})
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["recovery_hold"] is False
    assert ggpbot.STATE["actual_filled_qty"] == 2.0


def test_entry_pending_without_fill_evidence_still_holds(tmp_path, monkeypatch):
    journal, trade_id = _seed_journal(tmp_path, snapshot_overrides={
        "actual_filled_qty": 0.0, "entry_execution_state": "ENTRY_PENDING"})
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    # No entry order retrievable -> no proof -> must stay in Hold.
    ex = MockExchange(position=_long_position(), open_orders=[_native_stop()], entry_order=None)
    monkeypatch.setattr(ggpbot, "ex", ex)
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is False
    assert ggpbot.STATE["recovery_hold"] is True


# --------------------------------------------------------------------------- #
# Native-stop replacement gateway (direct, with mock exchange)
# --------------------------------------------------------------------------- #
def test_replace_native_stop_uses_cancel_replace_and_verifies():
    ex = MockExchange(hedged=True, position=_long_position(),
                      open_orders=[_native_stop(order_id="old-sl")])
    service = TradeExecutionService(ex)
    result = service.replace_native_stop(
        symbol="BTC/USDT:USDT", side="BUY", quantity=2.0, new_trigger_price=100.5,
        mode=PositionMode.HEDGE, position_side="LONG", previous_order_id="old-sl",
        previous_trigger_price=95.0, previous_quantity=2.0)
    assert result.moved is True
    assert result.order_id == "sl-replaced"
    assert ex.cancel_replace_calls
    assert all(str(o.get("id")) != "old-sl" for o in ex.open_orders)


def test_replace_native_stop_falls_back_to_cancel_then_place():
    ex = MockExchange(hedged=False, position=_long_position(),
                      open_orders=[_native_stop(order_id="old-sl",
                                                position_side="BOTH")],
                      cancel_replace=False)
    service = TradeExecutionService(ex)
    result = service.replace_native_stop(
        symbol="BTC/USDT:USDT", side="BUY", quantity=2.0, new_trigger_price=100.5,
        mode=PositionMode.ONE_WAY, position_side="BOTH", previous_order_id="old-sl",
        previous_trigger_price=95.0, previous_quantity=2.0)
    assert result.moved is True
    assert ex.cancel_calls == [("old-sl", "BTC/USDT:USDT")]


def test_replace_native_stop_is_fail_closed_when_cancel_ambiguous():
    # The cancel fails, so the OLD stop is still live. The result must be RETAINED
    # (protection preserved), never LOST, and never a fabricated MOVED.
    ex = MockExchange(hedged=True, open_orders=[_native_stop(order_id="old-sl")],
                      cancel_replace=False, fail_cancel=True)
    service = TradeExecutionService(ex)
    result = service.replace_native_stop(
        symbol="BTC/USDT:USDT", side="BUY", quantity=2.0, new_trigger_price=100.5,
        mode=PositionMode.HEDGE, position_side="LONG", previous_order_id="old-sl",
        previous_trigger_price=95.0, previous_quantity=2.0)
    assert result.outcome == "RETAINED"
    assert result.order_id == "old-sl"
    assert result.protected is True


def test_replace_native_stop_cancel_replace_failure_does_not_lose_old_stop():
    # cancelReplace raises before doing anything; the old stop must remain verified.
    class CancelReplaceRaises(MockExchange):
        def swapV1PrivatePostTradeCancelReplace(self, params=None):
            raise TimeoutError("cancelReplace transport timeout")

    ex = CancelReplaceRaises(hedged=True, open_orders=[_native_stop(order_id="old-sl")])
    service = TradeExecutionService(ex)
    result = service.replace_native_stop(
        symbol="BTC/USDT:USDT", side="BUY", quantity=2.0, new_trigger_price=100.5,
        mode=PositionMode.HEDGE, position_side="LONG", previous_order_id="old-sl",
        previous_trigger_price=95.0, previous_quantity=2.0)
    assert result.protected is True
    assert result.order_id == "old-sl"
    # The old stop is still present on the exchange.
    assert any(str(o.get("id")) == "old-sl" for o in ex.open_orders)


def test_replace_native_stop_never_creates_a_duplicate_stop():
    # cancelReplace silently does nothing (old stop stays). A naive implementation
    # could submit a second stop; place_verified must adopt the existing one.
    class NoOpCancelReplace(MockExchange):
        def swapV1PrivatePostTradeCancelReplace(self, params=None):
            return {"code": 0, "data": {"replaceResult": "false", "replaceMsg": "rejected"}}

    ex = NoOpCancelReplace(hedged=True, open_orders=[_native_stop(order_id="old-sl")])
    service = TradeExecutionService(ex)
    result = service.replace_native_stop(
        symbol="BTC/USDT:USDT", side="BUY", quantity=2.0, new_trigger_price=100.5,
        mode=PositionMode.HEDGE, position_side="LONG", previous_order_id="old-sl",
        previous_trigger_price=95.0, previous_quantity=2.0)
    assert result.protected is True
    stop_orders = [o for o in ex.open_orders if str(o.get("type")) == "STOP_MARKET"]
    assert len(stop_orders) == 1, f"expected a single stop, found {len(stop_orders)}"


def test_replace_native_stop_replaces_stale_mismatched_stop_and_verifies_quantity():
    # An active stop exists but with the WRONG quantity (stale after a partial
    # close). The move must not adopt it as verified; it must cancel it and place
    # a correctly-sized stop, and the returned id must match the new level/qty.
    ex = MockExchange(hedged=False, position=_long_position(), cancel_replace=False,
                      open_orders=[_native_stop(order_id="stale", qty=1.0, position_side="BOTH")])
    service = TradeExecutionService(ex)
    result = service.replace_native_stop(
        symbol="BTC/USDT:USDT", side="BUY", quantity=2.0, new_trigger_price=100.5,
        mode=PositionMode.ONE_WAY, position_side="BOTH", previous_order_id=None,
        previous_trigger_price=None, previous_quantity=None)
    assert result.moved is True
    stops = [o for o in ex.open_orders if str(o.get("type")) == "STOP_MARKET"]
    assert len(stops) == 1
    assert float(stops[0]["stopPrice"]) == 100.5
    assert float(stops[0]["quantity"]) == 2.0
    assert str(stops[0]["id"]) != "stale"


# --------------------------------------------------------------------------- #
# Hedge SHORT restart (mirror of scenario 6)
# --------------------------------------------------------------------------- #
def test_restart_hedge_short_position_restores(tmp_path, monkeypatch):
    journal, _ = _seed_journal(tmp_path, side="SELL", position_side="SHORT",
                               entry=100.0, sl=105.0, tp1=95.0, tp2=90.0,
                               snapshot_overrides={"side": "SELL", "position_side": "SHORT",
                                                   "synthetic_sl": 105.0, "native_sl_original_price": 105.0,
                                                   "sl": 105.0, "tp1_price": 95.0, "tp2_price": 90.0,
                                                   "synthetic_tp1": 95.0})
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", journal)
    stop = {"id": "111", "status": "NEW", "symbol": "BTC-USDT", "type": "STOP_MARKET",
            "side": "BUY", "positionSide": "SHORT", "stopPrice": "105.0", "origQty": "2.0"}
    monkeypatch.setattr(ggpbot, "ex", MockExchange(position=_short_position(), open_orders=[stop]))
    _fresh_state()
    assert ggpbot.startup_trade_recovery() is True
    assert ggpbot.STATE["side"] == "SELL"
    assert ggpbot.STATE["native_sl_status"] == "VERIFIED"



# --------------------------------------------------------------------------- #
# Runtime close reconciliation must use the persisted client ID when the
# exchange never returned an order ID (e.g. lost create_order response).
# --------------------------------------------------------------------------- #
def _seed_runtime_client_only_pending_close():
    _fresh_state()
    ggpbot.STATE.update({
        "open": True, "side": "SELL", "current_symbol": "BNB/USDT:USDT",
        "trade_id": "BNB-CLIENT-ID-RECOVERY",
        "execution_unresolved": True, "close_reconciliation_required": True,
        "pending_close_order_id": None,
        "pending_close_client_order_id": "GGP-C-BNB-CLIENTONLY-1",
        "pending_close_reason": "TP1",
        "pending_close_before_qty": 2.0,
        "pending_close_requested_qty": 1.0,
        "remaining_qty": 2.0,
    })


def _stub_runtime_close_resolution(monkeypatch, calls):
    def resolve(symbol, snap):
        calls.append((symbol, snap.qty))
        ggpbot.STATE.update({
            "execution_unresolved": False,
            "close_reconciliation_required": False,
            "pending_close_order_id": None,
            "pending_close_client_order_id": None,
        })
        return True
    monkeypatch.setattr(ggpbot, "_resolve_pending_close_from_snapshot", resolve)


def test_periodic_exchange_reconcile_resolves_pending_close_by_client_id(monkeypatch):
    _seed_runtime_client_only_pending_close()
    calls = []
    _stub_runtime_close_resolution(monkeypatch, calls)
    snap = SimpleNamespace(
        symbol="BNB/USDT:USDT", qty=1.0, entry_price=100.0, side="SELL", mark_price=99.0,
        unrealized_pnl=1.0, margin=5.0, roe_pct=20.0, liquidation_price=150.0,
    )
    sync = ggpbot._exchange_sync
    monkeypatch.setattr(sync, "fetch_live_snapshot", lambda symbol: snap)
    monkeypatch.setattr(sync, "last_fetch_status", "OPEN", raising=False)
    monkeypatch.setattr(sync, "_last_reconcile", 0.0, raising=False)
    monkeypatch.setattr(sync, "_reconcile_lock", __import__("threading").Lock(), raising=False)
    monkeypatch.setattr(ggpbot, "_apply_open_snapshot", lambda symbol, snapshot: None)

    assert sync.reconcile("BNB/USDT:USDT", ggpbot.STATE, force=True) == "OPEN"
    assert calls == [("BNB/USDT:USDT", 1.0)]
    assert ggpbot.STATE["execution_unresolved"] is False


def test_sync_position_state_resolves_pending_close_by_client_id(monkeypatch):
    _seed_runtime_client_only_pending_close()
    calls = []
    _stub_runtime_close_resolution(monkeypatch, calls)
    snap = SimpleNamespace(
        qty=1.0, entry_price=100.0, side="SELL", mark_price=99.0,
        unrealized_pnl=1.0, margin=5.0, roe_pct=20.0, liquidation_price=150.0,
    )
    sync = ggpbot._exchange_sync
    monkeypatch.setattr(sync, "fetch_live_snapshot", lambda symbol: snap)
    monkeypatch.setattr(sync, "last_fetch_status", "OPEN", raising=False)
    monkeypatch.setattr(ggpbot, "_apply_open_snapshot", lambda symbol, snapshot: None)
    monkeypatch.setattr(ggpbot, "_persist_trade_journal_snapshot", lambda **kwargs: None)

    result = ggpbot.sync_position_state("BNB/USDT:USDT")
    assert result == (99.0, 1.0, 5.0, 20.0)
    assert calls == [("BNB/USDT:USDT", 1.0)]
    assert ggpbot.STATE["execution_unresolved"] is False


# --------------------------------------------------------------------------- #
# Recovery supervisor policy: bounded retries, protected-manager continuity,
# and fail-closed emergency close transitions.
# --------------------------------------------------------------------------- #
def _complete_recovery_state():
    now = time.time()
    ggpbot.STATE.update({
        "open": True, "recovery_hold": True, "side": "BUY",
        "current_symbol": "BTC/USDT:USDT", "trade_id": "RECOVERY-TEST-1",
        "entry": 100.0, "qty": 2.0, "initial_qty": 2.0, "remaining_qty": 1.5,
        "synthetic_sl": 95.0, "sl": 95.0, "tp1_price": 105.0,
        "synthetic_tp1": 105.0, "tp2_price": 110.0,
        "roe_pct": 0.0, "adx_live": 20.0,
        "native_sl_verified": True, "native_sl_verified_at": now,
        "native_sl_status": "VERIFIED", "execution_unresolved": False,
        "close_reconciliation_required": False, "pending_close_order_id": None,
        "pending_close_client_order_id": None,
    })


def test_recovery_backoff_is_exponential_jittered_and_capped(monkeypatch):
    monkeypatch.setattr(ggpbot, "_RECOVERY_RETRY_INTERVAL", 10.0)
    monkeypatch.setattr(ggpbot, "_RECOVERY_RETRY_MAX_INTERVAL", 30.0)
    monkeypatch.setattr(ggpbot.random, "uniform", lambda low, high: high)
    delays = [ggpbot._recovery_next_delay(attempt) for attempt in (1, 2, 3, 4)]
    assert delays == [12.0, 24.0, 30.0, 30.0]


def test_transient_exchange_read_hold_keeps_recently_verified_protection(monkeypatch):
    _fresh_state()
    _complete_recovery_state()
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", None)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)
    assert ggpbot._recovery_hold("exchange_position_not_confirmed_for_recovery",
                                 symbol="BTC/USDT:USDT") is False
    assert ggpbot.STATE["native_sl_verified"] is True
    assert ggpbot.STATE["recovery_protection_status"] == "VERIFIED_CACHED"
    assert ggpbot._recovery_manager_may_run() is True


def test_existing_live_manager_continues_when_recovery_is_transient_but_protected(monkeypatch):
    _fresh_state()
    _complete_recovery_state()
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    seen = []
    monkeypatch.setattr(ggpbot._live_manager, "_apply_management",
                        lambda symbol, now: seen.append((symbol, now)))
    monkeypatch.setattr(ggpbot._live_manager, "_log_live_status", lambda: None)
    ggpbot._live_manager.last_management_ts = 0.0
    ggpbot._live_manager.last_position_sync_ts = time.time()
    ggpbot._live_manager.lifecycle_state = ggpbot.TradeLifecycleState.ERROR_DEGRADED
    ggpbot._live_manager.manage_live_trade()
    assert len(seen) == 1
    assert seen[0][0] == "BTC/USDT:USDT"
    assert ggpbot._live_manager.lifecycle_state == ggpbot.TradeLifecycleState.LIVE


def test_recovery_unknown_position_never_submits_emergency_close(monkeypatch):
    _fresh_state()
    ggpbot.STATE.update({"open": True, "native_sl_verified": False,
                        "recovery_started_at": time.time() - 500,
                        "recovery_deadline_at": time.time() - 1})
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state", lambda symbol: ("UNKNOWN", None))
    monkeypatch.setattr(ggpbot, "safe_close_position",
                        lambda *args, **kwargs: pytest.fail("UNKNOWN must not issue a close"))
    assert ggpbot._maybe_emergency_close_unprotected("BTC/USDT:USDT", _long_position()) is False
    assert ggpbot.STATE["recovery_status"] == "EXCHANGE_STATE_UNKNOWN"


def test_emergency_close_requires_deadline_and_uses_verified_close_path(monkeypatch):
    _fresh_state()
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    ggpbot.STATE.update({"open": True, "native_sl_verified": False,
                        "recovery_started_at": time.time(),
                        "recovery_deadline_at": time.time() + 60,
                        "execution_unresolved": False,
                        "close_reconciliation_required": False})
    monkeypatch.setattr(ggpbot, "safe_close_position",
                        lambda *args, **kwargs: pytest.fail("must wait for deadline"))
    assert ggpbot._maybe_emergency_close_unprotected("BTC/USDT:USDT", _long_position()) is False

    ggpbot.STATE["recovery_deadline_at"] = time.time() - 1
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state",
                        lambda symbol: ("OPEN", _long_position()))
    close_calls = []
    def verified_close(symbol, *, close_reason):
        close_calls.append((symbol, close_reason))
        ggpbot.STATE["close_verified"] = True
        return True
    monkeypatch.setattr(ggpbot, "safe_close_position", verified_close)
    monkeypatch.setattr(ggpbot, "record_trade_management_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "finalize_trade_with_reality",
                        lambda *args, **kwargs: ggpbot.STATE.update({"open": False}))
    assert ggpbot._maybe_emergency_close_unprotected("BTC/USDT:USDT", _long_position()) is True
    assert close_calls == [("BTC/USDT:USDT", "RECOVERY_UNPROTECTED_TIMEOUT")]


def test_unresolved_previous_close_blocks_recovery_emergency_resubmission(monkeypatch):
    _fresh_state()
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    ggpbot.STATE.update({"open": True, "native_sl_verified": False,
                        "recovery_started_at": time.time() - 500,
                        "recovery_deadline_at": time.time() - 1,
                        "execution_unresolved": True,
                        "close_reconciliation_required": True,
                        "pending_close_client_order_id": "GGP-C-UNKNOWN-1"})
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state",
                        lambda symbol: pytest.fail("must reconcile persisted order first"))
    monkeypatch.setattr(ggpbot, "safe_close_position",
                        lambda *args, **kwargs: pytest.fail("must not submit a duplicate close"))
    assert ggpbot._maybe_emergency_close_unprotected("BTC/USDT:USDT", _long_position()) is False


def test_recovery_retry_waits_until_scheduled_time(monkeypatch):
    _fresh_state()
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", None)
    monkeypatch.setattr(ggpbot, "time", SimpleNamespace(time=lambda: 1000.0))
    monkeypatch.setattr(ggpbot, "_recovery_next_delay", lambda attempt: 40.0)
    calls = []
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state",
                        lambda symbol: (calls.append(symbol) or "UNKNOWN", None))
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)
    assert ggpbot._attempt_runtime_trade_recovery("BTC/USDT:USDT", force=True) is False
    assert ggpbot.STATE["recovery_next_attempt_ts"] == 1040.0
    assert ggpbot._attempt_runtime_trade_recovery("BTC/USDT:USDT") is False
    assert calls == ["BTC/USDT:USDT"]


def _prepare_expired_unprotected_exception_case(monkeypatch):
    _fresh_state()
    now = time.time()
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)
    ggpbot.STATE.update({
        "open": True, "current_symbol": "BTC/USDT:USDT", "side": "BUY",
        "entry": 100.0, "qty": 2.0, "remaining_qty": 2.0,
        "exchange_qty": 2.0, "native_sl_verified": False,
        "recovery_started_at": now - 300.0, "recovery_deadline_at": now - 1.0,
        "recovery_attempt_count": 0, "recovery_next_attempt_ts": 0.0,
        "execution_unresolved": False, "close_reconciliation_required": False,
        "pending_close_order_id": None, "pending_close_client_order_id": None,
        "trade_id": None,
    })


def _stub_emergency_close_success(monkeypatch):
    calls = []
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state",
                        lambda symbol: ("OPEN", _long_position()))
    def close(symbol, *, close_reason):
        calls.append((symbol, close_reason))
        ggpbot.STATE["close_verified"] = True
        return True
    monkeypatch.setattr(ggpbot, "safe_close_position", close)
    monkeypatch.setattr(ggpbot, "record_trade_management_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "finalize_trade_with_reality",
                        lambda *args, **kwargs: ggpbot.STATE.update({"open": False}))
    return calls


def test_runtime_recovery_journal_exception_reaches_verified_emergency_close(monkeypatch):
    class BrokenJournal:
        def open_trades(self):
            raise RuntimeError("journal read unavailable")

    _prepare_expired_unprotected_exception_case(monkeypatch)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", BrokenJournal())
    closes = _stub_emergency_close_success(monkeypatch)
    assert ggpbot._attempt_runtime_trade_recovery(
        "BTC/USDT:USDT", position=_long_position(), force=True) is False
    assert closes == [("BTC/USDT:USDT", "RECOVERY_UNPROTECTED_TIMEOUT")]


def test_runtime_recovery_rebuild_exception_reaches_verified_emergency_close(monkeypatch):
    class JournalWithOpenRow:
        def open_trades(self):
            return [{"trade_id": "RECOVERY-ROW-1", "symbol": "BTC/USDT:USDT", "side": "BUY"}]

    _prepare_expired_unprotected_exception_case(monkeypatch)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", JournalWithOpenRow())
    monkeypatch.setattr(ggpbot, "_restore_trade_from_journal",
                        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("rebuild failed")))
    closes = _stub_emergency_close_success(monkeypatch)
    assert ggpbot._attempt_runtime_trade_recovery(
        "BTC/USDT:USDT", position=_long_position(), force=True) is False
    assert closes == [("BTC/USDT:USDT", "RECOVERY_UNPROTECTED_TIMEOUT")]


def test_runtime_recovery_unknown_during_recovery_never_closes(monkeypatch):
    class JournalMustNotBeRead:
        def open_trades(self):
            pytest.fail("UNKNOWN must not be treated as an OPEN recovery snapshot")

    _prepare_expired_unprotected_exception_case(monkeypatch)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", JournalMustNotBeRead())
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state", lambda symbol: ("UNKNOWN", None))
    monkeypatch.setattr(ggpbot, "safe_close_position",
                        lambda *args, **kwargs: pytest.fail("UNKNOWN must not submit a close"))
    assert ggpbot._attempt_runtime_trade_recovery("BTC/USDT:USDT", force=True) is False
    assert ggpbot.STATE["open"] is True
    assert ggpbot.STATE["recovery_status"] == "RECOVERY_HOLD"


def test_runtime_recovery_exception_does_not_close_with_unresolved_close_intent(monkeypatch):
    class BrokenJournal:
        def open_trades(self):
            raise RuntimeError("journal read unavailable")

    _prepare_expired_unprotected_exception_case(monkeypatch)
    ggpbot.STATE.update({"execution_unresolved": True, "close_reconciliation_required": True,
                        "pending_close_client_order_id": "GGP-C-UNRESOLVED-1"})
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", BrokenJournal())
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state",
                        lambda symbol: pytest.fail("pending close must resolve before another read/close"))
    monkeypatch.setattr(ggpbot, "safe_close_position",
                        lambda *args, **kwargs: pytest.fail("must not duplicate an unresolved close"))
    assert ggpbot._attempt_runtime_trade_recovery(
        "BTC/USDT:USDT", position=_long_position(), force=True) is False
    assert ggpbot.STATE["execution_unresolved"] is True


def test_runtime_recovery_exception_does_not_close_with_recent_verified_protection(monkeypatch):
    class BrokenJournal:
        def open_trades(self):
            raise RuntimeError("journal read unavailable")

    _prepare_expired_unprotected_exception_case(monkeypatch)
    now = time.time()
    ggpbot.STATE.update({"native_sl_verified": True, "native_sl_verified_at": now,
                        "native_sl_status": "VERIFIED", "native_sl_order_id": "SL-1",
                        "native_sl_original_price": 95.0, "trade_id": None})
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", BrokenJournal())
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state",
                        lambda symbol: pytest.fail("confirmed recent protection must not trigger emergency close"))
    monkeypatch.setattr(ggpbot, "safe_close_position",
                        lambda *args, **kwargs: pytest.fail("recently verified stop must prevent emergency close"))
    assert ggpbot._attempt_runtime_trade_recovery(
        "BTC/USDT:USDT", position=_long_position(), force=True) is False
    assert ggpbot.STATE["native_sl_verified"] is True
    assert ggpbot.STATE["recovery_protection_status"] == "VERIFIED_CACHED"
