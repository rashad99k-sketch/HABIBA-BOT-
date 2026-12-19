import math

import pytest

from ggp_trade_risk_advisor import TradeRiskAdvisor, _indicator_evidence


def _candles(closes, *, lows=None, highs=None, start=1_700_000_000, step=180):
    rows = []
    for i, close in enumerate(closes):
        previous = closes[i - 1] if i else close
        low = min(previous, close) - 0.2
        high = max(previous, close) + 0.2
        if lows is not None:
            low = lows[i]
        if highs is not None:
            high = highs[i]
        rows.append({
            "timestamp": start + i * step,
            "open": previous,
            "high": high,
            "low": low,
            "close": close,
            "volume": 100.0,
        })
    return rows


def test_macd_histogram_contraction_is_early_warning_not_exit():
    # A mature rise that starts flattening: histogram contracts toward zero.
    closes = [100 + i * 0.8 for i in range(38)] + [130.2, 130.4, 130.45, 130.46, 130.44]
    rows = _candles(closes)
    evidence = _indicator_evidence(rows, "BUY", 1.0)
    assert evidence["status"] == "ASSESSED"
    assert evidence["macd_decelerating"] is True

    advisor = TradeRiskAdvisor()
    advisor.start_trade("t1", {
        "side": "BUY", "entry_price": closes[-5], "atr_at_entry": 1.0,
        "native_sl_original_price": closes[-5] - 5,
    })
    advice = advisor.monitor(
        "t1", rows, now=rows[-1]["timestamp"] + 1,
        timeframe_seconds=180, atr=1.0,
    )
    assert advice["warning_level"] == 1
    assert advice["recommendation"] == "CAUTION"
    assert "macd_momentum_deceleration_early_warning" in advice["reasons"]


def test_single_ema9_touch_is_not_confirmed_breakdown():
    closes = [100 + i * 0.5 for i in range(42)]
    # One final close just below EMA9: test/pending, not a two-close breakdown.
    closes[-1] = closes[-2] - 0.05
    rows = _candles(closes)
    evidence = _indicator_evidence(rows, "BUY", 1.0)
    assert evidence["ema9_adverse_closes"] == 0
    assert evidence["ema9_state"] == "EMA9_HOLD"


def test_monitor_does_not_exit_on_macd_convergence_alone():
    closes = [100 + i * 0.7 for i in range(38)] + [126.2, 126.3, 126.32, 126.33, 126.31]
    rows = _candles(closes)
    advisor = TradeRiskAdvisor()
    advisor.start_trade("t2", {
        "side": "BUY", "entry_price": closes[0], "atr_at_entry": 1.0,
        "native_sl_original_price": closes[0] - 8,
    })
    advice = advisor.monitor(
        "t2", rows, now=rows[-1]["timestamp"] + 1,
        timeframe_seconds=180, atr=1.0,
    )
    assert advice["recommendation"] != "THESIS_FAILURE_EXIT"
    assert advice["warning_level"] < 3


def test_entry_snapshot_flags_macd_tsi_convergence_as_caution():
    from ggp_trade_risk_advisor import assess_entry

    assessment = assess_entry({
        "side": "BUY",
        "entry_price": 100.0,
        "entry_quality": 0.8,
        "momentum": {
            "macd_aligned": True,
            "tsi_aligned": True,
            "macd_converging": True,
            "tsi_converging": True,
        },
    })
    assert assessment["entry_warning_level"] == 1
    assert assessment["recommendation"] == "CAUTION"
    assert "entry_momentum_lines_converging_watch_next_closed_candle" in assessment["reasons"]


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_advisor_early_warning_is_symmetric(side):
    closes = [100 + i * 0.8 for i in range(38)] + [130.2, 130.4, 130.45, 130.46, 130.44]
    if side == "SELL":
        closes = [260.0 - (value - 100.0) for value in closes]
    rows = _candles(closes)
    evidence = _indicator_evidence(rows, side, 1.0)
    assert evidence["status"] == "ASSESSED"
    assert evidence["ema9_state"] in {"EMA9_HOLD", "EMA9_TEST_PENDING", "EMA9_RETEST_RECLAIMED"}


def test_ema9_touch_reclaim_is_not_breakdown():
    closes = [100 + i * 0.35 for i in range(45)]
    rows = _candles(closes)
    evidence = _indicator_evidence(rows, "BUY", 1.0)
    assert evidence["ema9_touch"] is True
    assert evidence["ema9_retest_reclaimed"] is True
    assert evidence["ema9_state"] != "EMA9_BREAKDOWN"


def test_repeated_closed_closes_beyond_ema9_are_breakdown():
    closes = [100 + i * 0.5 for i in range(45)]
    closes[-2] = closes[-3] - 0.4
    closes[-1] = closes[-2] - 0.4
    rows = _candles(closes)
    evidence = _indicator_evidence(rows, "BUY", 1.0)
    assert evidence["ema9_adverse_closes"] >= 2
    assert evidence["ema9_state"] == "EMA9_BREAKDOWN"


def test_warning_level_recovers_when_macd_reexpands():
    closes = [100 + i * 0.7 for i in range(38)] + [126.2, 126.3, 126.32, 126.33, 126.31]
    rows = _candles(closes)
    advisor = TradeRiskAdvisor()
    advisor.start_trade("recover", {
        "side": "BUY", "entry_price": 100.0, "atr_at_entry": 1.0,
        "native_sl_original_price": 90.0,
    })
    first = advisor.monitor("recover", rows, now=rows[-1]["timestamp"] + 1,
                            timeframe_seconds=180, atr=1.0)
    assert first["warning_level"] < 3
    # Append a strong continuation candle and verify no stale exit recommendation survives.
    continuation = dict(rows[-1])
    continuation["timestamp"] += 180
    continuation["open"] = rows[-1]["close"]
    continuation["close"] += 2.0
    continuation["high"] = continuation["close"] + 0.2
    continuation["low"] = min(continuation["open"], continuation["close"]) - 0.2
    recovered_rows = rows[1:] + [continuation]
    second = advisor.monitor("recover", recovered_rows,
                             now=continuation["timestamp"] + 1,
                             timeframe_seconds=180, atr=1.0)
    assert second["recommendation"] != "THESIS_FAILURE_EXIT"


def test_board_consumes_level2_as_existing_protection_not_direct_exit():
    # The board is an existing single authority; level 2 should invoke only its
    # existing local protection action, never an exchange close order.
    from trade_management_policy import TradeManagementBoard, TradeDecisionType


    board = TradeManagementBoard()
    board.receive_risk_advice({
        "trade_id": "level2", "warning_level": 2,
        "recommendation": "PROTECT_OR_REASSESS",
        "warning_transition": "RAISED",
        "reasons": ["macd_cross_and_tsi_confirm_early_thesis_weakening"],
    }, symbol="BTC/USDT:USDT", side="BUY", price=100.0, roe_pct=1.0)
    decision = board.evaluate({
        "trade_id": "level2", "side": "BUY", "entry": 100.0,
        "current_price": 101.0, "atr": 1.0, "roe": 1.0,
        "remaining_qty": 1.0, "initial_qty": 1.0,
        "profit_mode": "TWO_STAGE_50_50", "be_done": False,
        "execution_unresolved": False, "close_reconciliation_required": False,
        "recovery_hold": False,
    })
    assert decision.action == TradeDecisionType.BREAKEVEN
    assert decision.reason == "risk_advisor_level2_confirmed_momentum_weakening"


def test_board_does_not_close_on_level1_caution():
    from trade_management_policy import TradeManagementBoard, TradeDecisionType

    board = TradeManagementBoard()
    board.receive_risk_advice({
        "trade_id": "level1", "warning_level": 1,
        "recommendation": "CAUTION", "warning_transition": "RAISED",
        "reasons": ["macd_momentum_deceleration_early_warning"],
    }, symbol="BTC/USDT:USDT", side="BUY", price=100.0, roe_pct=-1.0)
    decision = board.evaluate({
        "trade_id": "level1", "side": "BUY", "entry": 100.0,
        "current_price": 99.0, "atr": 1.0, "roe": -1.0,
        "remaining_qty": 1.0, "initial_qty": 1.0,
        "profit_mode": "TWO_STAGE_50_50", "be_done": False,
        "execution_unresolved": False, "close_reconciliation_required": False,
        "recovery_hold": False,
    })
    assert decision.action != TradeDecisionType.FULL_CLOSE
    assert decision.action != TradeDecisionType.THESIS_FAILURE_EXIT
