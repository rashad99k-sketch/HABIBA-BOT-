import math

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
    assert evidence["macd_converging"] is True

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
    assert "macd_signal_convergence_early_warning" in advice["reasons"]


def test_single_ema9_touch_is_not_confirmed_breakdown():
    closes = [100 + i * 0.5 for i in range(42)]
    # One final close just below EMA9: test/pending, not a two-close breakdown.
    closes[-1] = closes[-2] - 0.05
    rows = _candles(closes)
    evidence = _indicator_evidence(rows, "BUY", 1.0)
    assert evidence["ema9_adverse_closes"] == 1
    assert evidence["ema9_state"] in {"EMA9_TEST_PENDING", "EMA9_TEST_OR_SINGLE_CLOSE"}
    assert evidence["ema9_state"] != "EMA9_BREAKDOWN"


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
