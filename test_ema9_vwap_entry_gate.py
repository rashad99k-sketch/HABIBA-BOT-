"""Final entry-boundary tests for the EMA9/Session-VWAP retest strategy gate."""
from types import SimpleNamespace

import numpy as np
import pandas as pd

import ggpbot


def _closed_frame():
    n = 100
    close = np.linspace(100.0, 101.0, n)
    return pd.DataFrame({
        "timestamp": 1_800_000_000_000 + np.arange(n) * 900_000,
        "open": close - 0.02,
        "high": close + 0.10,
        "low": close - 0.10,
        "close": close,
        "volume": np.full(n, 1000.0),
    })


class _FakeEngine:
    def __init__(self, *, valid=True, rejection=""):
        self.valid = valid
        self.rejection = rejection
        self.calls = []

    def analyze(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            valid=self.valid,
            cross="BULLISH" if kwargs.get("side") == "BUY" else "BEARISH",
            cross_candle_timestamp=1_800_000_000_000,
            candle_timestamp=1_800_000_900_000,
            rejection=self.rejection,
            reasons=["closed_cross", "vwap_retest_rejection"] if self.valid else [],
        )


def _prepare(monkeypatch, *, engine_valid=True, rejection=""):
    frame = _closed_frame()
    engine = _FakeEngine(valid=engine_valid, rejection=rejection)
    monkeypatch.setattr(ggpbot, "_EMA9_VWAP_ENTRY_ENGINE", engine)
    monkeypatch.setattr(
        ggpbot, "resolve_entry_closed_candles",
        lambda symbol, context: (frame.copy(), {"reason": "VALID", "source": "TEST"}),
    )
    return frame, engine


def test_final_gate_requires_strategy_engine_cross_and_retest(monkeypatch):
    frame, engine = _prepare(monkeypatch)
    macd_calls = []

    def macd_pass(data, side, **kwargs):
        macd_calls.append((data, side, kwargs))
        return {"decision": "PASS", "reason": "NO_RECENT_OPPOSING_MACD_CROSS"}

    monkeypatch.setattr(ggpbot, "evaluate_macd_anti_chase", macd_pass)
    context = {"exchange_symbol": "DOGE/USDT"}
    result = ggpbot._evaluate_ema9_vwap_retest_entry(
        "DOGE/USDT", "BUY", 0.10, context,
    )

    assert result["valid"] is True
    assert result["reason"] == "EMA9_VWAP_CROSS_RETEST_CONFIRMED_MACD_ALIGNED"
    assert engine.calls[0]["strategy_only"] is True
    assert engine.calls[0]["df_strategy"] is not None
    assert len(macd_calls) == 1
    assert macd_calls[0][2]["opposing_cross_only"] is True
    assert macd_calls[0][2]["ignore_zero_line"] is True
    assert isinstance(context["closed_candle_frame"], pd.DataFrame)


def test_final_gate_rejects_opposing_macd_cross(monkeypatch):
    _prepare(monkeypatch)
    monkeypatch.setattr(
        ggpbot, "evaluate_macd_anti_chase",
        lambda *args, **kwargs: {
            "decision": "BLOCK", "reason": "RECENT_OPPOSING_CROSS",
        },
    )
    result = ggpbot._evaluate_ema9_vwap_retest_entry(
        "DOGE/USDT", "BUY", 0.10, {"exchange_symbol": "DOGE/USDT"},
    )
    assert result["valid"] is False
    assert result["reason"] == "MACD_OPPOSING_CROSS:BLOCK:RECENT_OPPOSING_CROSS"


def test_final_gate_rejects_without_closed_vwap_retest(monkeypatch):
    _prepare(monkeypatch, engine_valid=False, rejection="missing_vwap_wick_rejection_confirmation")
    macd_calls = []
    monkeypatch.setattr(
        ggpbot, "evaluate_macd_anti_chase",
        lambda *args, **kwargs: macd_calls.append(args) or {"decision": "PASS"},
    )
    result = ggpbot._evaluate_ema9_vwap_retest_entry(
        "DOGE/USDT", "SELL", 0.10, {"exchange_symbol": "DOGE/USDT"},
    )
    assert result["valid"] is False
    assert result["reason"] == "missing_vwap_wick_rejection_confirmation"
    assert macd_calls == []


def test_final_gate_fails_closed_when_closed_candles_are_unavailable(monkeypatch):
    monkeypatch.setattr(
        ggpbot, "resolve_entry_closed_candles",
        lambda *args, **kwargs: (None, {"reason": "OHLCV_EMPTY"}),
    )
    result = ggpbot._evaluate_ema9_vwap_retest_entry(
        "DOGE/USDT", "BUY", 0.10, {"exchange_symbol": "DOGE/USDT"},
    )
    assert result["valid"] is False
    assert result["reason"] == "OHLCV_EMPTY"
