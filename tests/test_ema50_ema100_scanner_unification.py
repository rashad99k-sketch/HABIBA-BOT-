import numpy as np
import pandas as pd

from ggp_discovery_scanner import ema50_ema100_proximity
from ggp_strategy_proximity import score_strategy_proximity


def _frame(direction="up", count=125):
    timestamps = 1_700_000_000_000 + np.arange(count, dtype=np.int64) * 900_000
    base = np.linspace(10.0, 20.0, count) if direction == "up" else np.linspace(20.0, 10.0, count)
    close = base + np.sin(np.arange(count) / 4.0) * 0.03
    return pd.DataFrame({
        "timestamp": timestamps,
        "open": close - 0.02,
        "high": close + 0.05,
        "low": close - 0.05,
        "close": close,
        "volume": np.full(count, 100_000.0),
    })


def test_ema50_ema100_context_uses_bullish_direction_on_closed_candles():
    frame = _frame("up")
    result = ema50_ema100_proximity(
        frame, "BTC/USDT:USDT", timeframe_seconds=900,
        now_ms=int(frame.timestamp.iloc[-1]) + 900_000,
    )
    assert result["direction"] == "BUY"
    assert result["ema50"] > result["ema100"]
    assert result["role"] == "RANKING_ONLY_NOT_ENTRY_GATE"
    assert result["latest_closed_timestamp"] == int(frame.timestamp.iloc[-1])


def test_ema50_ema100_context_uses_bearish_direction_on_closed_candles():
    frame = _frame("down")
    result = ema50_ema100_proximity(
        frame, "BTC/USDT:USDT", timeframe_seconds=900,
        now_ms=int(frame.timestamp.iloc[-1]) + 900_000,
    )
    assert result["direction"] == "SELL"
    assert result["ema50"] < result["ema100"]


def test_ema50_ema100_context_excludes_unclosed_last_candle():
    frame = _frame("up")
    result = ema50_ema100_proximity(
        frame, "BTC/USDT:USDT", timeframe_seconds=900,
        now_ms=int(frame.timestamp.iloc[-1]) + 100_000,
    )
    assert result["latest_closed_timestamp"] == int(frame.timestamp.iloc[-2])


def test_ema50_ema100_context_fails_closed_on_insufficient_history():
    frame = _frame("up", count=99)
    result = ema50_ema100_proximity(
        frame, "BTC/USDT:USDT", timeframe_seconds=900,
        now_ms=int(frame.timestamp.iloc[-1]) + 900_000,
    )
    assert result["direction"] == "NEUTRAL"
    assert result["state"] == "INSUFFICIENT_DATA"
    assert result["cross_event_id"] is None



def test_strategy_proximity_ranks_ema50_ema100_not_ema9_or_vwap():
    frame = _frame("up", count=150)
    result = score_strategy_proximity(
        frame, timeframe_seconds=900,
        now_ms=int(frame.timestamp.iloc[-1]) + 900_000,
    )
    assert result["data_quality"] == "VALID_CLOSED_CANDLES"
    assert result["ema50"] > result["ema100"]
    assert "ema50_ema100_gap_atr" in result
    assert "price_ema50_distance_atr" in result
    assert "ema9" not in result
    assert "session_vwap" not in result
