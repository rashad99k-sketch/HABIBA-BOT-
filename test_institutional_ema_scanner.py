import numpy as np
import pandas as pd

from ggp_discovery_scanner import (
    cross_freshness_score,
    professional_lightweight_scan,
    score_professional_frame,
)
from institutional_entry_system import detect_ema50_100_cross


def cross_frame(n=130, start=1_700_000_000_000):
    t = np.arange(n)
    close = np.where(t < 82, 120.0 - t * 0.22, 101.96 + (t - 82) * 1.05)
    open_ = close - 0.15
    high = close + 0.5
    low = close - 0.5
    volume = np.full(n, 30_000.0)
    volume[-12:] *= 1.8
    return pd.DataFrame({
        "timestamp": start + t * 900_000,
        "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    })


def test_closed_ema50_ema100_cross_has_stable_identity_and_no_vwap_dependency():
    df = cross_frame()
    result = detect_ema50_100_cross(
        df, "BUY", symbol="BTC", timeframe_ms=900_000,
        now_ms=int(df.timestamp.iloc[-1] + 900_000),
    )
    assert result["status"] == "CONFIRMED"
    assert result["direction"] == "BUY"
    assert result["cross_event_id"]
    assert result["cross_event_key"].startswith("BTC|BUY|900000|")
    assert "EMA50_100" in result["cross_event_key"]


def test_scanner_and_institutional_entry_share_the_same_event_identity():
    df = cross_frame()
    entry = detect_ema50_100_cross(
        df, "BUY", symbol="BTC/USDT:USDT", timeframe_ms=900_000,
        now_ms=int(df.timestamp.iloc[-1] + 900_000),
    )
    discovery = score_professional_frame(
        df, symbol="BTC/USDT:USDT", timeframe_seconds=900,
    )
    assert entry["status"] == "CONFIRMED"
    assert discovery["cross_event_id"] == entry["cross_event_id"]
    assert discovery["cross_timestamp"] == entry["cross_timestamp"]


def test_open_candle_is_not_used_as_cross_event():
    df = cross_frame()
    df.loc[df.index[-1], "timestamp"] = 1_900_000_000_000
    result = detect_ema50_100_cross(df, "BUY", symbol="BTC", now_ms=1_900_000_120_000)
    assert result["status"] in {"WAIT", "CONFIRMED"}
    if result["status"] == "CONFIRMED":
        assert result["cross_timestamp"] != int(df.timestamp.iloc[-1])


def test_scanner_suppresses_duplicate_events_and_survives_one_symbol_api_failure():
    df = cross_frame()
    def fetch(symbol):
        if symbol == "BROKEN/USDT:USDT":
            raise TimeoutError("temporary exchange timeout")
        return df

    selected, stats = professional_lightweight_scan(
        ["BTC/USDT:USDT", "BTC/USDT:USDT", "BROKEN/USDT:USDT"],
        fetch, min_score=0, top_n=10, max_symbols=10,
        now_ms=int(df.timestamp.iloc[-1] + 900_000),
    )
    ids = [row["cross_event_id"] for row in selected if row.get("cross_event_id")]
    assert len(ids) == len(set(ids))
    assert stats["data_error"] == 1
    assert stats["valid_data"] == 2


def test_scanner_score_is_0_to_100_and_never_infers_order_block_from_pivots():
    row = score_professional_frame(cross_frame(), symbol="ETH/USDT:USDT")
    assert 0 <= row["score"] <= 100
    assert row["institutional_zone_validation"] == "DEFERRED_TO_WATCHLIST"
    assert row["institutional_zone_source_required"] is True
    assert "institutional_zone_validation_deferred" in row["failed_features"]
    assert row["swing_proximity"] is row["structure_confirmed"]
    assert "liquidity_confirmation_evidence" in row["failed_features"]


def test_newer_cross_receives_more_freshness_points_than_older_cross():
    assert cross_freshness_score(0) > cross_freshness_score(3)
    assert cross_freshness_score(3) > cross_freshness_score(8)
    assert cross_freshness_score(8) > cross_freshness_score(16)
    assert cross_freshness_score(16) > cross_freshness_score(17)
    assert cross_freshness_score(17) == cross_freshness_score(48) == 0
