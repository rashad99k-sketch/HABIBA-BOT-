"""Regression tests for the exchange liquidation-vs-stop ordering guard."""
import pytest

import ggpbot


@pytest.mark.parametrize(
    "side, liquidation_price, stop_price, expected",
    [
        ("BUY", 95.0, 90.0, True),   # long liquidation is hit before its lower SL
        ("BUY", 85.0, 90.0, False),  # long SL is hit before liquidation
        ("SELL", 105.0, 110.0, True), # short liquidation is hit before its higher SL
        ("SELL", 115.0, 110.0, False),
        ("BUY", 0.0, 90.0, False),
        ("UNKNOWN", 95.0, 90.0, False),
    ],
)
def test_liquidation_preemption_order(side, liquidation_price, stop_price, expected):
    assert ggpbot.liquidation_price_preempts_stop_loss(
        side, liquidation_price, stop_price
    ) is expected


def test_liquidation_preemption_requires_positive_levels():
    assert not ggpbot.liquidation_price_preempts_stop_loss("BUY", -1, 90)
    assert not ggpbot.liquidation_price_preempts_stop_loss("SELL", 105, 0)
