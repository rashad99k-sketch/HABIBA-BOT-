import numpy as np
import pandas as pd
import pytest

import institutional_momentum_gate as gate


def _frame():
    close = np.linspace(100.0, 130.0, 180) + 2.0 * np.sin(np.arange(180) / 3.0)
    prior = np.r_[close[0], close[:-1]]
    return pd.DataFrame({
        "timestamp": np.arange(len(close), dtype=np.int64) * 60_000,
        "open": prior,
        "high": np.maximum(close, prior) + 0.5,
        "low": np.minimum(close, prior) - 0.5,
        "close": close,
        "volume": 1000.0,
    })


def _snapshot(**overrides):
    result = {
        "valid": True, "macd_hist": 0.8, "macd_hist_previous": 0.4, "tsi": 24.0,
        "tsi_previous": 22.0, "tsi_signal": 20.0,
    }
    result.update(overrides)
    return result


@pytest.mark.parametrize("side,sign", [("BUY", 1.0), ("SELL", -1.0)])
def test_expanding_macd_and_improving_tsi_authorize_early_momentum(monkeypatch, side, sign):
    monkeypatch.setattr(gate, "macd_tsi_snapshot", lambda *a, **k: _snapshot(
        macd_hist=0.8 * sign, macd_hist_previous=0.4 * sign, tsi=24.0 * sign,
        tsi_previous=22.0 * sign, tsi_signal=20.0 * sign,
    ))
    result = gate.evaluate_institutional_momentum_gate(_frame(), side, "LIQUIDITY_SWEEP_REVERSAL")
    assert result["valid"] and result["allowed"]
    assert result["macd_expanding"]
    assert result["tsi_supporting"]
    assert result["momentum_grade"] == "STRONG"


def test_tsi_does_not_need_to_cross_on_the_same_candle(monkeypatch):
    monkeypatch.setattr(gate, "macd_tsi_snapshot", lambda *a, **k: _snapshot(
        tsi=18.0, tsi_previous=16.0, tsi_signal=20.0,
    ))
    result = gate.evaluate_institutional_momentum_gate(_frame(), "BUY", "TREND_CONTINUATION_RETEST")
    assert result["allowed"]
    assert result["tsi_rising"]
    assert not result["tsi_above_signal"]
    assert result["momentum_grade"] == "EARLY"


def test_opposing_tsi_and_nonexpanding_macd_wait(monkeypatch):
    monkeypatch.setattr(gate, "macd_tsi_snapshot", lambda *a, **k: _snapshot(
        macd_hist=0.8, macd_hist_previous=0.4, tsi=10.0, tsi_previous=14.0,
    ))
    result = gate.evaluate_institutional_momentum_gate(_frame(), "BUY", "EXHAUSTION_REVERSAL")
    assert not result["allowed"]
    assert result["reason"] == "TSI_MOMENTUM_OPPOSING_OR_NOT_IMPROVING"


def test_macd_histogram_must_be_on_trade_side_and_expanding(monkeypatch):
    monkeypatch.setattr(gate, "macd_tsi_snapshot", lambda *a, **k: _snapshot(macd_hist=-0.8, macd_hist_previous=-0.4))
    result = gate.evaluate_institutional_momentum_gate(_frame(), "BUY", "ACCEPTANCE_CONTINUATION")
    assert not result["allowed"]
    assert result["reason"] == "MACD_HISTOGRAM_NOT_EXPANDING_IN_TRADE_DIRECTION"


def test_missing_frame_or_insufficient_history_fails_safely():
    assert not gate.evaluate_institutional_momentum_gate(None, "BUY", "LIQUIDITY_SWEEP_REVERSAL")["allowed"]
    assert not gate.evaluate_institutional_momentum_gate(_frame().iloc[:20], "BUY", "LIQUIDITY_SWEEP_REVERSAL")["allowed"]
