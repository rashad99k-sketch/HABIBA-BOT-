import pytest

from ggp_adx_trade_monitor import evaluate_adx_trade_monitor


@pytest.mark.parametrize(
    ("side", "plus", "minus"),
    [("BUY", 28.0, 16.0), ("SELL", 16.0, 28.0)],
)
def test_rising_adx_with_side_aligned_di_is_strengthening(side, plus, minus):
    result = evaluate_adx_trade_monitor(side, 27.0, 1.2, plus, minus)
    assert result["status"] == "ADX_STRENGTHENING_WITH_TRADE"
    assert result["directional_alignment"] == "WITH_TRADE"
    assert result["exit_authority"] is False


@pytest.mark.parametrize(
    ("side", "plus", "minus"),
    [("BUY", 15.0, 29.0), ("SELL", 29.0, 15.0)],
)
def test_rising_adx_with_opposing_di_is_warning_not_exit(side, plus, minus):
    result = evaluate_adx_trade_monitor(side, 31.0, 0.8, plus, minus)
    assert result["status"] == "OPPOSING_DI_PRESSURE_STRENGTHENING"
    assert result["directional_alignment"] == "AGAINST_TRADE"
    assert result["exit_authority"] is False


def test_aligned_di_with_falling_adx_reports_weakening():
    result = evaluate_adx_trade_monitor("BUY", 24.0, -0.7, 25.0, 18.0)
    assert result["status"] == "DI_ALIGNED_ADX_WEAKENING"


def test_baseline_deltas_are_reported():
    result = evaluate_adx_trade_monitor(
        "SELL", 26.0, 0.5, 14.0, 27.0,
        {"adx": 22.0, "di_plus": 18.0, "di_minus": 20.0},
    )
    assert result["adx_delta_from_baseline"] == 4.0
    assert result["di_plus_delta_from_baseline"] == -4.0
    assert result["di_minus_delta_from_baseline"] == 7.0
    assert result["baseline_available"] is True


def test_missing_or_invalid_data_fails_closed_to_unavailable():
    assert evaluate_adx_trade_monitor("BUY", None, 1.0, 25.0, 10.0)["status"] == "UNAVAILABLE"
    assert evaluate_adx_trade_monitor("HOLD", 20.0, 1.0, 25.0, 10.0)["status"] == "UNAVAILABLE"


def test_missing_first_snapshot_does_not_lock_invalid_baseline():
    from ggp_adx_trade_monitor import capture_adx_trade_baseline

    assert capture_adx_trade_baseline(
        "trade-1", None, None, None, None,
        captured_at=1.0, closed_candle_timestamp=10.0,
    ) is None

    baseline = capture_adx_trade_baseline(
        "trade-1", None, 25.0, 18.0, 27.0,
        captured_at=2.0, closed_candle_timestamp=20.0,
    )
    assert baseline == {
        "trade_id": "trade-1", "adx": 25.0, "di_plus": 18.0, "di_minus": 27.0,
        "captured_at": 2.0, "closed_candle_timestamp": 20.0,
    }


def test_valid_baseline_survives_temporary_missing_snapshot_and_resets_per_trade():
    from ggp_adx_trade_monitor import capture_adx_trade_baseline

    baseline = {
        "trade_id": "trade-1", "adx": 25.0, "di_plus": 18.0, "di_minus": 27.0,
        "captured_at": 2.0, "closed_candle_timestamp": 20.0,
    }
    assert capture_adx_trade_baseline(
        "trade-1", baseline, None, None, None,
        captured_at=3.0, closed_candle_timestamp=30.0,
    ) == baseline

    replacement = capture_adx_trade_baseline(
        "trade-2", baseline, 31.0, 12.0, 29.0,
        captured_at=4.0, closed_candle_timestamp=40.0,
    )
    assert replacement["trade_id"] == "trade-2"
    assert replacement["adx"] == 31.0
