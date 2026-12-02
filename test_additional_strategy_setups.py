import numpy as np
import pandas as pd

from roro_additional_setups import EarlyExpansionEngine, RangeLiquidityEngine
from roro_institutional import StructuralStopLossEngine
from roro_institutional import (
    ContinuationEngine,
    DecisionState,
    InstitutionalDecision,
    UnifiedEntryAuthority,
    confirmed_ema9_session_vwap_cross,
    cross_precedes_retest,
)


def _flat_frame(n=250):
    ts = np.arange(n, dtype=np.int64) * 900_000 + 1_700_000_000_000
    close = np.full(n, 100.0)
    return pd.DataFrame({
        "timestamp": ts,
        "open": close.copy(),
        "high": close + 0.1,
        "low": close - 0.1,
        "close": close.copy(),
        "volume": np.full(n, 1000.0),
    })


def test_early_expansion_fails_closed_without_a_real_compression_breakout_sequence():
    result = EarlyExpansionEngine().analyze("BTC", "BUY", _flat_frame())
    assert result.state != DecisionState.ENTRY_READY.value
    assert result.reason == "prior_compression_not_confirmed"


def test_range_liquidity_never_bypasses_habiba_adx_floor():
    result = RangeLiquidityEngine().analyze("BTC", "BUY", _flat_frame())
    assert result.state == DecisionState.REJECTED.value
    assert result.reason in {"universal_adx_minimum_not_met", "atr_unavailable"}


def test_trend_continuation_requires_enough_history_for_ema200():
    result = ContinuationEngine().analyze("BTC", "BUY", _flat_frame(199))
    assert result.state == DecisionState.REJECTED.value
    assert result.reason == "insufficient_closed_data_for_ema200"


def test_unified_authority_accepts_additional_setup_without_a_parallel_authority():
    authority = UnifiedEntryAuthority()
    reversal = InstitutionalDecision(
        DecisionState.REJECTED.value, "LIQUIDITY_SWEEP_REVERSAL", "BUY", "not_ready"
    )
    continuation = InstitutionalDecision(
        DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", "BUY", "not_ready"
    )
    expansion = InstitutionalDecision(
        DecisionState.ENTRY_READY.value, "EARLY_EXPANSION_RETEST", "BUY",
        "confirmed", ("compression", "breakout", "retest"), (), "expansion-event",
        123, 99.0, 98.0, 82.0,
    )
    selected = authority.decide(reversal, continuation, additional_candidates=(expansion,))
    assert selected is expansion
    assert authority.consume("expansion-event") is True
    assert authority.decide(reversal, continuation, additional_candidates=(expansion,)).reason == "duplicate_event"


def _expansion_frame():
    n = 250
    ts = np.arange(n, dtype=np.int64) * 900_000 + 1_700_000_000_000
    close = np.full(n, 100.0)
    for i in range(220):
        close[i] = 100.0 + 0.5 * np.sin(i * 1.1)
    for i in range(220, 238):
        close[i] = 100.0 + 0.015 * np.sin(i * 1.2)
    open_ = np.r_[close[0], close[:-1]].copy()
    high = np.maximum(open_, close) + 0.03
    low = np.minimum(open_, close) - 0.03
    volume = np.full(n, 1000.0)

    # A closed bullish displacement after compression.
    open_[238], close[238], high[238], low[238], volume[238] = 100.0, 104.0, 104.05, 99.98, 2000.0
    for i in range(239, 246):
        open_[i], close[i], high[i], low[i], volume[i] = 101.0, 101.0, 101.05, 100.95, 1000.0
    for i in range(246, n):
        open_[i], close[i], high[i], low[i], volume[i] = 100.2, 100.2, 100.25, 100.15, 1000.0
    # Retest the breakout level into the bullish institutional zone eight bars later.
    open_[246], close[246], high[246], low[246], volume[246] = 100.15, 100.2, 100.3, 100.0, 1100.0
    # Final closed directional trigger within three candles of the retest.
    open_[-1], close[-1], high[-1], low[-1], volume[-1] = 100.2, 100.4, 100.45, 100.18, 1100.0
    return pd.DataFrame({
        "timestamp": ts, "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    })


def _bullish_ob_context(frame):
    return {
        "timeframe_ms": 900_000,
        "order_block": {
            "low": 100.05, "high": 100.25, "direction": "BULLISH",
            "zone_definition": "BULLISH_LOW_TO_OPEN", "strength": 7.0,
            "impulse_timestamp": int(frame.timestamp.iloc[220]),
        },
    }


def test_early_expansion_requires_institutional_zone_retest_and_confirms_valid_sequence():
    frame = _expansion_frame()
    result = EarlyExpansionEngine().analyze(
        "BTC", "BUY", frame, context=_bullish_ob_context(frame)
    )
    assert result.state == DecisionState.ENTRY_READY.value
    assert any(e.startswith("institutional_zone_retest:ORDER_BLOCK") for e in result.evidence)
    assert any(e.startswith("retested_zone_bounds:") for e in result.evidence)
    assert any(e.startswith("retest_timestamp:") for e in result.evidence)
    assert result.structural_stop < 100.05


def test_early_expansion_does_not_authorize_breakout_retest_without_institutional_location():
    result = EarlyExpansionEngine().analyze("BTC", "BUY", _expansion_frame(), context={})
    assert result.state == DecisionState.WAITING_FOR_RETEST.value
    assert result.reason == "fresh_institutional_zone_unavailable"


def test_early_expansion_excludes_the_current_unclosed_candle():
    frame = _expansion_frame()
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000 - 1
    result = EarlyExpansionEngine().analyze(
        "BTC", "BUY", frame, now_ms=now_ms, context=_bullish_ob_context(frame)
    )
    assert result.state != DecisionState.ENTRY_READY.value


def test_structural_stop_is_outside_wick_with_volatility_buffer_for_both_sides():
    buy_stop, buy_reason = StructuralStopLossEngine.calculate("BUY", "TEST", 100.0, 99.7, 1.0)
    sell_stop, sell_reason = StructuralStopLossEngine.calculate("SELL", "TEST", 100.0, 100.3, 1.0)
    assert buy_stop == 99.4
    assert sell_stop == 100.6
    assert "buffer_atr=0.300" in buy_reason
    assert "buffer_atr=0.300" in sell_reason


def test_structural_stop_rejects_a_level_inside_the_atr_noise_band():
    stop, reason = StructuralStopLossEngine.calculate("BUY", "TEST", 100.0, 99.9, 1.0)
    assert stop is None
    assert reason == "stop_inside_atr_noise_band"


def test_structural_stop_respects_tick_rounding_and_risk_cap():
    buy_stop, _ = StructuralStopLossEngine.calculate(
        "BUY", "TEST", 100.0, 99.7, 1.0, tick_size=0.1
    )
    rejected, reason = StructuralStopLossEngine.calculate(
        "BUY", "TEST", 100.0, 99.0, 1.0, max_risk_pct=0.5
    )
    assert buy_stop == 99.4
    assert rejected is None
    assert reason == "structural_risk_exceeds_limit"


def _cross_frame(side="BUY", n=60, cross_idx=48):
    ts = np.arange(n, dtype=np.int64) * 900_000 + 1_700_006_400_000
    close = np.full(n, 100.0)
    close[cross_idx:] = 101.0 if side == "BUY" else 99.0
    return pd.DataFrame({
        "timestamp": ts, "open": close.copy(), "high": close.copy(),
        "low": close.copy(), "close": close.copy(), "volume": np.full(n, 1000.0),
    })


def test_ema9_session_vwap_cross_gate_confirms_closed_bullish_and_bearish_crosses():
    bullish = confirmed_ema9_session_vwap_cross(_cross_frame("BUY"), "BUY")
    bearish = confirmed_ema9_session_vwap_cross(_cross_frame("SELL"), "SELL")
    assert bullish["confirmed"] is True
    assert bearish["confirmed"] is True
    assert bullish["source"] == "OHLC4"
    assert bullish["session_anchor"] == "UTC_00:00"
    assert bullish["cross_age_bars"] <= 12


def test_ema9_session_vwap_cross_gate_rejects_stale_cross_events():
    result = confirmed_ema9_session_vwap_cross(
        _cross_frame("BUY", n=80, cross_idx=48), "BUY", max_age_bars=12
    )
    assert result["confirmed"] is False
    assert result["reason"] == "no_recent_closed_ema9_session_vwap_cross"


def test_ema9_session_vwap_cross_gate_rejects_wrong_side_and_invalid_side():
    wrong_side = confirmed_ema9_session_vwap_cross(_cross_frame("BUY"), "SELL")
    invalid = confirmed_ema9_session_vwap_cross(_cross_frame("BUY"), "HOLD")
    assert wrong_side["confirmed"] is False
    assert invalid["reason"] == "invalid_side"


def test_unified_authority_exposes_consumed_cross_event_for_no_reuse():
    authority = UnifiedEntryAuthority()
    assert authority.consume("ema-vwap-event") is True
    assert authority.is_consumed("ema-vwap-event") is True
    assert authority.consume("ema-vwap-event") is False


def _range_sweep_frame(side="BUY"):
    n = 100
    ts = np.arange(n, dtype=np.int64) * 900_000 + 1_700_006_400_000
    i = np.arange(n)
    close = 100.0 + 0.01 * i + 0.6 * np.sin(i * 2.0 * np.pi / 16.0)
    open_ = np.r_[close[0], close[:-1]].copy()
    high = np.maximum(open_, close) + 0.08
    low = np.minimum(open_, close) - 0.08
    volume = np.full(n, 1000.0)
    if side == "BUY":
        boundary = float(np.min(low[-21:-1]))
        open_[-1] = boundary + 0.25
        low[-1] = boundary - 0.20
        close[-1] = boundary + 0.15
        high[-1] = boundary + 0.30
    else:
        boundary = float(np.max(high[-21:-1]))
        open_[-1] = boundary - 0.25
        high[-1] = boundary + 0.20
        close[-1] = boundary - 0.15
        low[-1] = boundary - 0.30
    frame = pd.DataFrame({
        "timestamp": ts, "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    })
    return frame, boundary


def _range_location_context(frame, boundary, side):
    zone = {
        "low": boundary - 0.05, "high": boundary + 0.05,
        "type": "SUPPORT" if side == "BUY" else "RESISTANCE",
        "status": "CONFIRMED", "strength": 6.0,
        "confirmed_at_timestamp": int(frame.timestamp.iloc[-10]),
    }
    return {
        "timeframe_ms": 900_000,
        "support_resistance": {
            "supports": [zone] if side == "BUY" else [],
            "resistances": [zone] if side == "SELL" else [],
        },
    }


def test_range_liquidity_confirms_bullish_and_bearish_sweeps_at_aligned_sr_zones():
    for side in ("BUY", "SELL"):
        frame, boundary = _range_sweep_frame(side)
        result = RangeLiquidityEngine().analyze(
            "BTC", side, frame,
            context=_range_location_context(frame, boundary, side),
        )
        assert result.state == DecisionState.ENTRY_READY.value
        assert any("institutional_location_confirmation:" in e for e in result.evidence)
        assert any(e.startswith("retested_zone_bounds:") for e in result.evidence)
        assert any(e.startswith("retest_timestamp:") for e in result.evidence)
        if side == "BUY":
            assert result.structural_stop < float(frame.low.iloc[-1])
        else:
            assert result.structural_stop > float(frame.high.iloc[-1])


def test_range_liquidity_does_not_authorize_sweep_without_institutional_location():
    frame, _ = _range_sweep_frame("BUY")
    result = RangeLiquidityEngine().analyze("BTC", "BUY", frame, context={})
    assert result.state == DecisionState.WAITING_FOR_CONFIRMATION.value
    assert result.reason == "institutional_location_confirmation_missing"


def test_ema9_vwap_session_reset_is_not_misclassified_as_a_real_cross():
    n = 24
    session_start = 1_700_006_400_000
    timestamps = np.arange(n, dtype=np.int64) * 900_000 + session_start - 12 * 900_000
    close = np.full(n, 100.0)
    close[:9] = 101.0
    frame = pd.DataFrame({
        "timestamp": timestamps, "open": close.copy(), "high": close.copy(),
        "low": close.copy(), "close": close.copy(), "volume": np.full(n, 1000.0),
    })
    result = confirmed_ema9_session_vwap_cross(frame, "BUY", max_age_bars=12)
    assert result["confirmed"] is False
    assert result["reason"] == "no_recent_closed_ema9_session_vwap_cross"


def test_early_expansion_expires_when_breakout_is_older_than_twelve_closed_candles():
    frame = _expansion_frame()
    extra_ts = int(frame.timestamp.iloc[-1]) + np.arange(1, 14, dtype=np.int64) * 900_000
    extra = pd.DataFrame({
        "timestamp": extra_ts, "open": np.full(13, 100.4),
        "high": np.full(13, 100.45), "low": np.full(13, 100.35),
        "close": np.full(13, 100.4), "volume": np.full(13, 1000.0),
    })
    extended = pd.concat([frame, extra], ignore_index=True)
    result = EarlyExpansionEngine().analyze(
        "BTC", "BUY", extended, context=_bullish_ob_context(frame)
    )
    assert result.state == DecisionState.EXPIRED.value
    assert result.reason == "expansion_breakout_window_expired"


def test_early_expansion_rejects_retest_after_eight_bar_window():
    frame = _expansion_frame()
    frame.loc[246, ["open", "high", "low", "close", "volume"]] = [101.0, 101.05, 100.95, 101.0, 1000.0]
    frame.loc[247, ["open", "high", "low", "close", "volume"]] = [100.15, 100.3, 100.0, 100.2, 1100.0]
    result = EarlyExpansionEngine().analyze(
        "BTC", "BUY", frame, context=_bullish_ob_context(frame)
    )
    assert result.state == DecisionState.WAITING_FOR_RETEST.value
    assert result.reason == "breakout_retest_not_at_institutional_zone"


def test_early_expansion_expires_trigger_more_than_three_bars_after_retest():
    frame = _expansion_frame()
    frame.loc[245, ["open", "high", "low", "close", "volume"]] = [100.15, 100.3, 100.0, 100.2, 1100.0]
    frame.loc[246, ["open", "high", "low", "close", "volume"]] = [100.2, 100.25, 100.15, 100.2, 1000.0]
    result = EarlyExpansionEngine().analyze(
        "BTC", "BUY", frame, context=_bullish_ob_context(frame)
    )
    assert result.state == DecisionState.EXPIRED.value
    assert result.reason == "post_breakout_retest_trigger_expired"


def test_ema9_vwap_cross_must_precede_or_match_the_structural_retest():
    assert cross_precedes_retest(100, 100)
    assert cross_precedes_retest(100, 200)
    assert cross_precedes_retest(200, 200)
    assert cross_precedes_retest(0, 100) is False
    assert cross_precedes_retest(200, 100) is False
    assert cross_precedes_retest(None, 100) is False



def test_range_liquidity_requires_the_sweep_rejection_candle_to_touch_the_institutional_zone():
    frame, boundary = _range_sweep_frame("BUY")
    context = _range_location_context(frame, boundary, "BUY")
    # Keep the zone close enough to match the range boundary, but outside the
    # actual rejection candle's high/low. Proximity alone must not authorize entry.
    context["support_resistance"]["supports"][0]["low"] = boundary + 0.31
    context["support_resistance"]["supports"][0]["high"] = boundary + 0.34
    result = RangeLiquidityEngine().analyze("BTC", "BUY", frame, context=context)
    assert result.state == DecisionState.WAITING_FOR_CONFIRMATION.value
    assert result.reason == "institutional_zone_not_touched"

# CI validation branch marker for the PR #84 institutional zone-first regression.
