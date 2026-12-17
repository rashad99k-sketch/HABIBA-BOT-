import pytest

from ggp_liquidation_guard import liquidation_precedes_stop


@pytest.mark.parametrize(
    "side,entry,liquidation,stop,expected",
    [
        ("BUY", 100.0, 95.0, 90.0, True),
        ("BUY", 100.0, 90.0, 95.0, False),
        ("SELL", 100.0, 105.0, 110.0, True),
        ("SELL", 100.0, 110.0, 105.0, False),
        ("BUY", 100.0, 100.0, 90.0, False),
        ("SELL", 100.0, 100.0, 110.0, False),
        ("BUY", 100.0, 105.0, 90.0, False),
        ("SELL", 100.0, 95.0, 110.0, False),
        ("UNKNOWN", 100.0, 95.0, 90.0, False),
    ],
)
def test_liquidation_precedes_stop_geometry(side, entry, liquidation, stop, expected):
    assert liquidation_precedes_stop(side, entry, liquidation, stop) is expected


@pytest.mark.parametrize(
    "side,entry,liquidation,stop",
    [
        ("BUY", 0, 95, 90),
        ("BUY", 100, float("nan"), 90),
        ("SELL", 100, 105, float("inf")),
        ("SELL", None, 105, 110),
    ],
)
def test_invalid_prices_never_trigger_liquidation_exit(side, entry, liquidation, stop):
    assert liquidation_precedes_stop(side, entry, liquidation, stop) is False
