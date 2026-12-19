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


def test_close_preflight_validates_minimum_notional_using_contract_size(monkeypatch):
    monkeypatch.setattr(ggpbot, "ex", _MarketExchange(min_cost=10.0, contract_size=1.0))
    monkeypatch.setitem(ggpbot.STATE, "mark_price", 30.0)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.4)
    assert normalized == pytest.approx(0.4)
    assert error is None


def test_close_preflight_fails_closed_when_contract_size_is_missing(monkeypatch):
    monkeypatch.setattr(ggpbot, "ex", _MarketExchange(min_cost=10.0, contract_size=None))
    monkeypatch.setitem(ggpbot.STATE, "mark_price", 30.0)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.4)
    assert normalized is None
    assert "contractSize unavailable" in error


def test_close_preflight_reads_bingx_native_minimum_quantity(monkeypatch):
    exchange = _MarketExchange(minimum=0.0)
    market = exchange.market("LTC/USDT:USDT")
    market["info"]["tradeMinQuantity"] = "0.3"
    monkeypatch.setattr(ggpbot, "ex", exchange)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.2)
    assert normalized is None
    assert "below exchange minimum" in error


def test_close_preflight_reads_bingx_native_minimum_notional(monkeypatch):
    exchange = _MarketExchange(min_cost=0.0)
    market = exchange.market("LTC/USDT:USDT")
    market["info"]["tradeMinUSDT"] = "20"
    monkeypatch.setattr(ggpbot, "ex", exchange)
    monkeypatch.setitem(ggpbot.STATE, "mark_price", 30.0)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.4)
    assert normalized is None
    assert "below exchange minimum" in error


def test_close_preflight_floors_ccxt_round_up_using_decimal_places(monkeypatch):
    exchange = _MarketExchange(minimum=0.01, precision_step=0.1)
    exchange.amount_to_precision = lambda symbol, amount: "0.3"
    monkeypatch.setattr(ggpbot, "ex", exchange)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.26)
    assert error is None
    assert normalized == pytest.approx(0.2)


def test_close_preflight_does_not_assume_contract_size_for_contract_market(monkeypatch):
    exchange = _MarketExchange(min_cost=10.0, contract_size=None)
    monkeypatch.setattr(ggpbot, "ex", exchange)
    monkeypatch.setitem(ggpbot.STATE, "mark_price", 30.0)
    normalized, error = ggpbot._close_quantity_preflight("LTC/USDT:USDT", 0.4)
    assert normalized is None
    assert "contractSize unavailable" in error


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
