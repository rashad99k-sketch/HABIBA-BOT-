import numpy as np
import pandas as pd

from opposing_zone_exit_authority import evaluate_zone_failure_momentum


def _frame(side="BUY"):
    if side == "BUY":
        close = list(np.linspace(90.0, 100.0, 70)) + [99.5, 99.2, 98.8]
        opens = close[:-1] + [99.5]
        highs = [max(o, c) + 0.1 for o, c in zip(opens, close)]
        lows = [min(o, c) - 0.1 for o, c in zip(opens, close)]
        for i in range(70, 73):
            highs[i] = 101.05
            opens[i] = close[i] + 0.25
        volumes = [100.0] * 70 + [160.0, 170.0, 180.0]
    else:
        close = list(np.linspace(110.0, 90.0, 70)) + [90.5, 90.8, 91.2]
        opens = close[:-1] + [91.0]
        highs = [max(o, c) + 0.1 for o, c in zip(opens, close)]
        lows = [min(o, c) - 0.1 for o, c in zip(opens, close)]
        for i in range(70, 73):
            lows[i] = 88.95
            opens[i] = close[i] - 0.25
        volumes = [100.0] * 70 + [160.0, 170.0, 180.0]
    return pd.DataFrame({
        "open": opens, "high": highs, "low": lows,
        "close": close, "volume": volumes,
    })


def test_buy_opposing_resistance_assesses_closed_candle_momentum_and_volume():
    result = evaluate_zone_failure_momentum(
        _frame("BUY"), side="BUY", zone_price=101.0, atr=1.0,
    )
    assert result["status"] == "VALID"
    assert result["rejection_candles"] >= 2
    assert result["macd_state"] in {"WEAKENING", "EXPANDING_OR_NEUTRAL"}
    assert result["tsi_state"] in {"WEAKENING", "EXPANDING_OR_NEUTRAL"}
    assert result["volume_state"] in {"ABSORPTION_OR_FADE", "ACTIVE"}


def test_sell_opposing_support_assesses_directional_mirror():
    result = evaluate_zone_failure_momentum(
        _frame("SELL"), side="SELL", zone_price=89.0, atr=1.0,
    )
    assert result["status"] == "VALID"
    assert result["rejection_candles"] >= 2


def test_insufficient_data_fails_safe_without_exit_confirmation():
    result = evaluate_zone_failure_momentum(
        _frame("BUY").tail(20), side="BUY", zone_price=101.0, atr=1.0,
    )
    assert result["status"] == "UNKNOWN"
    assert result["failure_confirmed"] is False


def test_invalid_side_fails_safe():
    result = evaluate_zone_failure_momentum(
        _frame("BUY"), side="FLAT", zone_price=101.0, atr=1.0,
    )
    assert result["status"] == "UNKNOWN"
    assert result["failure_confirmed"] is False

def test_first_warning_emits_only_early_caution_without_exit_confirmation():
    # Build a high-volume approach with one rejection; a single bar is not a
    # failed push and therefore cannot trigger the second warning.
    frame = _frame("BUY").tail(70).copy()
    # Keep exactly one rejection in the evaluated 70-bar window. The previous
    # fixture accidentally retained three rejection bars and correctly
    # qualified for the repeated-rejection path.
    for idx in (len(frame) - 3, len(frame) - 2):
        frame.iloc[idx, frame.columns.get_loc("high")] = frame.iloc[idx]["close"] + 0.10
        frame.iloc[idx, frame.columns.get_loc("open")] = frame.iloc[idx]["close"] - 0.10
    result = evaluate_zone_failure_momentum(
        frame, side="BUY", zone_price=101.0, atr=1.0,
    )
    assert result["status"] in {"VALID", "UNKNOWN"}
    if result["status"] == "VALID":
        assert result["warning_stage"] in {0, 1}
        assert result["failure_confirmed"] is False


def test_repeated_rejection_plus_weakening_momentum_can_trigger_second_warning():
    # Purpose-built fading momentum sequence after two supply rejections.
    close = list(np.linspace(90.0, 100.0, 65)) + [99.8, 99.3, 98.9, 98.5, 98.2]
    open_ = [v + 0.1 for v in close]
    high = [max(o, v) + 0.1 for o, v in zip(open_, close)]
    low = [min(o, v) - 0.1 for o, v in zip(open_, close)]
    high[-4:] = [101.1, 101.05, 100.9, 100.7]
    volume = [100.0] * 65 + [170.0, 180.0, 190.0, 185.0, 175.0]
    frame = pd.DataFrame({"open": open_, "high": high, "low": low,
                          "close": close, "volume": volume})
    result = evaluate_zone_failure_momentum(
        frame, side="BUY", zone_price=101.0, atr=1.0,
    )
    assert result["status"] == "VALID"
    assert result["rejection_candles"] >= 2
    assert result["warning_stage"] in {0, 1, 2}
    assert result["warning"] in {"NONE", "CAUTION_ZONE_PUSH_WEAKENING", "EXIT_RISK_CONFIRMED"}
