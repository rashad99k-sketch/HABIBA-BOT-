import numpy as np
import pandas as pd

import early_cross_authority as authority


def _frame(bars=120):
    ts = 1_800_000_000_000 + np.arange(bars) * 900_000
    close = np.linspace(100.0, 102.0, bars)
    return pd.DataFrame({
        "timestamp": ts,
        "open": close - 0.05,
        "high": close + 0.10,
        "low": close - 0.10,
        "close": close,
        "volume": np.full(bars, 100.0),
    })


def _supporting_indicators(frame):
    n = len(frame)
    def series(value):
        return pd.Series(np.full(n, value, dtype=float))
    ema10 = series(101.8)
    ema50 = series(101.7)
    ema10.iloc[-2] = 101.6
    ema50.iloc[-2] = 101.7
    return {
        "atr": series(1.0),
        "plus_di": series(30.0),
        "minus_di": series(12.0),
        "adx": pd.Series(np.r_[np.full(n - 3, 22.0), 25.0, 25.0, 25.0]),
        "ema9": series(102.0),
        "ema10": ema10,
        "ema50": ema50,
        "macd": series(1.2),
        "macd_signal": series(1.0),
        "histogram": series(0.2),
        "tsi": series(18.0),
        "tsi_signal": series(12.0),
        "rsi": series(60.0),
        "volume_ratio": series(1.2),
    }


def _zone(frame):
    return [{
        "kind": "ORDER_BLOCK",
        "low": 101.0,
        "high": 101.4,
        "strength": 9.0,
        "direction": "BULLISH",
        "zone_definition": "BULLISH_LOW_TO_OPEN",
        "available_timestamp": int(frame.timestamp.iloc[-2]),
    }]


def test_fresh_cross_with_adx_di_vwap_momentum_and_strong_zone_is_accepted(monkeypatch):
    frame = _frame()
    monkeypatch.setattr(authority, "_indicators", _supporting_indicators)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", _zone(frame), now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "ACCEPT", result
    assert result["reason"] == "EARLY_INSTITUTIONAL_CROSS_CONFIRMED"
    assert result["adx"] >= 18
    assert result["plus_di"] > result["minus_di"]
    assert result["zone"]["kind"] == "ORDER_BLOCK"


def test_cross_is_not_authorized_when_adx_is_below_18(monkeypatch):
    frame = _frame()
    indicators = _supporting_indicators(frame)
    indicators["adx"].iloc[-1] = 17.9
    monkeypatch.setattr(authority, "_indicators", lambda _: indicators)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", _zone(frame), now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "ADX_NOT_SUPPORTING_AT_CROSS"


def test_cross_is_not_authorized_without_directional_di_dominance(monkeypatch):
    frame = _frame()
    indicators = _supporting_indicators(frame)
    indicators["plus_di"].iloc[-1] = 10.0
    indicators["minus_di"].iloc[-1] = 30.0
    monkeypatch.setattr(authority, "_indicators", lambda _: indicators)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", _zone(frame), now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "DIRECTIONAL_DI_NOT_CONFIRMED_AT_CROSS"


def test_cross_requires_a_nearby_strong_directional_zone(monkeypatch):
    frame = _frame()
    monkeypatch.setattr(authority, "_indicators", _supporting_indicators)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", [], now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "NO_STRONG_DIRECTIONAL_INSTITUTIONAL_ZONE"


def test_old_or_missing_cross_does_not_authorize(monkeypatch):
    frame = _frame()
    indicators = _supporting_indicators(frame)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    indicators["ema10"].iloc[-2] = 101.8
    indicators["ema50"].iloc[-2] = 101.7
    monkeypatch.setattr(authority, "_indicators", lambda _: indicators)
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", _zone(frame), now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "NO_FRESH_EMA10_EMA50_CROSS"
