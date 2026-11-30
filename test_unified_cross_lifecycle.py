import pandas as pd

from ggp_institutional_bridge import _indicator_snapshot, cross_event_id
from roro_confluence import compute_session_vwap


def _frame(closes):
    start = 0
    rows = []
    for i, close in enumerate(closes):
        ts = start + i * 900_000
        rows.append({
            "timestamp": ts,
            "open": float(close),
            "high": float(close) + 0.2,
            "low": float(close) - 0.2,
            "close": float(close),
            "volume": 100.0,
        })
    return pd.DataFrame(rows)


def test_merge_candidates_includes_all_proximity_scanner_symbols_without_promoting_them():
    from ggp_institutional_bridge import merge_candidates

    memory = {
        "ema9_vwap_proximity_scanner": [
            {"symbol": "AAA/USDT:USDT", "direction": "BUY", "cross_any": "BULLISH"},
            {"symbol": "BBB/USDT:USDT", "direction": "SELL", "cross_any": "BEARISH"},
        ]
    }
    merged = merge_candidates(memory)

    assert set(merged) == {"AAA", "BBB"}
    assert merged["AAA"]["exchange_symbol"] == "AAA/USDT:USDT"
    assert merged["BBB"]["exchange_symbol"] == "BBB/USDT:USDT"
    assert "ema9_vwap_proximity_scanner" in merged["AAA"]["sources"]
    # Proximity remains a soft discovery hint; the authoritative analyzer
    # must derive the event from closed OHLCV candles.
    assert merged["AAA"]["sides"] == []
    assert merged["BBB"]["sides"] == []


def test_active_cross_events_reenter_dynamic_analyzer_pool_after_scanner_disappears():
    from ggp_institutional_bridge import _include_active_cross_event_candidates

    for count in (15, 20, 30):
        queue = {}
        for index in range(count):
            symbol = f"COIN{index}/USDT:USDT"
            event_id = f"EMA9VWAP:COIN{index}:BULLISH:{1_700_000_000_000 + index}"
            queue[event_id] = {
                "symbol": f"COIN{index}", "exchange_symbol": symbol, "side": "BUY",
                "decision_state": "WAITING_FOR_RETEST",
                "event_lifecycle_state": "WAITING_FOR_RETEST",
                "cross_candle_timestamp": 1_700_000_000_000 + index,
            }
        # The scanner has returned no symbols on this cycle. Live events must
        # remain candidates and be rotated through the institutional analyzer.
        candidates = _include_active_cross_event_candidates(
            {"cross_event_watchlist": queue}, {}
        )
        assert len(candidates) == count
        assert all("active_cross_event" in item["sources"] for item in candidates.values())
        assert all(item["sides"] == ["BUY"] for item in candidates.values())


def test_update_unified_watchlist_reanalyzes_active_event_without_scanner_candidate(monkeypatch):
    import ggp_institutional_bridge as bridge

    cross_ts = int(__import__("time").time() * 1000) - 900_000
    event_id = bridge.cross_event_id("ETH/USDT:USDT", "BULLISH", cross_ts)
    memory = {
        "cross_event_watchlist": {
            event_id: {
                "event_id": event_id, "cross_event_id": event_id,
                "symbol": "ETH", "exchange_symbol": "ETH/USDT:USDT", "side": "BUY",
                "cross_status": "CONFIRMED", "cross_direction": "BULLISH",
                "cross_candle_timestamp": cross_ts,
                "decision_state": "WAITING_FOR_RETEST",
                "event_lifecycle_state": "WAITING_FOR_RETEST",
                "candidate_quality_score": 70.0,
            }
        },
        "watchlist": {},
    }
    fetched = []

    def fetch_frame(symbol):
        fetched.append(symbol)
        return object()

    def analyze(symbol, side, frame):
        direction = "BULLISH" if side == "BUY" else "BEARISH"
        return {
            "symbol": "ETH", "exchange_symbol": symbol, "side": side,
            "decision_state": "WAITING_FOR_RETEST",
            "entry_status": "WAITING_FOR_RETEST",
            "cross_status": "CONFIRMED" if side == "BUY" else "NONE",
            "cross_direction": direction if side == "BUY" else None,
            "cross_candle_timestamp": cross_ts if side == "BUY" else None,
            "event_id": event_id if side == "BUY" else None,
            "candidate_quality_score": 70.0,
            "location_status": "GOOD",
            "last_update": __import__("time").time(),
            "score": 70.0,
        }

    monkeypatch.setattr(bridge, "analyze_symbol", analyze)
    result = bridge.update_unified_watchlist(
        memory, fetch_frame, max_items=1, batch_size=1
    )

    assert fetched == ["ETH/USDT:USDT"]
    assert "ETH" in result
    assert memory["cross_event_watchlist"][event_id]["event_lifecycle_state"] == "WAITING_FOR_RETEST"
    assert memory["cross_event_watchlist"][event_id]["cross_candle_timestamp"] == cross_ts


def test_terminal_cross_events_are_not_reintroduced_into_dynamic_pool():
    from ggp_institutional_bridge import _include_active_cross_event_candidates

    queue = {
        "active": {
            "symbol": "ACTIVE", "exchange_symbol": "ACTIVE/USDT:USDT", "side": "BUY",
            "decision_state": "WAITING_FOR_CONFIRMATION",
            "event_lifecycle_state": "WAITING_FOR_CONFIRMATION",
        },
        "rejected": {
            "symbol": "REJECTED", "exchange_symbol": "REJECTED/USDT:USDT", "side": "SELL",
            "decision_state": "REJECTED", "event_lifecycle_state": "REJECTED",
        },
        "expired": {
            "symbol": "EXPIRED", "exchange_symbol": "EXPIRED/USDT:USDT", "side": "BUY",
            "decision_state": "EXPIRED", "event_lifecycle_state": "EXPIRED",
        },
        "consumed": {
            "symbol": "CONSUMED", "exchange_symbol": "CONSUMED/USDT:USDT", "side": "BUY",
            "decision_state": "ENTRY_READY", "event_lifecycle_state": "CONSUMED",
        },
    }
    candidates = _include_active_cross_event_candidates(
        {"cross_event_watchlist": queue}, {}
    )
    assert set(candidates) == {"ACTIVE"}


def test_bridge_indicator_snapshot_uses_canonical_session_vwap():
    frame = _frame([100.0] * 60)
    now_ms = 60 * 900_000
    expected = compute_session_vwap(frame, timeframe_seconds=900, now_ms=now_ms)
    snapshot = _indicator_snapshot(frame, now_ms=now_ms)
    assert snapshot["vwap_source"] == "roro_confluence.compute_session_vwap"
    assert snapshot["vwap"] == expected.iloc[-1]
    assert snapshot["quality"] == "FRESH"


def test_bridge_rejects_truncated_latest_utc_session():
    frame = _frame([100.0] * 60)
    # Remove the UTC session-opening candles from the latest session.
    frame["timestamp"] += 86_400_000
    frame = frame.iloc[4:].reset_index(drop=True)
    snapshot = _indicator_snapshot(frame, now_ms=86_400_000 + 60 * 900_000)
    assert snapshot["quality"] == "DATA_UNAVAILABLE"
    assert "invalid_or_truncated_session_vwap" in snapshot["missing"]


def test_cross_event_identity_is_stable_and_directional():
    first = cross_event_id("BTC/USDT:USDT", "bullish", 1_700_000_000_000)
    second = cross_event_id("BTCUSDT", "BULLISH", 1_700_000_000_000)
    assert first == second == "EMA9VWAP:BTC:BULLISH:1700000000000"
    assert cross_event_id("BTCUSDT", "SELL", 1_700_000_000_000) is None
    assert cross_event_id("BTCUSDT", "BEARISH", 1_700_000_000_000) == "EMA9VWAP:BTC:BEARISH:1700000000000"


def test_indicator_snapshot_exposes_cross_lifecycle_fields():
    # A final bearish displacement from a flat sequence produces a closed-candle
    # EMA9/VWAP cross while retaining a valid canonical session snapshot.
    frame = _frame([100.0] * 58 + [102.0, 90.0])
    snapshot = _indicator_snapshot(frame, now_ms=60 * 900_000)
    assert snapshot["cross_status"] == "CONFIRMED"
    assert snapshot["cross_direction"] == "BEARISH"
    assert snapshot["cross_candle_timestamp"] == frame.iloc[-1]["timestamp"]
    assert snapshot["cross_distance"] > 0


def test_location_quality_does_not_require_sweep_mss_or_retest():
    from ggp_institutional_bridge import _evaluate_cross_location

    frame = _frame([100.0] * 60)
    decision = _evaluate_cross_location(frame, "BUY", {
        "price": 100.0,
        "atr": 1.0,
        "order_block": {
            "valid": True, "status": "FRESH", "low": 99.2, "high": 99.8,
            "distance_atr": 0.2,
        },
        "fvg": None,
        "support_resistance": {"supports": [], "resistances": []},
        "golden_zone": {"value_zone": "UNKNOWN"},
        "indicator_snapshot": {"price_vwap_distance_atr": 0.6},
        # No liquidity event, sweep, MSS or retest data is provided.
    })
    assert decision["status"] in {"GOOD", "MODERATE"}
    assert decision["structural_stop"] is not None
    assert decision["universal_sweep_mss_retest_gate"] is False


def test_trade_mode_uses_scalp_by_default_and_trend_only_with_aligned_strength():
    from types import SimpleNamespace
    from ggp_institutional_bridge import _classify_cross_trade_mode

    indicators = {
        "adx": 24.9, "di_plus": 32.0, "di_minus": 12.0,
        "ema9_slope_atr": 0.4,
    }
    assert _classify_cross_trade_mode("BUY", SimpleNamespace(direction="BULLISH"), indicators, 1.1)[0] == "SCALP"
    indicators["adx"] = 25.0
    assert _classify_cross_trade_mode("BUY", SimpleNamespace(direction="BULLISH"), indicators, 1.1)[0] == "TREND"
    assert _classify_cross_trade_mode("BUY", SimpleNamespace(direction="BEARISH"), indicators, 1.1)[0] == "SCALP"
    assert _classify_cross_trade_mode("BUY", SimpleNamespace(direction="BULLISH"), indicators, 0.89)[0] == "SCALP"


def _install_analyzer_stubs(monkeypatch, adx_value):
    from types import SimpleNamespace
    import ggp_institutional_bridge as bridge

    liquidity = SimpleNamespace(event="UNKNOWN", direction="UNKNOWN", level=None, confidence=0, reasons=[])
    context = {
        "price": 100.0, "atr": 1.0,
        "regime": SimpleNamespace(state="BULLISH", direction="BULLISH"),
        "liquidity": liquidity,
        "structure": {"confirmed": False},
        "volume_ratio": 0.9, "volume_confirmed": False,
        "indicator_snapshot": {
            "quality": "FRESH", "cross_status": "CONFIRMED", "cross_direction": "BULLISH",
            "cross_candle_timestamp": 59 * 900_000, "cross_age_bars": 0,
            "cross_age_seconds": 0, "cross_distance": 0.1,
            "ema9": 100.2, "ema50": 99.8, "vwap": 100.0,
            "ema9_slope_atr": 0.3, "price_vwap_distance_atr": 0.2,
            "volume_ratio": 0.9, "vwap_position": "ABOVE",
        },
        "golden_zone": {"score": 20, "value_zone": "UNKNOWN"},
        "order_block": None, "fvg": None,
        "support_resistance": {"status": "UNKNOWN", "supports": [], "resistances": []},
    }

    class _Decision:
        def to_dict(self):
            return {"status": "LOCATION_ONLY", "evidence": []}

    monkeypatch.setattr(bridge, "_build_context", lambda *a, **k: context)
    monkeypatch.setattr(bridge, "_evaluate_cross_location", lambda *a, **k: {
        "status": "GOOD", "distance_atr": 0.2, "structural_stop": 98.8,
        "reason": "confirmed_directional_location", "evidence": ["OB_FRESH"],
        "factor_count": 2, "zone_low": 99.0, "zone_high": 99.8,
    })
    monkeypatch.setattr(bridge, "_dmi_components", lambda *a, **k: {
        "adx": adx_value, "di_plus": 28.0, "di_minus": 12.0, "adx_slope": 1.0,
    })
    monkeypatch.setattr(bridge, "_macd_confirmation_snapshot", lambda frame, side: {
        "status": "ALIGNED", "entry_confirmed": True, "reason": "test_macd_aligned",
        "direction": side, "macd_cross_direction": "BULLISH" if side == "BUY" else "BEARISH",
        "cross_separation_bars": 0, "fast": 9, "slow": 26, "signal": 12,
    })
    monkeypatch.setattr(bridge, "build_intelligence_decision", lambda **k: _Decision())
    monkeypatch.setattr(bridge, "classify_price_pattern", lambda *a, **k: {"stage": "TEST"})


def test_confirmed_cross_is_retained_and_waits_for_a_post_cross_retest(monkeypatch):
    from ggp_institutional_bridge import analyze_symbol

    _install_analyzer_stubs(monkeypatch, 18.0)
    frame = _frame([100.0] * 60)
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    result = analyze_symbol("ETH/USDT:USDT", "BUY", frame, now_ms=now_ms)
    assert result["decision_state"] == "WAITING_FOR_RETEST"
    assert result["setup_type"] == "EMA9_VWAP_CROSS_LOCATION"
    assert result["trade_mode"] == "SCALP"
    assert result["event_id"].startswith("EMA9VWAP:ETH:BULLISH:")
    assert result["retest_status"] in {"NOT_FOUND", "WAITING_FOR_RETEST"}
    assert "ENTRY_REQUIRES_POST_CROSS_RETEST_AND_A_LATER_CLOSED_CANDLE_TRIGGER" in result["evidence"]


def test_base_adx_below_18_rejects_even_when_location_is_good(monkeypatch):
    from ggp_institutional_bridge import analyze_symbol

    _install_analyzer_stubs(monkeypatch, 17.99)
    frame = _frame([100.0] * 60)
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    result = analyze_symbol("ETH/USDT:USDT", "BUY", frame, now_ms=now_ms)
    assert result["decision_state"] == "WAITING_FOR_CONFIRMATION"
    assert result["decision_reason"].startswith("BASE_ADX_BELOW_18_WAITING:")


def test_entry_time_cross_mode_is_latched_over_legacy_looser_trend_heuristic():
    from ggp_profit_brain import RANGE_MODE, TREND_MODE, classify_profit_mode

    strong_looking = {
        "side": "BUY", "regime": "STRONG_TREND", "trade_state": "TREND_RIDE",
        "adx": 24.0, "adx_slope": 1.0, "continuation_probability": 0.80,
        "di_plus": 35.0, "di_minus": 10.0, "volume_ratio": 1.4,
        "momentum_strength": 80.0,
    }
    scalp_mode, _, _ = classify_profit_mode({**strong_looking, "authorized_cross_mode": "SCALP"})
    trend_mode, _, _ = classify_profit_mode({**strong_looking, "authorized_cross_mode": "TREND"})
    assert scalp_mode == RANGE_MODE
    assert trend_mode == TREND_MODE


def test_bridge_adx_and_di_values_follow_gGP_rma_calculation():
    import numpy as np
    from ggp_institutional_bridge import _dmi_components

    frame = _frame(np.linspace(100.0, 113.0, 80))
    high, low, close = frame.high, frame.low, frame.close
    period = 14
    tr = pd.concat([
        (high - low).rename("hl"),
        (high - close.shift(1)).abs().rename("hc"),
        (low - close.shift(1)).abs().rename("lc"),
    ], axis=1).max(axis=1)
    rma = lambda values: values.ewm(alpha=1.0 / period, adjust=False).mean()
    atr = rma(tr) + 1e-9
    up_move, down_move = high.diff(), -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=frame.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=frame.index)
    plus_di = 100.0 * rma(plus_dm) / (atr + 1e-9)
    minus_di = 100.0 * rma(minus_dm) / (atr + 1e-9)
    dx = (abs(plus_di - minus_di) / (plus_di + minus_di + 1e-9)) * 100.0
    expected_adx = rma(dx).bfill().ffill().fillna(0.0).clip(0.0, 100.0)

    actual = _dmi_components(frame)
    assert actual["adx"] == expected_adx.iloc[-1]
    assert actual["di_plus"] == plus_di.iloc[-1]
    assert actual["di_minus"] == minus_di.iloc[-1]


def test_exact_touch_then_separation_is_not_a_confirmed_cross(monkeypatch):
    import ggp_institutional_bridge as bridge

    frame = _frame([100.0] * 60)
    # EMA9 is 100; set prior VWAP exactly equal to EMA9, then below it.
    # Equality followed by separation is not a strict negative-to-positive cross.
    monkeypatch.setattr(
        bridge,
        "compute_session_vwap",
        lambda closed, timeframe_seconds, now_ms=None: pd.Series([101.0] * 58 + [100.0, 99.0], index=closed.index),
    )
    snapshot = _indicator_snapshot(frame, now_ms=60 * 900_000)
    assert snapshot["cross_status"] != "CONFIRMED"
    assert snapshot["cross_direction"] is None


def test_indicator_snapshot_retains_the_same_cross_for_more_than_two_closed_candles(monkeypatch):
    import ggp_institutional_bridge as bridge

    closes = [101.0] * 50 + [99.0, 98.0, 97.0, 96.0, 95.0, 94.0, 93.0]
    frame = _frame(closes)
    monkeypatch.setattr(
        bridge, "compute_session_vwap",
        lambda closed, timeframe_seconds, now_ms=None: pd.Series(100.0, index=closed.index),
    )
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    snapshot = _indicator_snapshot(frame, now_ms=now_ms)
    assert snapshot["cross_status"] == "CONFIRMED"
    assert snapshot["cross_direction"] == "BEARISH"
    assert snapshot["cross_age_bars"] > 2
    assert snapshot["cross_age_bars"] <= snapshot["cross_max_age_bars"] == 24
    assert bridge.CROSS_ENTRY_MAX_AGE_BARS == 24


def _retest_frame(*, confirmed_trigger=True):
    frame = _frame([101.0] * 55 + [101.1, 101.6 if confirmed_trigger else 101.25])
    # Candle 55 actually dips into EMA9 and closes bullishly back above it.
    frame.loc[55, ["open", "high", "low"]] = [100.95, 101.2, 100.85]
    if confirmed_trigger:
        frame.loc[56, ["open", "high", "low"]] = [101.2, 101.7, 101.1]
    else:
        frame.loc[56, ["open", "high", "low", "close"]] = [101.15, 101.32, 101.0, 101.18]
    return frame


def test_retest_and_later_closed_candle_trigger_authorize_setup(monkeypatch):
    import ggp_institutional_bridge as bridge

    frame = _retest_frame(confirmed_trigger=True)
    monkeypatch.setattr(
        bridge, "compute_session_vwap",
        lambda closed, timeframe_seconds, now_ms=None: pd.Series(100.0, index=closed.index),
    )
    event_ts = int(frame.timestamp.iloc[54])
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    result = bridge.evaluate_cross_retest(
        frame, "BUY", event_ts, now_ms=now_ms,
    )
    assert result["status"] == "CONFIRMED"
    assert result["decision_state"] == "ENTRY_READY"
    assert result["retest_type"] in {"EMA9_RETEST", "EMA20_PULLBACK"}
    assert result["retest_timestamp"] < result["confirmation_timestamp"]
    assert result["retest_quality_score"] > 0
    assert result["structural_extreme"] <= frame.low.iloc[55]


def test_retest_without_a_later_breakout_remains_waiting_for_confirmation(monkeypatch):
    import ggp_institutional_bridge as bridge

    frame = _retest_frame(confirmed_trigger=False)
    monkeypatch.setattr(
        bridge, "compute_session_vwap",
        lambda closed, timeframe_seconds, now_ms=None: pd.Series(100.0, index=closed.index),
    )
    event_ts = int(frame.timestamp.iloc[54])
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    result = bridge.evaluate_cross_retest(
        frame, "BUY", event_ts, now_ms=now_ms,
    )
    assert result["status"] == "PENDING_TRIGGER"
    assert result["decision_state"] == "WAITING_FOR_CONFIRMATION"
    assert result["retest_timestamp"] is not None
    assert result["confirmation_timestamp"] is None


def test_retest_cannot_use_the_cross_candle_as_its_own_retest(monkeypatch):
    import ggp_institutional_bridge as bridge

    frame = _retest_frame(confirmed_trigger=True)
    monkeypatch.setattr(
        bridge, "compute_session_vwap",
        lambda closed, timeframe_seconds, now_ms=None: pd.Series(100.0, index=closed.index),
    )
    # Event on the penultimate candle: there is no distinct later retest candle.
    event_ts = int(frame.timestamp.iloc[-2])
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    result = bridge.evaluate_cross_retest(frame, "BUY", event_ts, now_ms=now_ms)
    assert result["status"] == "WAITING_FOR_RETEST"
    assert result["retest_timestamp"] is None


def test_active_cross_retest_queue_includes_waiting_candidates_and_rotates_them():
    from pathlib import Path

    source = Path(__file__).with_name("ggpbot.py").read_text(encoding="utf-8")
    assert '"WAITING_FOR_RETEST"' in source
    assert '"WAITING_FOR_LOCATION"' in source
    assert '"cross_event_watchlist_cursor"' in source
    assert 'fresh_event_id != str(queued_event_id)' in source
    assert 'superseded_by_newer_ema9_vwap_cross' in source
    assert 'cross_event_expired_after_24_closed_candles' in source


def test_final_execution_validator_preserves_original_cross_event_id(monkeypatch):
    import ggp_institutional_bridge as bridge

    frame = _frame([101.0] * 55 + [101.2, 101.1, 101.6])
    frame.loc[56, ["open", "high", "low"]] = [100.95, 101.2, 100.85]
    frame.loc[57, ["open", "high", "low"]] = [101.2, 101.7, 101.1]
    monkeypatch.setattr(
        bridge, "compute_session_vwap",
        lambda closed, timeframe_seconds, now_ms=None: pd.Series([102.0] * 55 + [100.0] * 3, index=closed.index),
    )
    monkeypatch.setattr(bridge, "_dmi_components", lambda *a, **k: {
        "adx": 20.0, "di_plus": 25.0, "di_minus": 12.0, "adx_slope": 1.0,
    })
    monkeypatch.setattr(bridge, "_macd_confirmation_snapshot", lambda frame, side: {
        "status": "ALIGNED", "entry_confirmed": True, "reason": "test_macd_aligned",
        "direction": side, "macd_cross_direction": "BULLISH",
        "cross_separation_bars": 0, "fast": 9, "slow": 26, "signal": 12,
    })
    cross_ts = int(frame.timestamp.iloc[55])
    expected_id = bridge.cross_event_id("ETH/USDT:USDT", "BULLISH", cross_ts)
    result = bridge.validate_cross_retest_event(
        "ETH/USDT:USDT", "BUY", frame,
        {"cross_event_id": expected_id, "setup_type": "EMA9_VWAP_CROSS_LOCATION"},
        now_ms=int(frame.timestamp.iloc[-1]) + 900_000,
    )
    assert result["ready"] is True
    assert result["durable_event_id"] == expected_id
    assert result["cross_event_id"] == expected_id
    assert result["ema9_cross"] == "BULLISH"
    assert result["cross_direction"] == "BULLISH"
    assert result["ema9_cross_timestamp"] == cross_ts
    assert result["cross_candle_timestamp"] == cross_ts
    assert result["retest_timestamp"] < result["confirmation_timestamp"]


def test_execution_boundary_does_not_replace_cross_event_id_with_trigger_identity():
    from pathlib import Path

    source = Path(__file__).with_name("ggpbot.py").read_text(encoding="utf-8")
    assert 'if raw_signal_id and not gate_result.get("cross_event_id")' in source
    assert '_validate_persisted_cross_retest_event(' in source
    assert 'retest_ts <= cross_ts or confirmation_ts <= retest_ts' in source


def test_macd_counter_without_di_confluence_is_soft_not_a_hard_veto(monkeypatch):
    from ggp_institutional_bridge import analyze_symbol
    import ggp_institutional_bridge as bridge

    _install_analyzer_stubs(monkeypatch, 20.0)
    monkeypatch.setattr(bridge, "_macd_confirmation_snapshot", lambda frame, side: {
        "status": "COUNTER", "entry_confirmed": False,
        "current_alignment": "AGAINST_TRADE", "histogram_expanding_against_trade": True,
        "reason": "macd_counter_pressure_without_confirming_di",
        "direction": side, "fast": 9, "slow": 26, "signal": 12,
    })
    # The analyzer stub has DI+ > DI- for BUY, so MACD alone must not veto.
    frame = _frame([100.0] * 60)
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    result = analyze_symbol("ETH/USDT:USDT", "BUY", frame, now_ms=now_ms)
    assert result["decision_state"] == "WAITING_FOR_RETEST"
    assert result["macd"]["entry_confirmed"] is True
    assert result["macd"]["status"] == "COUNTER_SOFT"
    assert result["watchlist_stage"] == "WAITING_FOR_RETEST"


def test_macd_counter_with_expanding_histogram_opposing_di_and_adx_blocks(monkeypatch):
    from ggp_institutional_bridge import analyze_symbol
    import ggp_institutional_bridge as bridge

    _install_analyzer_stubs(monkeypatch, 24.0)
    monkeypatch.setattr(bridge, "_dmi_components", lambda *a, **k: {
        "adx": 24.0, "di_plus": 11.0, "di_minus": 28.0, "adx_slope": 1.2,
    })
    monkeypatch.setattr(bridge, "_macd_confirmation_snapshot", lambda frame, side: {
        "status": "COUNTER", "current_alignment": "AGAINST_TRADE",
        "histogram_expanding_against_trade": True, "macd_score": 8.0,
        "direction": side, "fast": 9, "slow": 26, "signal": 12,
    })
    frame = _frame([100.0] * 60)
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    result = analyze_symbol("ETH/USDT:USDT", "BUY", frame, now_ms=now_ms)
    assert result["decision_state"] == "WAITING_FOR_CONFIRMATION"
    assert result["decision_reason"] == "MACD_DI_CONFIRMED_STRONG_OPPOSING_MOMENTUM"
    assert result["macd"]["entry_gate"] == "BLOCKED_MACD_DI_CONFIRMED_OPPOSITION"
    assert result["watchlist_stage"] == "WAITING_FOR_MACD_DI_CONFLUENCE"



def _macd_reversal_frame(side):
    if side == "BUY":
        closes = [100.0 - i * 0.30 for i in range(50)] + [85.0 + i * 0.35 for i in range(20)]
    else:
        closes = [100.0 + i * 0.30 for i in range(50)] + [115.0 - i * 0.35 for i in range(20)]
    rows = []
    start = 1_700_000_000_000
    for i, close in enumerate(closes):
        rows.append({
            "timestamp": start + i * 900_000,
            "open": float(close), "high": float(close) + 0.5,
            "low": float(close) - 0.5, "close": float(close), "volume": 100.0,
        })
    return pd.DataFrame(rows)


def test_buy_macd_bullish_cross_below_zero_is_detected_before_ema9_vwap_event(monkeypatch):
    import ggp_institutional_bridge as bridge

    frame = _macd_reversal_frame("BUY")
    ema9 = frame.close.ewm(span=9, adjust=False, min_periods=9).mean()
    vwap = ema9.copy()
    vwap.iloc[:56] = ema9.iloc[:56] + 0.5
    vwap.iloc[56:] = ema9.iloc[56:] - 0.5
    monkeypatch.setattr(
        bridge, "compute_session_vwap",
        lambda closed, timeframe_seconds, now_ms=None: vwap.reindex(closed.index),
    )

    result = bridge._macd_confirmation_snapshot(frame, "BUY")
    assert result["macd_cross_direction"] == "BULLISH"
    assert result["cross_zero_line_location"] == "BELOW_ZERO"
    assert result["cross_location_fit"] == "FAVORABLE_EARLY_CROSS"
    assert result["cross_separation_bars"] > 2
    assert result["macd_cross_timestamp"] < result["ema9_vwap_cross_timestamp"]
    assert result["cross_depth_atr"] > 0
    assert result["macd_score"] > 35


def test_sell_macd_bearish_cross_above_zero_is_detected_before_ema9_vwap_event(monkeypatch):
    import ggp_institutional_bridge as bridge

    frame = _macd_reversal_frame("SELL")
    ema9 = frame.close.ewm(span=9, adjust=False, min_periods=9).mean()
    vwap = ema9.copy()
    vwap.iloc[:56] = ema9.iloc[:56] - 0.5
    vwap.iloc[56:] = ema9.iloc[56:] + 0.5
    monkeypatch.setattr(
        bridge, "compute_session_vwap",
        lambda closed, timeframe_seconds, now_ms=None: vwap.reindex(closed.index),
    )

    result = bridge._macd_confirmation_snapshot(frame, "SELL")
    assert result["macd_cross_direction"] == "BEARISH"
    assert result["cross_zero_line_location"] == "ABOVE_ZERO"
    assert result["cross_location_fit"] == "FAVORABLE_EARLY_CROSS"
    assert result["cross_separation_bars"] > 2
    assert result["macd_cross_timestamp"] < result["ema9_vwap_cross_timestamp"]
    assert result["cross_depth_atr"] > 0


def test_market_phase_exposes_trend_range_or_scalp_without_changing_execution_mode():
    from types import SimpleNamespace
    from ggp_institutional_bridge import _classify_cross_market_phase, _classify_cross_trade_mode

    strong = {
        "adx": 27.0, "di_plus": 31.0, "di_minus": 12.0,
        "ema9_slope_atr": 0.4,
    }
    trend_regime = SimpleNamespace(state="TREND_CONTINUATION", direction="BULLISH")
    phase, _, _ = _classify_cross_market_phase("BUY", trend_regime, strong, 1.1)
    execution_mode, _, _ = _classify_cross_trade_mode("BUY", trend_regime, strong, 1.1)
    assert phase == "TREND"
    assert execution_mode == "TREND"

    range_regime = SimpleNamespace(state="RANGE_OR_UNCLEAR", direction="UNKNOWN")
    range_phase, _, _ = _classify_cross_market_phase("BUY", range_regime, {
        "adx": 20.0, "di_plus": 21.0, "di_minus": 20.0, "ema9_slope_atr": 0.01,
    }, 0.8)
    range_mode, _, _ = _classify_cross_trade_mode("BUY", range_regime, {
        "adx": 20.0, "di_plus": 21.0, "di_minus": 20.0, "ema9_slope_atr": 0.01,
    }, 0.8)
    assert range_phase == "RANGE"
    # Runtime execution remains compatible with its existing two-mode sizing contract.
    assert range_mode == "SCALP"


def test_final_execution_validator_blocks_only_macd_di_adverse_confluence(monkeypatch):
    import ggp_institutional_bridge as bridge

    frame = _frame([100.0] * 60)
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    cross_ts = int(frame.timestamp.iloc[55])
    event_id = bridge.cross_event_id("ETH/USDT:USDT", "BULLISH", cross_ts)
    monkeypatch.setattr(bridge, "_indicator_snapshot", lambda *a, **k: {
        "quality": "FRESH", "cross_status": "CONFIRMED",
        "cross_direction": "BULLISH", "cross_candle_timestamp": cross_ts,
        "cross_age_bars": 4, "cross_age_seconds": 3600,
        "ema9": 100.2, "ema50": 99.8, "vwap": 100.0,
        "latest_closed_timestamp": int(frame.timestamp.iloc[-1]),
    })
    monkeypatch.setattr(bridge, "_dmi_components", lambda *a, **k: {
        "adx": 24.0, "di_plus": 11.0, "di_minus": 28.0, "adx_slope": 1.2,
    })
    monkeypatch.setattr(bridge, "_macd_confirmation_snapshot", lambda *a, **k: {
        "status": "COUNTER", "current_alignment": "AGAINST_TRADE",
        "histogram_expanding_against_trade": True, "macd_score": 8.0,
    })
    monkeypatch.setattr(bridge, "evaluate_cross_retest", lambda *a, **k: {
        "status": "CONFIRMED", "retest_type": "EMA9_RETEST",
        "retest_timestamp": cross_ts + 900_000,
        "confirmation_timestamp": cross_ts + 1_800_000,
        "retest_quality_score": 90.0,
    })

    result = bridge.validate_cross_retest_event(
        "ETH/USDT:USDT", "BUY", frame,
        {"cross_event_id": event_id},
        now_ms=now_ms,
    )
    assert result["ready"] is False
    assert result["reason"] == "MACD_DI_CONFIRMED_STRONG_OPPOSING_MOMENTUM"
    assert result["macd"]["strong_counter_pressure"] is True



def test_macd_unavailable_remains_transparent_and_does_not_add_a_quality_bonus():
    from ggp_institutional_bridge import _apply_macd_entry_policy

    result = _apply_macd_entry_policy({
        "status": "UNAVAILABLE", "entry_confirmed": True, "macd_score": 0.0,
        "reason": "macd_insufficient_or_invalid_closed_data",
    }, "BUY", {"adx": 22.0, "adx_slope": 1.0, "di_plus": 25.0, "di_minus": 12.0})
    assert result["entry_confirmed"] is True
    assert result["entry_gate"] == "SOFT_UNAVAILABLE_NO_MACD_BONUS"
    assert result["entry_gate_reason"] == "macd_data_unavailable_no_quality_bonus_existing_gates_remain"
    assert result["macd_score"] == 0.0


def test_opposing_macd_and_di_do_not_block_when_adx_is_fading():
    from ggp_institutional_bridge import _apply_macd_entry_policy

    result = _apply_macd_entry_policy({
        "status": "COUNTER", "current_alignment": "AGAINST_TRADE",
        "histogram_expanding_against_trade": True, "macd_score": 5.0,
    }, "BUY", {"adx": 24.0, "adx_slope": -0.4, "di_plus": 11.0, "di_minus": 28.0})
    assert result["strong_counter_pressure"] is False
    assert result["entry_confirmed"] is True
    assert result["entry_gate"] == "SOFT_PASS_NO_STRONG_OPPOSITION"


def test_explicit_range_regime_cannot_be_authorized_as_trend_mode():
    from types import SimpleNamespace
    from ggp_institutional_bridge import _classify_cross_trade_mode, _classify_cross_market_phase

    regime = SimpleNamespace(state="RANGE_CHOP", direction="BULLISH")
    indicators = {
        "adx": 29.0, "di_plus": 34.0, "di_minus": 12.0,
        "ema9_slope_atr": 0.5,
    }
    phase, _, _ = _classify_cross_market_phase("BUY", regime, indicators, 1.4)
    mode, _, _ = _classify_cross_trade_mode("BUY", regime, indicators, 1.4)
    assert phase == "RANGE"
    assert mode == "SCALP"


def test_buy_bullish_macd_cross_above_zero_blocks_late_entry():
    from ggp_institutional_bridge import _apply_macd_entry_policy

    result = _apply_macd_entry_policy({
        "status": "ALIGNED_EXPANDING", "macd_cross_direction": "BULLISH",
        "cross_zero_line_location": "ABOVE_ZERO", "cross_location_fit": "LATE_CROSS",
        "current_alignment": "WITH_TRADE", "histogram_expanding_with_trade": True,
        "macd_score": 70.0,
    }, "BUY", {"adx": 27.0, "adx_slope": 0.8, "di_plus": 29.0, "di_minus": 14.0})

    assert result["late_macd_cross"] is True
    assert result["entry_blocked"] is True
    assert result["entry_confirmed"] is False
    assert result["entry_gate"] == "BLOCKED_MACD_LATE_CROSS"
    assert result["status"] == "LATE_CROSS_BLOCKED"


def test_sell_bearish_macd_cross_below_zero_blocks_late_entry():
    from ggp_institutional_bridge import _apply_macd_entry_policy

    result = _apply_macd_entry_policy({
        "status": "ALIGNED_EXPANDING", "macd_cross_direction": "BEARISH",
        "cross_zero_line_location": "BELOW_ZERO", "cross_location_fit": "LATE_CROSS",
        "current_alignment": "WITH_TRADE", "histogram_expanding_with_trade": True,
        "macd_score": 70.0,
    }, "SELL", {"adx": 27.0, "adx_slope": 0.8, "di_plus": 14.0, "di_minus": 29.0})

    assert result["late_macd_cross"] is True
    assert result["entry_blocked"] is True
    assert result["entry_gate"] == "BLOCKED_MACD_LATE_CROSS"


def test_favorable_early_macd_cross_remains_eligible():
    from ggp_institutional_bridge import _apply_macd_entry_policy

    result = _apply_macd_entry_policy({
        "status": "FAVORABLE_EARLY_CROSS", "macd_cross_direction": "BULLISH",
        "cross_zero_line_location": "BELOW_ZERO",
        "cross_location_fit": "FAVORABLE_EARLY_CROSS",
        "current_alignment": "WITH_TRADE", "histogram_expanding_with_trade": True,
        "macd_score": 80.0,
    }, "BUY", {"adx": 23.0, "adx_slope": 0.5, "di_plus": 28.0, "di_minus": 12.0})

    assert result["late_macd_cross"] is False
    assert result["entry_blocked"] is False
    assert result["entry_confirmed"] is True


def test_macd_without_recent_cross_is_not_misclassified_as_late():
    from ggp_institutional_bridge import _apply_macd_entry_policy

    result = _apply_macd_entry_policy({
        "status": "MIXED", "macd_cross_direction": None,
        "cross_location_fit": "NO_RECENT_CROSS", "macd_score": 0.0,
    }, "BUY", {"adx": 22.0, "adx_slope": 0.2, "di_plus": 25.0, "di_minus": 13.0})

    assert result["late_macd_cross"] is False
    assert result["entry_blocked"] is False


def test_final_execution_validator_blocks_late_macd_cross_even_after_valid_retest(monkeypatch):
    import ggp_institutional_bridge as bridge

    frame = _frame([100.0] * 60)
    now_ms = int(frame.timestamp.iloc[-1]) + 900_000
    cross_ts = int(frame.timestamp.iloc[55])
    event_id = bridge.cross_event_id("ETH/USDT:USDT", "BULLISH", cross_ts)
    monkeypatch.setattr(bridge, "_indicator_snapshot", lambda *a, **k: {
        "quality": "FRESH", "cross_status": "CONFIRMED",
        "cross_direction": "BULLISH", "cross_candle_timestamp": cross_ts,
        "cross_age_bars": 4, "cross_age_seconds": 3600,
        "ema9": 100.2, "ema50": 99.8, "vwap": 100.0,
        "latest_closed_timestamp": int(frame.timestamp.iloc[-1]),
    })
    monkeypatch.setattr(bridge, "_dmi_components", lambda *a, **k: {
        "adx": 24.0, "di_plus": 25.0, "di_minus": 12.0, "adx_slope": 0.5,
    })
    monkeypatch.setattr(bridge, "_macd_confirmation_snapshot", lambda *a, **k: {
        "status": "ALIGNED_EXPANDING", "macd_cross_direction": "BULLISH",
        "cross_location_fit": "LATE_CROSS", "cross_zero_line_location": "ABOVE_ZERO",
        "current_alignment": "WITH_TRADE", "histogram_expanding_with_trade": True,
        "macd_score": 70.0,
    })
    monkeypatch.setattr(bridge, "evaluate_cross_retest", lambda *a, **k: {
        "status": "CONFIRMED", "retest_type": "EMA9_RETEST",
        "retest_timestamp": cross_ts + 900_000,
        "confirmation_timestamp": cross_ts + 1_800_000,
        "retest_quality_score": 90.0,
    })

    result = bridge.validate_cross_retest_event(
        "ETH/USDT:USDT", "BUY", frame, {"cross_event_id": event_id},
        now_ms=now_ms,
    )
    assert result["ready"] is False
    assert result["reason"] == "MACD_LATE_CROSS_LOCATION"
    assert result["macd"]["entry_gate"] == "BLOCKED_MACD_LATE_CROSS"


def _prepare_safe_entry_state(monkeypatch, ggpbot):
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", False)
    monkeypatch.setattr(ggpbot, "RECOVERY_BLOCK_ENTRIES", False)
    monkeypatch.setitem(ggpbot.MEMORY, "position_status", "FLAT")
    for key, value in {
        "open": False, "recovery_hold": False, "execution_unresolved": False,
        "close_reconciliation_required": False, "entry_submission_in_progress": False,
    }.items():
        monkeypatch.setitem(ggpbot.STATE, key, value)
    ggpbot._ENTRY_AUTH_CONTEXT.authorization = None


def test_open_position_rejects_direct_call_without_one_shot_execute_entry_authorization(monkeypatch):
    import ggpbot

    _prepare_safe_entry_state(monkeypatch, ggpbot)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "normalize_symbol", lambda value: str(value).upper())
    service_calls = []
    monkeypatch.setattr(ggpbot, "TradeExecutionService",
                        lambda *a, **k: service_calls.append("constructed"))
    result = ggpbot.open_position("BUY", 1.0, "SOL/USDT:USDT", stop_loss=90.0,
                                  trade_id="direct-bypass-test")
    assert result is None
    assert service_calls == []
    assert ggpbot._ACTIVE_TRADE is False


def test_open_position_consumes_matching_fresh_authorization_and_reaches_verified_service(monkeypatch):
    from types import SimpleNamespace
    import ggpbot
    from bingx_execution import ExecutionState, PositionMode

    _prepare_safe_entry_state(monkeypatch, ggpbot)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "normalize_symbol", lambda value: str(value).upper())
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "safe_api_call", lambda fn, *a, **k: fn(*a, **k))
    monkeypatch.setattr(ggpbot, "dynamic_spread_tolerance", lambda _symbol: 1000.0)
    monkeypatch.setattr(ggpbot, "get_spread_bps", lambda _symbol: 0.0)

    class Exchange:
        def market(self, _symbol):
            return {"contractSize": 1.0}
        def amount_to_precision(self, _symbol, amount):
            return str(amount)
        def fetch_balance(self):
            return {"free": {"USDT": 1000.0}}
        def fetch_ticker(self, _symbol):
            return {"last": 100.0}

    monkeypatch.setattr(ggpbot, "ex", Exchange())
    service_calls = []

    class VerifiedService:
        def __init__(self, *_args, **_kwargs):
            pass
        def submit_market_entry(self, **kwargs):
            service_calls.append(kwargs)
            return SimpleNamespace(
                state=ExecutionState.FILLED, filled_qty=1.0, remaining_qty=0.0,
                average_fill_price=100.0, exchange_order_id="entry-verified",
                client_order_id="client-verified", position_mode=PositionMode.HEDGE.value,
                position_side="LONG", trade_id="authorized-test",
                raw_order={"id": "entry-verified"},
            )
        def place_and_verify_native_stop(self, **_kwargs):
            return "native-sl-verified"

    monkeypatch.setattr(ggpbot, "TradeExecutionService", VerifiedService)
    auth = {
        "source": "EXECUTE_ENTRY", "symbol": "BTC/USDT:USDT",
        "side": "BUY", "trade_id": "authorized-test",
        "issued_at": __import__("time").time(), "consumed": False,
    }
    ggpbot._ENTRY_AUTH_CONTEXT.authorization = auth
    try:
        order = ggpbot.open_position("BUY", 1.0, "BTC/USDT:USDT", stop_loss=95.0,
                                     trade_id="authorized-test", management_state={"trade_id": "authorized-test"})
        assert order is not None
        assert order["id"] == "entry-verified"
        assert order["filled"] == 1.0
        assert order["native_sl_verified"] is True
        assert len(service_calls) == 1
        assert service_calls[0]["trade_id"] == "authorized-test"
        assert auth["consumed"] is True
        assert ggpbot._ACTIVE_TRADE is True
        assert ggpbot.STATE["entry_submission_in_progress"] is True
    finally:
        ggpbot._ENTRY_AUTH_CONTEXT.authorization = None
        ggpbot.STATE["entry_submission_in_progress"] = False
        ggpbot._ACTIVE_TRADE = False


def test_pre_submission_rejection_without_exchange_order_id_releases_entry_reservation(monkeypatch):
    from types import SimpleNamespace
    import ggpbot
    from bingx_execution import ExecutionState

    _prepare_safe_entry_state(monkeypatch, ggpbot)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "normalize_symbol", lambda value: str(value).upper())
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "safe_api_call", lambda fn, *a, **k: fn(*a, **k))
    monkeypatch.setattr(ggpbot, "dynamic_spread_tolerance", lambda _symbol: 1000.0)
    monkeypatch.setattr(ggpbot, "get_spread_bps", lambda _symbol: 0.0)

    class Exchange:
        def market(self, _symbol):
            return {"contractSize": 1.0}
        def amount_to_precision(self, _symbol, amount):
            return str(amount)
        def fetch_balance(self):
            return {"free": {"USDT": 1000.0}}
        def fetch_ticker(self, _symbol):
            return {"last": 100.0}

    monkeypatch.setattr(ggpbot, "ex", Exchange())

    class RejectedBeforeSubmission:
        def __init__(self, *_args, **_kwargs):
            pass
        def submit_market_entry(self, **_kwargs):
            return SimpleNamespace(
                state=ExecutionState.REJECTED, client_order_id="client-rejected",
                exchange_order_id=None, reason="leverage validation failed",
            )

    monkeypatch.setattr(ggpbot, "TradeExecutionService", RejectedBeforeSubmission)
    ggpbot._ENTRY_AUTH_CONTEXT.authorization = {
        "source": "EXECUTE_ENTRY", "symbol": "BTC/USDT:USDT", "side": "BUY",
        "trade_id": "pre-submit-reject", "issued_at": __import__("time").time(),
        "consumed": False,
    }
    try:
        assert ggpbot.open_position("BUY", 1.0, "BTC/USDT:USDT", stop_loss=95.0,
                                    trade_id="pre-submit-reject") is None
        assert ggpbot.STATE["recovery_hold"] is False
        assert ggpbot.STATE["execution_unresolved"] is False
        assert ggpbot.RECOVERY_BLOCK_ENTRIES is False
        assert ggpbot.STATE["entry_submission_in_progress"] is False
        assert ggpbot._ACTIVE_TRADE is False
    finally:
        ggpbot._ENTRY_AUTH_CONTEXT.authorization = None


def test_interrupted_market_submission_is_fenced_as_uncertain(monkeypatch):
    import pytest
    import ggpbot

    _prepare_safe_entry_state(monkeypatch, ggpbot)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "normalize_symbol", lambda value: str(value).upper())
    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "safe_api_call", lambda fn, *a, **k: fn(*a, **k))
    monkeypatch.setattr(ggpbot, "dynamic_spread_tolerance", lambda _symbol: 1000.0)
    monkeypatch.setattr(ggpbot, "get_spread_bps", lambda _symbol: 0.0)

    class Exchange:
        def market(self, _symbol):
            return {"contractSize": 1.0}
        def amount_to_precision(self, _symbol, amount):
            return str(amount)
        def fetch_balance(self):
            return {"free": {"USDT": 1000.0}}
        def fetch_ticker(self, _symbol):
            return {"last": 100.0}

    class InterruptedService:
        def __init__(self, *_args, **_kwargs):
            pass
        def submit_market_entry(self, **_kwargs):
            raise KeyboardInterrupt("simulated interruption during MARKET submission")

    monkeypatch.setattr(ggpbot, "ex", Exchange())
    monkeypatch.setattr(ggpbot, "TradeExecutionService", InterruptedService)
    ggpbot._ENTRY_AUTH_CONTEXT.authorization = {
        "source": "EXECUTE_ENTRY", "symbol": "BTC/USDT:USDT", "side": "BUY",
        "trade_id": "interrupted-entry", "issued_at": __import__("time").time(),
        "consumed": False,
    }
    try:
        with pytest.raises(KeyboardInterrupt, match="simulated interruption"):
            ggpbot.open_position("BUY", 1.0, "BTC/USDT:USDT", stop_loss=95.0,
                                 trade_id="interrupted-entry")
        assert ggpbot.STATE["execution_unresolved"] is True
        assert ggpbot.STATE["recovery_hold"] is True
        assert ggpbot.RECOVERY_BLOCK_ENTRIES is True
        assert ggpbot.STATE["entry_submission_in_progress"] is False
        assert ggpbot._ACTIVE_TRADE is True
    finally:
        ggpbot._ENTRY_AUTH_CONTEXT.authorization = None
        ggpbot.RECOVERY_BLOCK_ENTRIES = False
        ggpbot._ACTIVE_TRADE = False


def test_entry_authorization_cannot_be_borrowed_by_another_thread(monkeypatch):
    import threading
    import ggpbot

    _prepare_safe_entry_state(monkeypatch, ggpbot)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "normalize_symbol", lambda value: str(value).upper())
    auth = {
        "source": "EXECUTE_ENTRY", "symbol": "SOL/USDT:USDT",
        "side": "BUY", "trade_id": "thread-isolation",
        "issued_at": __import__("time").time(), "consumed": False,
    }
    ggpbot._ENTRY_AUTH_CONTEXT.authorization = auth
    result = []
    worker = threading.Thread(
        target=lambda: result.append(
            ggpbot.open_position("BUY", 1.0, "SOL/USDT:USDT",
                                 stop_loss=90.0, trade_id="thread-isolation")
        )
    )
    try:
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive(), "entry worker did not finish"
        assert result == [None]
        assert auth["consumed"] is False
        assert ggpbot._ACTIVE_TRADE is False
    finally:
        ggpbot._ENTRY_AUTH_CONTEXT.authorization = None


def test_open_position_checks_active_trade_lock_before_authorization_guard(monkeypatch):
    import ggpbot

    _prepare_safe_entry_state(monkeypatch, ggpbot)
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", True)
    messages = []
    monkeypatch.setattr(ggpbot, "log_execution", lambda message, *a, **k: messages.append(str(message)))
    assert ggpbot.open_position("BUY", 1.0, "BTC/USDT:USDT") is None
    assert ggpbot._ACTIVE_TRADE is True
    assert any("[ENTRY_LOCKED]" in message for message in messages)

