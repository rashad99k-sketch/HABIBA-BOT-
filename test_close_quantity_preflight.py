"""Focused regression tests for safe BingX close-quantity preflight."""
import pytest
import ggpbot


class _MarketExchange:
    # DECIMAL_PLACES fixture; dedicated BingX tests below use TICK_SIZE.
    precisionMode = 2

    def __init__(self, *, minimum=0.1, min_cost=0.0, contract_size=1.0, precision_step=0.1):
        self.minimum = minimum
        self.min_cost = min_cost
        self.contract_size = contract_size
        self.precision_step = precision_step
        self.precision = {"amount": 1}
        self._markets = {}

    def market(self, symbol):
        # CCXT returns a stable loaded-market record. Tests must mutate the same
        # metadata object that the preflight subsequently reads.
        if symbol not in self._markets:
            market = {
                "contract": True,
                "swap": True,
                "info": {},
                "precision": dict(self.precision),
                "limits": {"amount": {"min": self.minimum}, "cost": {"min": self.min_cost}},
            }
            if self.contract_size is not None:
                market["contractSize"] = self.contract_size
            self._markets[symbol] = market
        return self._markets[symbol]

    def amount_to_precision(self, symbol, amount):
        import math
        return f"{math.floor((float(amount) + 1e-12) / self.precision_step) * self.precision_step:.12g}"


def test_close_preflight_floors_precision_without_rounding_up(monkeypatch):
    monkeypatch.setattr(ggpbot, "ex", _MarketExchange())
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.26)
    assert error is None
    assert normalized == pytest.approx(0.2)
    assert normalized <= 0.26


def test_close_preflight_blocks_quantity_below_exchange_minimum(monkeypatch):
    monkeypatch.setattr(ggpbot, "ex", _MarketExchange(minimum=0.1))
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.09)
    assert normalized is None
    assert "below exchange minimum" in error


def test_close_preflight_blocks_full_close_that_would_leave_dust(monkeypatch):
    monkeypatch.setattr(ggpbot, "ex", _MarketExchange())
    normalized, error = ggpbot._close_quantity_preflight(
        "LTC/USDT:USDT", 0.26, full_close=True
    )
    assert normalized is None
    assert "leaving dust" in error


def test_close_preflight_does_not_apply_opening_minimum_notional_to_reduce_close(monkeypatch):
    # Cost limits may describe opening orders; they must not strand an existing
    # position by blocking a reduce-only close without endpoint-specific proof.
    exchange = _MarketExchange(min_cost=10.0, contract_size=None)
    monkeypatch.setattr(ggpbot, "ex", exchange)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.4)
    assert error is None
    assert normalized == pytest.approx(0.4)


def test_close_preflight_reads_bingx_native_minimum_quantity(monkeypatch):
    exchange = _MarketExchange(minimum=0.0)
    market = exchange.market("LTC/USDT:USDT")
    market["info"]["tradeMinQuantity"] = "0.3"
    monkeypatch.setattr(ggpbot, "ex", exchange)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.2)
    assert normalized is None
    assert "below exchange minimum" in error


def test_close_preflight_ignores_bingx_opening_minimum_notional_for_reduce_close(monkeypatch):
    exchange = _MarketExchange(min_cost=0.0)
    market = exchange.market("LTC/USDT:USDT")
    market["info"]["tradeMinUSDT"] = "20"
    monkeypatch.setattr(ggpbot, "ex", exchange)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.4)
    assert error is None
    assert normalized == pytest.approx(0.4)


def test_close_preflight_floors_ccxt_round_up_using_decimal_places(monkeypatch):
    exchange = _MarketExchange(minimum=0.01, precision_step=0.1)
    exchange.amount_to_precision = lambda symbol, amount: "0.3"
    monkeypatch.setattr(ggpbot, "ex", exchange)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.26)
    assert error is None
    assert normalized == pytest.approx(0.2)


def test_close_preflight_does_not_require_contract_size_for_reduce_close(monkeypatch):
    exchange = _MarketExchange(min_cost=10.0, contract_size=None)
    monkeypatch.setattr(ggpbot, "ex", exchange)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.4)
    assert error is None
    assert normalized == pytest.approx(0.4)


def test_local_preflight_rejection_does_not_release_global_entry_block(monkeypatch):
    monkeypatch.setattr(ggpbot, "ex", _MarketExchange(minimum=0.1))
    original = ggpbot.RECOVERY_BLOCK_ENTRIES
    try:
        ggpbot.RECOVERY_BLOCK_ENTRIES = True
        normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.09)
        assert normalized is None
        assert error
        assert ggpbot.RECOVERY_BLOCK_ENTRIES is True
    finally:
        ggpbot.RECOVERY_BLOCK_ENTRIES = original



def test_bingx_tick_size_metadata_floors_upward_ccxt_formatting(monkeypatch):
    exchange = _MarketExchange(minimum=0.01, precision_step=0.1)
    exchange.precisionMode = ggpbot.ccxt.TICK_SIZE
    exchange.precision = {"amount": 0.1}
    exchange.market("LTC/USDT:USDT")
    exchange.amount_to_precision = lambda symbol, amount: "0.3"
    monkeypatch.setattr(ggpbot, "ex", exchange)

    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.26)

    assert error is None
    assert normalized == pytest.approx(0.2)
    assert normalized <= 0.26


class _AmbiguousCloseExchange(_MarketExchange):
    def __init__(self, error):
        super().__init__(minimum=0.01, precision_step=0.1)
        self.error = error
        self.order_calls = 0

    def create_order(self, symbol, order_type, side, amount, params=None):
        self.order_calls += 1
        raise self.error


def _prepare_live_close_test(monkeypatch, exchange, position_quantities):
    from types import SimpleNamespace

    state = {
        "open": True,
        "side": "BUY",
        "current_symbol": "LTC/USDT:USDT",
        "remaining_qty": 1.0,
        "trade_id": "CLOSE-TEST",
        "execution_unresolved": False,
        "close_reconciliation_required": False,
    }
    trade_state = {"qty": 1.0}
    memory = {}
    observations = iter(position_quantities)
    fetch_calls = {"count": 0}

    def fetch_position(symbol):
        fetch_calls["count"] += 1
        quantity = next(observations)
        if isinstance(quantity, Exception):
            raise quantity
        if quantity <= 0:
            return "FLAT", None
        return "OPEN", {"contracts": quantity}

    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "RECOVERY_BLOCK_ENTRIES", False)
    monkeypatch.setattr(ggpbot, "ex", exchange)
    monkeypatch.setattr(ggpbot, "STATE", state)
    monkeypatch.setattr(ggpbot, "TRADE_STATE", trade_state)
    monkeypatch.setattr(ggpbot, "MEMORY", memory)
    monkeypatch.setattr(ggpbot, "fetch_position_tri_state", fetch_position)
    monkeypatch.setattr(ggpbot, "_position_contracts", lambda position: position["contracts"])
    monkeypatch.setattr(
        ggpbot, "BingXPositionModeAdapter",
        lambda _exchange: SimpleNamespace(
            read=lambda _symbol: SimpleNamespace(
                mode=ggpbot.PositionMode.ONE_WAY,
                reason="test",
                symbol=_symbol,
                raw={"positionMode": "ONE_WAY"},
            )
        ),
    )
    monkeypatch.setattr(ggpbot, "build_position_order_params", lambda *args, **kwargs: {})
    monkeypatch.setattr(ggpbot, "_persist_trade_journal_snapshot", lambda **kwargs: None)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)
    return state, fetch_calls


def test_ambiguous_close_ack_reconciles_once_and_never_resubmits_market(monkeypatch):
    exchange = _AmbiguousCloseExchange(TimeoutError("simulated lost acknowledgement"))
    state, fetch_calls = _prepare_live_close_test(monkeypatch, exchange, [1.0, 1.0])

    first = ggpbot._verified_market_reduce("LTC/USDT:USDT")
    second = ggpbot._verified_market_reduce("LTC/USDT:USDT")

    assert first is False
    assert second is False
    assert exchange.order_calls == 1
    assert fetch_calls["count"] == 2  # initial snapshot + one post-error reconciliation
    assert state["execution_unresolved"] is True
    assert state["close_reconciliation_required"] is True
    assert state["last_close_rejection_kind"] == "AMBIGUOUS_SUBMISSION"
    assert state["last_close_reconciliation_status"] == "OPEN"
    assert state["last_close_reconciliation_qty"] == pytest.approx(1.0)


def test_invalid_order_with_changed_position_stays_unresolved_and_is_not_retried(monkeypatch):
    exchange = _AmbiguousCloseExchange(ggpbot.ccxt.InvalidOrder("exchange rejected close"))
    state, fetch_calls = _prepare_live_close_test(monkeypatch, exchange, [1.0, 0.7])

    result = ggpbot._verified_market_reduce("LTC/USDT:USDT")

    assert result is False
    assert exchange.order_calls == 1
    assert fetch_calls["count"] == 2
    assert state["execution_unresolved"] is True
    assert state["close_reconciliation_required"] is True
    assert state.get("last_close_rejection_kind") != "EXCHANGE_REJECTED"


def test_invalid_order_with_unchanged_position_is_confirmed_rejection(monkeypatch):
    exchange = _AmbiguousCloseExchange(ggpbot.ccxt.InvalidOrder("invalid quantity"))
    state, fetch_calls = _prepare_live_close_test(monkeypatch, exchange, [1.0, 1.0])

    result = ggpbot._verified_market_reduce("LTC/USDT:USDT")

    assert result is False
    assert exchange.order_calls == 1
    assert fetch_calls["count"] == 2
    assert state["execution_unresolved"] is False
    assert state["close_reconciliation_required"] is False
    assert state["last_close_rejection_kind"] == "EXCHANGE_REJECTED"
    assert state["remaining_qty"] == pytest.approx(1.0)



class _ReportedFillExchange(_MarketExchange):
    def __init__(self, reported_filled):
        super().__init__(minimum=0.01, precision_step=0.1)
        self.reported_filled = reported_filled
        self.order_calls = 0

    def create_order(self, symbol, order_type, side, amount, params=None):
        self.order_calls += 1
        return {
            "id": "BINGX-CLOSE-ORDER-1",
            "status": "closed",
            "filled": self.reported_filled,
            "info": {"executedQty": str(self.reported_filled)},
        }

    def fetch_order(self, order_id, symbol):
        return {
            "id": order_id,
            "status": "closed",
            "filled": self.reported_filled,
            "info": {"executedQty": str(self.reported_filled)},
        }


def test_partial_close_is_verified_only_when_order_fill_matches_position_delta(monkeypatch):
    exchange = _ReportedFillExchange(0.4)
    state, fetch_calls = _prepare_live_close_test(monkeypatch, exchange, [1.0, 0.6])

    result = ggpbot._verified_market_reduce(
        "LTC/USDT:USDT", qty=0.4, close_reason="TP1"
    )

    assert result is True
    assert exchange.order_calls == 1
    assert fetch_calls["count"] == 2
    assert state["last_close_filled_qty"] == pytest.approx(0.4)
    assert state["remaining_qty"] == pytest.approx(0.6)
    assert state["last_close_verified"] is True
    assert state["execution_unresolved"] is False


def test_partial_close_fill_mismatch_keeps_reconciliation_gate_closed(monkeypatch):
    exchange = _ReportedFillExchange(0.3)
    state, fetch_calls = _prepare_live_close_test(monkeypatch, exchange, [1.0, 0.6])

    result = ggpbot._verified_market_reduce(
        "LTC/USDT:USDT", qty=0.4, close_reason="TP1"
    )

    assert result is False
    assert exchange.order_calls == 1
    assert fetch_calls["count"] == 2
    assert state["execution_unresolved"] is True
    assert state["close_reconciliation_required"] is True
    assert state.get("last_close_verified") is not True



def test_invalid_order_reconciliation_failure_keeps_recovery_gate_closed(monkeypatch):
    exchange = _AmbiguousCloseExchange(ggpbot.ccxt.InvalidOrder("exchange rejected close"))
    state, fetch_calls = _prepare_live_close_test(
        monkeypatch, exchange, [1.0, RuntimeError("position endpoint unavailable")]
    )

    result = ggpbot._verified_market_reduce("LTC/USDT:USDT")

    assert result is False
    assert exchange.order_calls == 1
    assert fetch_calls["count"] == 2
    assert state["execution_unresolved"] is True
    assert state["close_reconciliation_required"] is True
    assert ggpbot.RECOVERY_BLOCK_ENTRIES is True
