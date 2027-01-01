import pytest
from types import SimpleNamespace

from liquidation_guard import liquidation_precedes_structural_stop


def snapshot(side, mark, liquidation):
    return SimpleNamespace(side=side, mark_price=mark, liquidation_price=liquidation)


@pytest.mark.parametrize(
    "side,mark,liquidation,stop,expected",
    [
        ("BUY", 100.0, 94.0, 92.0, True),
        ("BUY", 100.0, 90.0, 92.0, False),
        ("SELL", 100.0, 106.0, 108.0, True),
        ("SELL", 100.0, 110.0, 108.0, False),
    ],
)
def test_liquidation_precedes_structural_stop(side, mark, liquidation, stop, expected):
    assert liquidation_precedes_structural_stop(snapshot(side, mark, liquidation), stop) is expected


@pytest.mark.parametrize(
    "side,mark,liquidation,stop",
    [
        ("BUY", 100.0, 0.0, 92.0),
        ("BUY", 100.0, 102.0, 92.0),
        ("SELL", 100.0, 0.0, 108.0),
        ("SELL", 100.0, 98.0, 108.0),
        ("BUY", 100.0, 90.0, 0.0),
    ],
)
def test_invalid_or_inconsistent_geometry_is_unknown(side, mark, liquidation, stop):
    assert liquidation_precedes_structural_stop(snapshot(side, mark, liquidation), stop) is None
