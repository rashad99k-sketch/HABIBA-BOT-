import numpy as np
import pandas as pd

from ema9_vwap_strategy import closed_frame, detect_crosses, update_cross_registry, rank_cross


def make_cross_frame(n=80):
    ts = 1_700_000_000_000 + np.arange(n) * 900_000
    # A closed, directional move followed by a pullback-like candle.
    close = np.r_[np.linspace(100, 94, 35), np.linspace(94, 108, 30), np.linspace(108, 106, 15)]
    return pd.DataFrame({
        "timestamp": ts, "open": close - 0.15, "high": close + 0.35,
        "low": close - 0.35, "close": close, "volume": np.full(n, 1000.0),
    })


def test_forming_candle_is_excluded_and_cross_has_stable_identity():
    frame = make_cross_frame()
    now_ms = int(frame.timestamp.iloc[-1] + 900_000)
    frame.loc[len(frame) - 1, "timestamp"] = now_ms
    closed = closed_frame(frame, now_ms=now_ms, timeframe_s=900)
    assert int(closed.timestamp.iloc[-1]) < int(frame.timestamp.iloc[-1])
    crosses = detect_crosses(frame, "BTC/USDT:USDT", now_ms=now_ms, lookback=80)
    assert crosses
    assert all(item["closed_candle"] for item in crosses)
    assert crosses[-1]["identity"].startswith("BTCUSDT:")


def test_registry_keeps_distinct_crosses_until_expiry():
    registry = {}
    rows = [{"identity": "BTCUSDT:BULLISH:1:100", "side": "BUY", "closed_candle": True}]
    update_cross_registry(registry, rows, now=10, ttl_s=100)
    update_cross_registry(registry, [{"identity": "BTCUSDT:BEARISH:2:99", "side": "SELL", "closed_candle": True}], now=20, ttl_s=100)
    assert set(registry) == {"BTCUSDT:BULLISH:1:100", "BTCUSDT:BEARISH:2:99"}
    update_cross_registry(registry, [], now=121, ttl_s=100)
    assert all(row["state"] == "EXPIRED" for row in registry.values())


def test_zone_and_momentum_are_rank_factors_not_cross_identity():
    base = {"identity": "x", "state": "ACTIVE", "closed_candle": True}
    assert rank_cross(base, zone_score=20, momentum_score=10) > rank_cross(base, zone_score=0)
