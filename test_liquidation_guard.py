"""Unit tests for the post-fill liquidation/stop safety guard."""
import math

import pytest

from liquidation_guard import liquidation_stop_is_safe


@pytest.mark.parametrize(
    "side, liquidation, stop, expected, reason",
    [
        ("BUY", 90.0, 95.0, True, "LONG_STOP_ABOVE_LIQUIDATION"),
        ("BUY", 95.0, 95.0, False, "LONG_LIQUIDATION_AT_OR_ABOVE_STOP"),
        ("BUY", 100.0, 95.0, False, "LONG_LIQUIDATION_AT_OR_ABOVE_STOP"),
        ("SELL", 110.0, 105.0, True, "SHORT_STOP_BELOW_LIQUIDATION"),
        ("SELL", 105.0, 105.0, False, "SHORT_LIQUIDATION_AT_OR_BELOW_STOP"),
        ("SELL", 100.0, 105.0, False, "SHORT_LIQUIDATION_AT_OR_BELOW_STOP"),
    ],
)
def test_directional_liquidation_ordering(side, liquidation, stop, expected, reason):
    assert liquidation_stop_is_safe(
        side=side, liquidation_price=liquidation, stop_price=stop
    ) == (expected, reason)


@pytest.mark.parametrize(
    "side, liquidation, stop",
    [
        ("BUY", 0, 95),
        ("SELL", 110, 0),
        ("BUY", float("nan"), 95),
        ("SELL", 110, float("inf")),
        ("UNKNOWN", 90, 95),
        ("", 90, 95),
    ],
)
def test_invalid_or_unknown_inputs_fail_closed(side, liquidation, stop):
    safe, reason = liquidation_stop_is_safe(
        side=side, liquidation_price=liquidation, stop_price=stop
    )
    assert safe is False
    assert reason in {"INVALID_SIDE", "INVALID_PRICE"}
