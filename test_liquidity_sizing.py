"""Unit tests for adaptive liquidity-aware order sizing."""
import pytest

from liquidity_sizing import assess_orderbook_capacity


BIDS = [[99.95, 100.0], [99.90, 100.0]]
ASKS = [[100.05, 100.0], [100.10, 100.0]]


def assess(**overrides):
    args = dict(
        side="BUY", bids=BIDS, asks=ASKS, requested_quantity=100.0,
        reference_price=100.0, contract_size=1.0, spread_limit_pct=0.20,
        minimum_quantity=1.0, depth_reserve_multiplier=1.25,
        slippage_limit_multiplier=1.5,
    )
    args.update(overrides)
    return assess_orderbook_capacity(**args)


def test_full_size_passes_when_depth_and_slippage_support_it():
    result = assess(requested_quantity=50.0)
    assert result.accepted is True
    assert result.quantity == pytest.approx(50.0)
    assert result.reason == "FULL_SIZE_SUPPORTED"


def test_thin_book_resizes_quantity_instead_of_rejecting_valid_candidate():
    result = assess(requested_quantity=1000.0)
    assert result.accepted is True
    assert 0 < result.quantity < 1000.0
    assert result.quantity <= result.depth_capacity
    assert result.reason == "RESIZED_TO_LIQUIDITY"


def test_sell_uses_bid_side_depth():
    result = assess(side="SELL", requested_quantity=1000.0)
    assert result.accepted is True
    assert result.quantity > 0
    assert result.quantity <= result.depth_capacity


def test_spread_above_limit_is_not_fixed_by_shrinking_quantity():
    result = assess(
        bids=[[99.0, 1000.0]], asks=[[101.0, 1000.0]],
        requested_quantity=1.0, spread_limit_pct=0.20,
    )
    assert result.accepted is False
    assert result.reason == "SPREAD_ABOVE_LIMIT"


def test_missing_or_invalid_book_fails_closed():
    missing = assess(bids=[], asks=[])
    invalid = assess(bids=[[100.0, 10.0]], asks=[[99.0, 10.0]])
    assert missing.accepted is False
    assert missing.reason == "ORDER_BOOK_MISSING"
    assert invalid.accepted is False
    assert invalid.reason == "ORDER_BOOK_INVALID"


def test_resized_quantity_below_exchange_minimum_is_rejected():
    result = assess(
        bids=[[99.95, 0.5]], asks=[[100.05, 0.5]],
        requested_quantity=100.0, minimum_quantity=1.0,
    )
    assert result.accepted is False
    assert result.reason == "BELOW_EXCHANGE_MINIMUM"


def test_slippage_bound_limits_quantity_even_when_total_depth_is_large():
    result = assess(
        bids=[[99.99, 1000.0]],
        asks=[[100.01, 1.0], [100.50, 1000.0]],
        requested_quantity=500.0,
        spread_limit_pct=0.05,
        slippage_limit_multiplier=1.0,
    )
    assert result.accepted is True
    assert result.quantity < 500.0
    assert result.slippage_pct <= 0.05 + 1e-9


@pytest.mark.parametrize("side", ["UNKNOWN", "", None])
def test_invalid_side_fails_closed(side):
    result = assess(side=side)
    assert result.accepted is False
    assert result.reason == "INVALID_SIDE"
