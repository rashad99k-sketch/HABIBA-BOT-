import numpy as np
import pandas as pd

from ggp_strategy_proximity import (
    rank_active_usdt_perpetuals,
    score_strategy_proximity,
    strategy_proximity_scan,
)


class FakeExchange:
    def __init__(self):
        self.markets = {
            "AAA/USDT:USDT": {"symbol": "AAA/USDT:USDT", "swap": True, "active": True, "quote": "USDT", "settle": "USDT"},
            "BBB/USDT:USDT": {"symbol": "BBB/USDT:USDT", "swap": True, "active": True, "quote": "USDT", "settle": "USDT"},
            "CCC/USDT": {"symbol": "CCC/USDT", "swap": False, "active": True, "quote": "USDT"},
            "DDD/USDT:USDT": {"symbol": "DDD/USDT:USDT", "swap": True, "active": False, "quote": "USDT", "settle": "USDT"},
        }
        self.calls = 0

    def fetch_tickers(self):
        self.calls += 1
        return {
            "AAA/USDT:USDT": {"quoteVolume": 2_000_000, "bid": 1.0, "ask": 1.001},
            "BBB/USDT:USDT": {"quoteVolume": 500_000, "bid": 1.0, "ask": 1.002},
        }


def make_frame(n=180, start=1_700_000_000_000):
    idx = np.arange(n)
    close = 100 + idx * 0.12 + np.sin(idx / 4) * 0.25
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + 0.18
    low = np.minimum(open_, close) - 0.18
    volume = np.full(n, 1000.0)
    volume[-1] = 1100.0
    return pd.DataFrame({
        "timestamp": start + idx * 900_000,
        "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    })


def test_universe_is_active_usdt_swaps_ranked_by_bulk_quote_volume():
    exchange = FakeExchange()
    symbols, stats = rank_active_usdt_perpetuals(exchange, limit=10, cache_seconds=60)
    assert symbols == ["AAA/USDT:USDT", "BBB/USDT:USDT"]
    assert stats["source"] == "BULK_TICKER_QUOTE_VOLUME"
    assert exchange.calls == 1


def test_strategy_score_uses_only_closed_candles_and_soft_direction_hint():
    frame = make_frame()
    now_ms = int(frame.timestamp.iloc[-1] + 900_000)
    result = score_strategy_proximity(frame, timeframe_seconds=900, now_ms=now_ms)
    assert result["data_quality"] == "VALID_CLOSED_CANDLES"
    assert result["latest_closed_timestamp"] == int(frame.timestamp.iloc[-1])
    assert result["entry_authorized"] is False
    assert result["side_hint_is_soft"] is True


def test_strategy_scan_is_bounded_and_yields_when_requested():
    frame = make_frame()
    scanned, stats = strategy_proximity_scan(
        ["A/USDT:USDT", "B/USDT:USDT", "C/USDT:USDT"],
        fetch_frame=lambda _: frame,
        now_ms=int(frame.timestamp.iloc[-1] + 900_000),
        should_stop=lambda: True,
    )
    assert scanned == []
    assert stats["stopped_early"] is True
    assert stats["total"] == 3
