import numpy as np
import pandas as pd
import pytest

import ema9_vwap_macd_strategy as strategy
import ggpbot as bot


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
    monkeypatch.setattr(strategy, "_macd_entry_status", lambda df, side, atr, max_cross_age=12: (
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
    assert result["event_id"].startswith("EMA9VWAPRETEST:BUY:")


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


def test_low_closed_candle_volume_blocks_retest_entry(monkeypatch):
    patch_indicators(monkeypatch)
    x = frame()
    x.loc[x.index[-1], "volume"] = 20.0
    result = strategy.evaluate_entry(x, "BUY", now_ms=10**15)
    assert not result["valid"]
    assert result["state"] == "LOW_VOLUME"
    assert result["reason"] == "closed_retest_volume_below_minimum"


def test_retest_volume_at_minimum_passes(monkeypatch):
    patch_indicators(monkeypatch)
    x = frame()
    x.loc[x.index[-1], "volume"] = 80.0
    result = strategy.evaluate_entry(x, "BUY", now_ms=10**15)
    assert result["valid"] is True
    assert result["volume_ratio"] == pytest.approx(0.8)


def test_macd_is_advisory_and_does_not_veto_valid_ema_vwap_retest(monkeypatch):
    patch_indicators(monkeypatch, macd_valid=False)
    result = strategy.evaluate_entry(frame(), "BUY", now_ms=10**15)
    assert result["valid"] is True
    assert result["state"] == "ENTRY_READY"
    assert result["reason"] == "ema9_vwap_closed_cross_retest_rejection_confirmed"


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


def test_unknown_or_negative_net_pnl_still_requests_risk_exit_on_confirmed_cross(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([0.0] * 38 + [0.2, 0.05])
    signal = pd.Series([0.1] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    unknown = strategy.evaluate_management(x, "BUY", 100.0, 102.0, position_pnl_usdt=None,
                                           timeframe_seconds=900, now_ms=10**15)
    negative = strategy.evaluate_management(x, "BUY", 100.0, 102.0, position_pnl_usdt=-0.01,
                                            timeframe_seconds=900, now_ms=10**15)
    assert unknown["state"] == "RISK_EXIT"
    assert negative["state"] == "RISK_EXIT"
    assert unknown["opposing_confirmed"] is True
    assert negative["opposing_confirmed"] is True


def test_macd_convergence_without_opposite_cross_never_requests_exit(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([0.20] * 38 + [0.16, 0.13])
    signal = pd.Series([0.10] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "BUY", 100.0, 102.0, position_pnl_usdt=-0.01,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["state"] in {"CAUTION", "MACD_TOUCH"}
    assert result["opposing_confirmed"] is False
    assert result["close_requested"] is False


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
    line = pd.Series([-0.6] * 38 + [-0.2, -0.3])
    signal = pd.Series([-0.4] * 40)
    hist = line - signal
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, hist))
    result = strategy._macd_entry_status(x, "BUY", 1.0)
    assert result["valid"] is False
    assert result["state"] == "WAITING_FOR_MOMENTUM"


def test_entry_waits_when_bearish_macd_histogram_is_weakening(monkeypatch):
    x = frame([100.0] * 40)
    line = pd.Series([0.6] * 38 + [0.2, 0.3])
    signal = pd.Series([0.4] * 40)
    hist = line - signal
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, hist))
    result = strategy._macd_entry_status(x, "SELL", 1.0)
    assert result["valid"] is False
    assert result["state"] == "WAITING_FOR_MOMENTUM"



def _macd_series(line_values, signal_values):
    line = pd.Series(line_values, dtype=float)
    signal = pd.Series(signal_values, dtype=float)
    return line, signal, line - signal


def test_buy_macd_bullish_cross_below_zero_is_accepted(monkeypatch):
    x = frame([100.0] * 40)
    line = [-0.60] * 39 + [-0.40]
    signal = [-0.50] * 40
    monkeypatch.setattr(strategy, "_macd", lambda df: _macd_series(line, signal))
    result = strategy._macd_entry_status(x, "BUY", 1.0, max_cross_age=3)
    assert result["valid"] is True
    assert result["state"] == "SUPPORTING_BULLISH_ACCELERATING"
    assert result["macd_cross_line"] < 0
    assert result["macd_cross_signal"] < 0


def test_buy_macd_bullish_cross_above_zero_is_rejected(monkeypatch):
    x = frame([100.0] * 40)
    line = [0.40] * 39 + [0.60]
    signal = [0.50] * 40
    monkeypatch.setattr(strategy, "_macd", lambda df: _macd_series(line, signal))
    result = strategy._macd_entry_status(x, "BUY", 1.0, max_cross_age=3)
    assert result["valid"] is False
    assert result["state"] == "MACD_ZERO_ZONE_REJECTED"


def test_sell_macd_bearish_cross_above_zero_is_accepted(monkeypatch):
    x = frame([100.0] * 40)
    line = [0.60] * 39 + [0.40]
    signal = [0.50] * 40
    monkeypatch.setattr(strategy, "_macd", lambda df: _macd_series(line, signal))
    result = strategy._macd_entry_status(x, "SELL", 1.0, max_cross_age=3)
    assert result["valid"] is True
    assert result["state"] == "SUPPORTING_BEARISH_ACCELERATING"
    assert result["macd_cross_line"] > 0
    assert result["macd_cross_signal"] > 0


def test_sell_macd_bearish_cross_below_zero_is_rejected(monkeypatch):
    x = frame([100.0] * 40)
    line = [-0.40] * 39 + [-0.60]
    signal = [-0.50] * 40
    monkeypatch.setattr(strategy, "_macd", lambda df: _macd_series(line, signal))
    result = strategy._macd_entry_status(x, "SELL", 1.0, max_cross_age=3)
    assert result["valid"] is False
    assert result["state"] == "MACD_ZERO_ZONE_REJECTED"


def test_macd_cross_must_be_recent_and_closed(monkeypatch):
    x = frame([100.0] * 40)
    line = [-0.60] * 40
    signal = [-0.50] * 40
    monkeypatch.setattr(strategy, "_macd", lambda df: _macd_series(line, signal))
    result = strategy._macd_entry_status(x, "BUY", 1.0, max_cross_age=3)
    assert result["valid"] is False
    assert result["state"] == "WAITING_FOR_MACD_CROSS"



def test_entry_does_not_require_macd_zero_zone_cross_for_buy(monkeypatch):
    patch_indicators(monkeypatch)
    line = pd.Series([0.40] * 39 + [0.60])
    signal = pd.Series([0.50] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_entry(frame(), "BUY", now_ms=10**15)
    assert result["valid"] is True
    assert result["macd_state"] == "SUPPORTING"


def test_entry_does_not_require_macd_zero_zone_cross_for_sell(monkeypatch):
    patch_indicators(monkeypatch)
    x = frame([100.0] * 38 + [95.0, 99.5])
    x.loc[x.index[-1], "open"] = 99.65
    x.loc[x.index[-1], "high"] = 100.12
    x.loc[x.index[-1], "low"] = 99.10
    line = pd.Series([-0.40] * 39 + [-0.60])
    signal = pd.Series([-0.50] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_entry(x, "SELL", now_ms=10**15)
    assert result["valid"] is True
    assert result["macd_state"] == "SUPPORTING"



def test_trade_management_board_routes_losing_macd_cross_to_verified_full_close(monkeypatch):
    for key in ("macd_close_pending_event_id", "macd_close_pending_timestamp",
                "macd_close_pending_profitable", "macd_close_requested_event_id"):
        monkeypatch.setitem(bot.STATE, key, None)
    board = bot.TradeManagementBoard()
    decision = board.evaluate({
        "symbol": "BTC/USDT:USDT",
        "side": "BUY",
        "entry": 100.0,
        "current_price": 99.0,
        "roe": -3.0,
        "remaining_qty": 1.0,
        "initial_qty": 1.0,
        "macd_management_state": "RISK_EXIT",
        "macd_position_profitable": False,
        "macd_crossover_event_id": "MACD:BTC/USDT:USDT:1700000000000",
        "macd_unrealized_pnl_usdt": -0.25,
    })
    assert decision.action == bot.TradeDecisionType.FULL_CLOSE
    assert decision.params["close_reason"] == "MACD_RISK_EXIT"
    assert decision.params["macd_crossover_event_id"] == "MACD:BTC/USDT:USDT:1700000000000"


def test_trade_management_board_protects_profitable_late_entry_warning():
    board = bot.TradeManagementBoard()
    decision = board.evaluate({
        "symbol": "BTC/USDT:USDT", "side": "BUY", "entry": 100.0,
        "current_price": 102.0, "roe": 2.0, "remaining_qty": 1.0,
        "initial_qty": 1.0, "macd_trade_guidance": "LATE_ENTRY_WARNING",
        "macd_late_entry_risk": True, "macd_position_profitable": True,
        "macd_unrealized_pnl_usdt": 0.25,
    })
    assert decision.action == bot.TradeDecisionType.FULL_CLOSE
    assert decision.params["close_reason"] == "MACD_EARLY_PROFIT_PROTECTION"


def test_late_entry_profit_protection_registers_pending_close_event(monkeypatch):
    for key in ("macd_close_pending_event_id", "macd_close_pending_timestamp",
                "macd_close_pending_profitable", "macd_close_requested_event_id"):
        monkeypatch.setitem(bot.STATE, key, None)
    board = bot.TradeManagementBoard()
    decision = board.evaluate({
        "symbol": "BTC/USDT:USDT", "side": "BUY", "entry": 100.0,
        "current_price": 102.0, "roe": 2.0, "remaining_qty": 1.0,
        "initial_qty": 1.0, "macd_trade_guidance": "LATE_ENTRY_WARNING",
        "macd_late_entry_risk": True, "macd_position_profitable": True,
        "macd_unrealized_pnl_usdt": 0.25, "macd_candle_timestamp": 1700000000000,
    })
    event_id = "MACD_LATE_ENTRY:BTC/USDT:USDT:BUY:1700000000000"
    assert decision.action == bot.TradeDecisionType.FULL_CLOSE
    assert decision.params["macd_crossover_event_id"] == event_id
    assert bot.STATE["macd_close_pending_event_id"] == event_id
    assert bot.STATE["macd_close_requested_event_id"] == event_id
    assert bot.STATE["macd_close_pending_profitable"] is True


def test_late_entry_profit_protection_deduplicates_pending_event(monkeypatch):
    event_id = "MACD_LATE_ENTRY:BTC/USDT:USDT:BUY:1700000000000"
    monkeypatch.setitem(bot.STATE, "macd_close_pending_event_id", event_id)
    monkeypatch.setitem(bot.STATE, "macd_close_requested_event_id", event_id)
    board = bot.TradeManagementBoard()
    decision = board.evaluate({
        "symbol": "BTC/USDT:USDT", "side": "BUY", "entry": 100.0,
        "current_price": 102.0, "roe": 2.0, "remaining_qty": 1.0,
        "initial_qty": 1.0, "macd_trade_guidance": "LATE_ENTRY_WARNING",
        "macd_late_entry_risk": True, "macd_position_profitable": True,
        "macd_unrealized_pnl_usdt": 0.25, "macd_candle_timestamp": 1700000000000,
    })
    assert decision.action == bot.TradeDecisionType.HOLD
    assert decision.reason == "macd_late_entry_close_already_pending"


def test_trade_management_board_does_not_force_losing_late_entry_close():
    board = bot.TradeManagementBoard()
    decision = board.evaluate({
        "symbol": "BTC/USDT:USDT", "side": "BUY", "entry": 100.0,
        "current_price": 99.0, "roe": -1.0, "remaining_qty": 1.0,
        "initial_qty": 1.0, "macd_trade_guidance": "LATE_ENTRY_WARNING",
        "macd_late_entry_risk": True, "macd_position_profitable": False,
        "macd_unrealized_pnl_usdt": -0.10,
    })
    assert decision.action != bot.TradeDecisionType.FULL_CLOSE


def test_trade_management_board_does_not_close_on_macd_convergence_only():
    board = bot.TradeManagementBoard()
    decision = board.evaluate({
        "symbol": "BTC/USDT:USDT",
        "side": "BUY",
        "entry": 100.0,
        "current_price": 101.0,
        "roe": 1.0,
        "remaining_qty": 1.0,
        "initial_qty": 1.0,
        "macd_management_state": "CAUTION",
        "macd_position_profitable": True,
    })
    assert decision.action != bot.TradeDecisionType.FULL_CLOSE



def test_pre_cross_macd_dominance_shift_protects_profitable_buy(monkeypatch):
    x = frame([110.0] * 37 + [100.0, 99.0, 98.0])
    line = pd.Series([0.30] * 37 + [0.20, 0.18, 0.15])
    signal = pd.Series([0.10] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "BUY", 95.0, 98.0, position_pnl_usdt=0.5,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["state"] == "EARLY_PROFIT_PROTECTION"
    assert result["early_profit_protection"] is True
    assert result["opposing_confirmed"] is False
    assert result["close_requested"] is True


def test_pre_cross_macd_dominance_shift_protects_profitable_sell(monkeypatch):
    x = frame([90.0] * 37 + [100.0, 101.0, 102.0])
    line = pd.Series([-0.30] * 37 + [-0.20, -0.18, -0.15])
    signal = pd.Series([-0.10] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "SELL", 105.0, 102.0, position_pnl_usdt=0.5,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["state"] == "EARLY_PROFIT_PROTECTION"
    assert result["early_profit_protection"] is True
    assert result["opposing_confirmed"] is False
    assert result["close_requested"] is True


def test_extended_macd_fading_without_profit_is_late_entry_warning_only(monkeypatch):
    x = frame([110.0] * 37 + [100.0, 99.0, 98.0])
    line = pd.Series([4.5] * 37 + [4.0, 3.5, 3.0])
    signal = pd.Series([1.0] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "BUY", 97.0, 98.0, position_pnl_usdt=-0.1,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["late_entry_risk"] is True
    assert result["trade_guidance"] == "LATE_ENTRY_WARNING"
    assert result["state"] == "LATE_ENTRY_WARNING"
    assert result["close_requested"] is False


def test_extended_macd_fading_with_profit_requests_protection(monkeypatch):
    x = frame([110.0] * 37 + [100.0, 99.0, 98.0])
    line = pd.Series([4.5] * 37 + [4.0, 3.5, 3.0])
    signal = pd.Series([1.0] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "BUY", 97.0, 98.0, position_pnl_usdt=0.25,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["late_entry_risk"] is True
    assert result["trade_guidance"] == "PROTECT_PROFIT_LATE_ENTRY"
    assert result["state"] == "EARLY_PROFIT_PROTECTION"
    assert result["close_requested"] is True


def test_pre_cross_macd_shift_without_positive_exchange_pnl_is_warning_only(monkeypatch):
    x = frame([110.0] * 37 + [100.0, 99.0, 98.0])
    line = pd.Series([0.30] * 37 + [0.20, 0.18, 0.15])
    signal = pd.Series([0.10] * 40)
    monkeypatch.setattr(strategy, "_macd", lambda df: (line, signal, line - signal))
    result = strategy.evaluate_management(x, "BUY", 95.0, 98.0, position_pnl_usdt=-0.1,
                                          timeframe_seconds=900, now_ms=10**15)
    assert result["state"] != "EARLY_PROFIT_PROTECTION"
    assert result["close_requested"] is False


def test_trade_management_board_routes_early_macd_protection_to_verified_full_close():
    board = bot.TradeManagementBoard()
    decision = board.evaluate({
        "symbol": "BTC/USDT:USDT", "side": "BUY", "entry": 100.0,
        "current_price": 102.0, "roe": 2.0, "remaining_qty": 1.0,
        "initial_qty": 1.0, "macd_management_state": "EARLY_PROFIT_PROTECTION",
        "macd_position_profitable": True,
        "macd_crossover_event_id": "MACD:BTC/USDT:USDT:1700000000000",
    })
    assert decision.action == bot.TradeDecisionType.FULL_CLOSE
    assert decision.params["close_reason"] == "MACD_EARLY_PROFIT_PROTECTION"


@pytest.mark.parametrize("reason", [
    "MACD_EARLY_PROFIT_PROTECTION",
    "MACD_PROFIT_PROTECTION",
    "MACD_RISK_EXIT",
])
def test_all_macd_close_reasons_share_lifecycle_handling(reason):
    assert reason in bot.MACD_EXIT_CLOSE_REASONS


def test_macd_early_protection_reason_mapping():
    assert bot.macd_close_reason_for_state("EARLY_PROFIT_PROTECTION", True) == "MACD_EARLY_PROFIT_PROTECTION"
    assert bot.macd_close_reason_for_state("EARLY_PROFIT_PROTECTION", False) == "MACD_RISK_EXIT"


def test_macd_pending_event_clears_only_after_verified_close():
    state = {
        "macd_close_pending_event_id": "MACD:BTC:BUY:123",
        "macd_close_pending_timestamp": 123,
        "macd_close_pending_profitable": True,
        "macd_close_requested_event_id": "MACD:BTC:BUY:123",
    }
    assert bot.clear_macd_close_pending_after_verified_close(state, close_verified=False) is False
    assert state["macd_close_pending_event_id"] == "MACD:BTC:BUY:123"
    assert state["macd_close_requested_event_id"] == "MACD:BTC:BUY:123"
    assert bot.clear_macd_close_pending_after_verified_close(state, close_verified=True) is True
    assert state["macd_close_pending_event_id"] is None
    assert state["macd_close_pending_timestamp"] is None
    assert state["macd_close_pending_profitable"] is None
    assert "macd_close_requested_event_id" not in state


def test_macd_exit_failure_retry_scope_includes_early_protection():
    assert {
        reason for reason in bot.MACD_EXIT_CLOSE_REASONS
    } == {
        "MACD_EARLY_PROFIT_PROTECTION",
        "MACD_PROFIT_PROTECTION",
        "MACD_RISK_EXIT",
    }
