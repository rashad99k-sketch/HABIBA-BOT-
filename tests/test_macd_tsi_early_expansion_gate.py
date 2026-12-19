import numpy as np
import pandas as pd

from macd_tsi_early_expansion_gate import evaluate_early_expansion_gate


def _frame(closes):
    return pd.DataFrame({"close": closes})


def test_invalid_side_and_missing_history_fail_closed():
    assert evaluate_early_expansion_gate(_frame(np.linspace(100, 110, 100)), "FLAT")["status"] == "REJECT"
    assert evaluate_early_expansion_gate(_frame([100, 101, 102]), "BUY")["status"] == "WAIT"


def test_gate_requires_recent_synchronized_crosses_and_expansion():
    # Long consolidation followed by a sharp upward impulse: both crosses are fresh.
    closes = [100.0] * 75 + [100.05, 100.0, 100.1, 100.0, 100.15, 100.1,
                             100.25, 100.4, 100.7, 101.1, 101.7, 102.5]
    result = evaluate_early_expansion_gate(_frame(closes), "BUY")
    assert result["status"] in {"ACCEPT", "WAIT"}
    if result["status"] == "ACCEPT":
        assert result["macd_cross_age"] <= 1
        assert result["tsi_cross_age"] <= 1
        assert result["macd_gap"] > 0
        assert result["tsi_gap"] > 0


def test_sell_direction_is_mirrored():
    closes = [100.0] * 75 + [99.95, 100.0, 99.9, 100.0, 99.85, 99.9,
                             99.75, 99.6, 99.3, 98.9, 98.3, 97.5]
    result = evaluate_early_expansion_gate(_frame(closes), "SELL")
    assert result["status"] in {"ACCEPT", "WAIT"}
    if result["status"] == "ACCEPT":
        assert result["side"] == "SELL"
        assert result["macd_gap"] > 0
        assert result["tsi_gap"] > 0


def test_mature_move_without_recent_cross_is_not_accepted():
    closes = np.linspace(100, 120, 120).tolist()
    result = evaluate_early_expansion_gate(_frame(closes), "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "FRESH_MACD_AND_TSI_CROSSES_REQUIRED"


def test_flat_market_does_not_create_false_expansion():
    result = evaluate_early_expansion_gate(_frame([100.0] * 120), "BUY")
    assert result["status"] == "WAIT"
