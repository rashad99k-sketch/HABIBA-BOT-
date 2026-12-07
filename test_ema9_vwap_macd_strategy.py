import numpy as np
import pandas as pd

import ema9_vwap_macd_strategy as strategy


def frame(closes=None):
    closes = list(closes or ([100.0] * 38 + [105.0, 100.5]))
    ts = np.arange(len(closes), dtype=np.int64) * 900_000
    close = np.asarray(closes, dtype=float)
    open_ = close.copy()
    high = close + 0.4
    low = close - 0.4
    # Default final BUY rejection: bullish close, long lower wick, meaningful body.
    open_[-1] = close[-1] - 0.15
    low[-1] = close[-1] - 0.62
    high[-1] = close[-1] + 0.40
    return pd.DataFrame({
        "timestamp": ts, "open": open_, "high": high,
        "low": low, "close": close, "volume": np.ones(len(close)) * 100,
    })


def patch_indicators(monkeypatch, macd_valid=True):
    monkeypatch.setattr(strategy, "compute_session_vwap", lambda df, timeframe_seconds, now_ms=None: pd.Series(100.0, index=df.index))
    monkeypatch.setattr(strategy, "_atr", lambda df: pd.Series(1.0, index=df.index))
    # Keep baseline entry fixtures in neutral RSI territory; dedicated tests
    # below explicitly inject overbought/oversold values.
    monkeypatch.setattr(strategy, "_rsi", lambda close, period=14: pd.Series(50.0, index=close.index))
    monkeypatch.setattr(strategy, "_macd_entry_status", lambda df, side, atr: (
        {"valid": True, "state": "SUPPORTING_BULLISH" if side == "BUY" else "SUPPORTING_BEARISH",
         "reason": "macd_supports_direction", "line": 0.2 if side == "BUY" else -0.2,
         "signal": 0.1 if side == "BUY" else -0.1, "hist": 0.1 if side == "BUY" else -0.1}
        if macd_valid else
        {"valid": False, "state": "UNSUPPORTED", "reason": "macd_not_supporting_direction", "line": 0.0, "signal": 0.1, "hist": -0.1}
    ))


def test_buy_valid_cross_retest_and_macd(monkeypatch):
    patch_indicators(monkeypatch)
    result = strategy.evaluate_entry(frame(), "BUY", now_ms=10**15)
    assert result["valid"] is True
    assert result["state"] == "ENTRY_READY"
    assert result["event_id"].startswith("EMA9VWAPMACD:BUY:")


def test_sell_valid_cross_retest_and_macd(monkeypatch):
    patch_indicators(monkeypatch)
    x = frame([100.0] * 38 + [95.0, 99.5])
    x.loc[x.index[-1], "open"] = 99.65
    x.loc[x.index[-1], "high"] = 100.12
    x.loc[x.index[-1], "low"] = 99.10
    result = strategy.evaluate_entry(x, "SELL", now_ms=10**15)
    assert result["valid"] is True
    assert result["side"] == "SELL"


def test_cross_without_retest_is_rejected(monkeypatch):
    patch_indicators(monkeypatch)
    x = frame([100.0] * 38 + [105.0, 105.5])
    result = strategy.evaluate_entry(x, "BUY", now_ms=10**15)
    assert not result["valid"]
    assert result["state"] == "WAITING_FOR_RETEST"


def test_distant_retest_is_rejected(monkeypatch):
    patch_indicators(monkeypatch)
    x = frame([100.0] * 38 + [105.0, 103.0])
    x.loc[x.index[-1], "low"] = 99.0
    result = strategy.evaluate_entry(x, "BUY", now_ms=10**15)
    assert not result["valid"]
    assert result["state"] == "NO_CHASE"


def test_macd_must_support_direction(monkeypatch):
    patch_indicators(monkeypatch, macd_valid=False)
    result = strategy.evaluate_entry(frame(), "BUY", now_ms=10**15)
    assert not result["valid"]
    assert result["state"] == "WAITING_FOR_MACD"


def test_missing_or_stale_data_fails_closed(monkeypatch):
    result = strategy.evaluate_entry(pd.DataFrame(), "BUY", now_ms=10**15)
    assert not result["valid"]
    assert result["state"] == "DATA_UNAVAILABLE"


def test_management_supports_position(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([0.2] * 39 + [0.25])
    signal = pd.Series([0.1] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "BUY", 100.0, 101.0, position_pnl_usdt=0.5,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["state"] in ("SUPPORTING", "SUPPORTING_STRONG")
    assert result["profitable"] is True
    assert result["dominance"] == "BULLISH"
    assert result["line_direction"] == "RISING"
    assert result["histogram_direction"] == "EXPANDING_BULLISH"


def test_management_convergence_is_caution(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([0.2] * 38 + [0.15, 0.12])
    signal = pd.Series([0.1] * 38 + [0.10, 0.10])
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "BUY", 100.0, 101.0, position_pnl_usdt=0.5,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["state"] == "CAUTION"
    assert result["dominance"] == "BULLISH"
    assert result["histogram_direction"] == "CONTRACTING_BULLISH"


def test_profitable_opposing_transition_requests_protection(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([0.0] * 38 + [0.2, 0.05])
    signal = pd.Series([0.1] * 38 + [0.1, 0.1])
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "BUY", 100.0, 101.0, position_pnl_usdt=0.5,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["state"] == "PROFIT_PROTECTION"
    assert result["opposing_confirmed"] is True


def test_unknown_or_negative_net_pnl_never_requests_profit_protection(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([0.0] * 38 + [0.2, 0.05])
    signal = pd.Series([0.1] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    unknown = strategy.evaluate_management(x, "BUY", 100.0, 102.0, position_pnl_usdt=None,
                                           timeframe_seconds=900, now_ms=10**15)
    negative = strategy.evaluate_management(x, "BUY", 100.0, 102.0, position_pnl_usdt=-0.01,
                                            timeframe_seconds=900, now_ms=10**15)
    assert unknown["state"] != "PROFIT_PROTECTION"
    assert negative["state"] != "PROFIT_PROTECTION"


def test_macd_touch_is_non_closing_observation(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([0.2] * 39 + [0.1001])
    signal = pd.Series([0.1] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "BUY", 100.0, 101.0, position_pnl_usdt=1.0,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["state"] == "MACD_TOUCH"
    assert result["close_requested"] is False


def test_open_candle_is_excluded_from_management(monkeypatch):
    x = frame([100.0] * 40)
    called = {}
    def macd(closed):
        called["last_ts"] = int(closed.timestamp.iloc[-1])
        line = pd.Series([0.2] * len(closed))
        signal = pd.Series([0.1] * len(closed))
        return line, signal, line - signal
    monkeypatch.setattr(strategy, "_macd", macd)
    result = strategy.evaluate_management(x, "BUY", 100.0, 101.0, position_pnl_usdt=0.5,
                                          timeframe_seconds=900, now_ms=int(x.timestamp.iloc[-1] + 900_000 - 1))
    assert called["last_ts"] == int(x.timestamp.iloc[-2])
    assert result["state"] in ("NO_DATA", "SUPPORTING", "SUPPORTING_STRONG", "CAUTION")


def test_entry_waits_when_bullish_macd_histogram_is_weakening(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([0.2] * 39 + [0.15])
    signal = pd.Series([0.1] * 40)
    hist = line - signal
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, hist))
    result = strategy._macd_entry_status(x, "BUY", 1.0)
    assert result["valid"] is False
    assert result["state"] == "WAITING_FOR_MOMENTUM"


def test_entry_waits_when_bearish_macd_histogram_is_weakening(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([-0.2] * 39 + [-0.15])
    signal = pd.Series([-0.1] * 40)
    hist = line - signal
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, hist))
    result = strategy._macd_entry_status(x, "SELL", 1.0)
    assert result["valid"] is False
    assert result["state"] == "WAITING_FOR_MOMENTUM"



def test_sell_blocked_when_cross_or_confirmation_is_oversold(monkeypatch):
    patch_indicators(monkeypatch)
    x = frame([100.0] * 38 + [95.0, 99.5])
    x.loc[x.index[-1], "open"] = 99.65
    x.loc[x.index[-1], "high"] = 100.12
    x.loc[x.index[-1], "low"] = 99.10
    monkeypatch.setattr(strategy, "_rsi", lambda close, period=14: pd.Series(20.0, index=close.index))
    result = strategy.evaluate_entry(x, "SELL", now_ms=10**15)
    assert result["valid"] is False
    assert result["state"] == "OVERSOLD_BLOCK"


def test_buy_blocked_when_cross_or_confirmation_is_overbought(monkeypatch):
    patch_indicators(monkeypatch)
    monkeypatch.setattr(strategy, "_rsi", lambda close, period=14: pd.Series(80.0, index=close.index))
    result = strategy.evaluate_entry(frame(), "BUY", now_ms=10**15)
    assert result["valid"] is False
    assert result["state"] == "OVERBOUGHT_BLOCK"


def test_buy_allowed_when_rsi_is_not_overbought(monkeypatch):
    patch_indicators(monkeypatch)
    monkeypatch.setattr(strategy, "_rsi", lambda close, period=14: pd.Series(65.0, index=close.index))
    result = strategy.evaluate_entry(frame(), "BUY", now_ms=10**15)
    assert result["valid"] is True


def test_sell_allowed_when_rsi_is_not_oversold(monkeypatch):
    patch_indicators(monkeypatch)
    x = frame([100.0] * 38 + [95.0, 99.5])
    x.loc[x.index[-1], "open"] = 99.65
    x.loc[x.index[-1], "high"] = 100.12
    x.loc[x.index[-1], "low"] = 99.10
    monkeypatch.setattr(strategy, "_rsi", lambda close, period=14: pd.Series(35.0, index=close.index))
    result = strategy.evaluate_entry(x, "SELL", now_ms=10**15)
    assert result["valid"] is True


def test_invalid_rsi_threshold_configuration_fails_closed(monkeypatch):
    patch_indicators(monkeypatch)
    result = strategy.evaluate_entry(frame(), "BUY", now_ms=10**15,
                                     rsi_overbought=25.0, rsi_oversold=30.0)
    assert result["valid"] is False
    assert result["state"] == "CONFIG_INVALID"
