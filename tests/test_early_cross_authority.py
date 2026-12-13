import numpy as np
import pandas as pd

import early_cross_authority as authority
from early_cross_ranking import rank_early_cross_candidate
from early_cross_guard import is_authorized_early_cross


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
    ema9 = series(101.9)
    ema10 = series(101.8)
    ema50 = series(101.7)
    adx = series(25.0)
    adx.iloc[-4] = 22.0
    ema9.iloc[-3] = 101.7
    ema9.iloc[-2] = 102.0
    ema9.iloc[-1] = 102.0
    ema10.iloc[-2] = 101.6
    ema50.iloc[-2] = 101.7
    return {
        "atr": series(1.0),
        "plus_di": series(30.0),
        "minus_di": series(12.0),
        "adx": adx,
        "ema9": ema9,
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
    frame.loc[119, ["open", "high", "low", "close"]] = [101.8, 102.2, 101.35, 102.05]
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
    assert result["zone_quality_approval"] is True
    assert result["zone"]["approval"] == "APPROVED"
    assert result["zone"]["quality_score"] >= authority.MIN_ZONE_QUALITY_SCORE
    assert result["cross_timestamp"] == int(frame.timestamp.iloc[-2])
    assert result["cross_age_bars"] == 1
    assert result["retest_timestamp"] == int(frame.timestamp.iloc[-1])
    assert result["retest_confirmed"] is True
    assert result["retest_anchor"] == "INSTITUTIONAL_ZONE"
    assert result["cross_event_id"].startswith("BUY:EMA9_SESSION_VWAP:")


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


def test_existing_regime_classifier_rejects_chop_and_opposing_structure(monkeypatch):
    from types import SimpleNamespace
    frame = _frame()
    monkeypatch.setattr(authority, "_indicators", _supporting_indicators)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    for regime in (
        SimpleNamespace(state="RANGE_OR_UNCLEAR", direction="BULLISH"),
        SimpleNamespace(state="TREND_CONTINUATION", direction="BEARISH"),
    ):
        result = authority.evaluate_early_institutional_cross(
            frame, "BUY", _zone(frame), now_ms=int(frame.timestamp.iloc[-1]) + 900_000,
            market_regime=regime,
        )
        assert result["status"] == "WAIT"
        assert result["reason"] == "CROSS_REGIME_CHOP_OR_OPPOSING_STRUCTURE"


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


def test_zone_selector_rejects_weak_or_opposing_zones_for_both_sides():
    weak_buy = {"kind": "ORDER_BLOCK", "low": 99.8, "high": 100.2,
                "strength": 6.9, "direction": "BULLISH",
                "zone_definition": "BULLISH_LOW_TO_OPEN"}
    strong_sell = {"kind": "ORDER_BLOCK", "low": 99.8, "high": 100.2,
                   "strength": 9.0, "direction": "BEARISH",
                   "zone_definition": "BEARISH_OPEN_TO_HIGH"}
    assert authority._select_zone([weak_buy], "BUY", 100.0, 1.0) is None
    assert authority._select_zone([strong_sell], "BUY", 100.0, 1.0) is None
    approved = authority._select_zone([strong_sell], "SELL", 100.0, 1.0)
    assert approved is not None
    assert approved["approval"] == "APPROVED"
    assert approved["quality_score"] >= authority.MIN_ZONE_QUALITY_SCORE


def test_old_or_missing_cross_does_not_authorize(monkeypatch):
    frame = _frame()
    indicators = _supporting_indicators(frame)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    indicators["ema9"].iloc[-3] = 101.9
    indicators["ema9"].iloc[-2] = 101.9
    indicators["ema9"].iloc[-1] = 102.0
    monkeypatch.setattr(authority, "_indicators", lambda _: indicators)
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", _zone(frame), now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "NO_FRESH_EMA9_SESSION_VWAP_CROSS"


def test_cross_without_closed_zone_retest_waits(monkeypatch):
    frame = _frame()
    indicators = _supporting_indicators(frame)
    monkeypatch.setattr(authority, "_indicators", lambda _: indicators)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", _zone(frame), now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "CROSS_RETEST_PENDING"


def _accepted_cross():
    return {
        "status": "ACCEPT", "reason": "EARLY_INSTITUTIONAL_CROSS_CONFIRMED",
        "side": "BUY", "cross_timestamp": 1_800_000_000_000,
        "retest_timestamp": 1_800_000_000_000 + 900_000,
        "trigger_timestamp": 1_800_000_000_000 + 900_000,
        "cross_event_id": "BUY:EMA9_SESSION_VWAP:1800000000000:RETEST:1800000900000:TRIGGER:1800000900000:ZONE:zone:test",
        "retest_confirmed": True, "momentum_path_confirmed": True,
        "zone_quality_approval": True,
        "cross_age_bars": 0, "adx": 25.0, "adx_rising": True, "di_spread": 18.0,
        "zone": {"zone_id": "zone:test", "approval": "APPROVED", "quality_score": 80.0,
                 "available_timestamp": 1_799_999_000_000},
    }


def test_early_cross_guard_requires_complete_authority_evidence():
    proof = _accepted_cross()
    assert is_authorized_early_cross("EARLY_CROSS_CONTINUATION", proof)
    assert not is_authorized_early_cross("EARLY_CROSS_CONTINUATION", {**proof, "adx": 17.99})
    assert not is_authorized_early_cross("EARLY_CROSS_CONTINUATION", {**proof, "adx_rising": False})
    assert not is_authorized_early_cross("EARLY_CROSS_CONTINUATION", {**proof, "cross_age_bars": 3})
    assert not is_authorized_early_cross(
        "EARLY_CROSS_CONTINUATION", {**proof, "momentum_path_confirmed": False}
    )
    # A causally formed zone may appear after the cross, but never after its retest.
    post_cross_zone = {
        **proof,
        "zone": {**proof["zone"], "available_timestamp": proof["cross_timestamp"] + 1},
    }
    assert is_authorized_early_cross("EARLY_CROSS_CONTINUATION", post_cross_zone)
    post_retest_zone = {
        **proof,
        "zone": {**proof["zone"], "available_timestamp": proof["retest_timestamp"] + 1},
    }
    assert not is_authorized_early_cross("EARLY_CROSS_CONTINUATION", post_retest_zone)
    assert not is_authorized_early_cross("TREND_CONTINUATION_RETEST", proof)


def test_opportunity_ranking_prefers_near_strong_zone_before_cross_strength():
    near_non_cross = {
        "side": "BUY", "price": 100.0, "atr": 1.0, "score": 88.0,
        "order_block": {"valid": True, "distance_atr": 0.15, "strength": 8.0},
        "golden_zone": {"score": 90.0},
    }
    cross_far = {
        "side": "BUY", "price": 100.0, "atr": 1.0, "score": 99.0,
        "early_cross": {"status": "ACCEPT", "reason": "EARLY_INSTITUTIONAL_CROSS_CONFIRMED",
                        "adx": 32, "di_spread": 25, "zone": {"quality_score": 98}},
        "order_block": {"valid": True, "distance_atr": 1.40, "strength": 9.0},
    }
    assert rank_early_cross_candidate(near_non_cross) > rank_early_cross_candidate(cross_far)


def test_opportunity_ranking_prefers_better_zone_quality_before_adx():
    weaker = {
        "side": "BUY", "price": 100.0, "atr": 1.0,
        "order_block": {"valid": True, "distance_atr": 0.2, "strength": 8.0},
        "early_cross": {"status": "ACCEPT", "reason": "EARLY_INSTITUTIONAL_CROSS_CONFIRMED",
                        "adx": 25, "di_spread": 12, "zone": {"quality_score": 60}},
    }
    stronger = {
        "side": "BUY", "price": 100.0, "atr": 1.0,
        "order_block": {"valid": True, "distance_atr": 0.2, "strength": 8.0},
        "early_cross": {"status": "ACCEPT", "reason": "EARLY_INSTITUTIONAL_CROSS_CONFIRMED",
                        "adx": 35, "di_spread": 25, "zone": {"quality_score": 85}},
    }
    assert rank_early_cross_candidate(stronger) > rank_early_cross_candidate(weaker)


def test_early_cross_tsi_signal_uses_tradingview_25_13_13():
    frame = _frame()
    actual = authority._indicators(frame)["tsi_signal"]
    momentum = frame.close.diff()
    smooth = momentum.ewm(span=25, adjust=False).mean().ewm(
        span=13, adjust=False
    ).mean()
    smooth_abs = momentum.abs().ewm(span=25, adjust=False).mean().ewm(
        span=13, adjust=False
    ).mean()
    tsi = 100.0 * smooth / smooth_abs.replace(0.0, np.nan)
    expected = tsi.ewm(span=13, adjust=False).mean()
    assert np.allclose(actual.to_numpy(), expected.to_numpy(), equal_nan=True)


def test_retest_rejects_deep_break_through_support_zone(monkeypatch):
    frame = _frame()
    # Price closes bullish, but the retest candle pierces materially through
    # the support zone. A green candle alone is not a valid rejection.
    frame.loc[119, ["open", "high", "low", "close"]] = [101.8, 102.2, 100.4, 102.05]
    monkeypatch.setattr(authority, "_indicators", _supporting_indicators)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", _zone(frame), now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "CROSS_RETEST_PENDING"


def test_opposing_macd_tsi_cross_inside_cross_to_retest_path_blocks_entry(monkeypatch):
    frame = _frame()
    frame.loc[119, ["open", "high", "low", "close"]] = [101.8, 102.2, 101.35, 102.05]
    indicators = _supporting_indicators(frame)
    # Move the fresh EMA9/VWAP cross two closed candles back. Keep the final
    # candle aligned, but inject an opposing momentum state in between.
    indicators["ema9"].iloc[-4] = 101.7
    indicators["ema9"].iloc[-3] = 102.0
    indicators["adx"].iloc[-5] = 22.0
    indicators["ema9"].iloc[-2] = 102.0
    indicators["ema9"].iloc[-1] = 102.0
    indicators["macd"].iloc[-2] = 0.8
    indicators["macd_signal"].iloc[-2] = 1.0
    indicators["histogram"].iloc[-2] = -0.2
    indicators["tsi"].iloc[-2] = 8.0
    indicators["tsi_signal"].iloc[-2] = 12.0
    monkeypatch.setattr(authority, "_indicators", lambda _: indicators)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    zones = _zone(frame)
    zones[0]["available_timestamp"] = int(frame.timestamp.iloc[-4])
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", zones, now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "MACD_TSI_OPPOSING_CROSS_DURING_RETEST"


def test_zone_quality_rewards_fresh_sweep_and_rejects_depleted_zone():
    fresh = {
        "kind": "ORDER_BLOCK", "low": 101.0, "high": 101.4,
        "strength": 9.0, "direction": "BULLISH",
        "zone_definition": "BULLISH_LOW_TO_OPEN",
        "available_timestamp": 1_800_000_000_000,
        "sweep_confirmed": True, "rejection_confirmed": True,
    }
    ordinary = {**fresh, "sweep_confirmed": False, "rejection_confirmed": False}
    fresh_result = authority._select_zone([fresh], "BUY", 102.0, 1.0)
    ordinary_result = authority._select_zone([ordinary], "BUY", 102.0, 1.0)
    assert fresh_result["quality_score"] > ordinary_result["quality_score"]
    assert fresh_result["liquidity_sweep_confirmed"] is True
    assert authority._select_zone(
        [{**fresh, "mitigation_count": 2}], "BUY", 102.0, 1.0
    ) is None

def test_fresh_cross_accepts_clean_retest_at_ema9_vwap_band_away_from_order_block(monkeypatch):
    frame = _frame()
    frame.loc[119, ["open", "high", "low", "close"]] = [101.8, 102.2, 101.6, 102.05]
    zones = _zone(frame)
    zones[0].update({"low": 100.8, "high": 101.0})
    monkeypatch.setattr(authority, "_indicators", _supporting_indicators)
    monkeypatch.setattr(
        authority, "compute_session_vwap",
        lambda *args, **kwargs: pd.Series(np.full(len(frame), 101.8)),
    )
    result = authority.evaluate_early_institutional_cross(
        frame, "BUY", zones, now_ms=int(frame.timestamp.iloc[-1]) + 900_000
    )
    assert result["status"] == "ACCEPT", result
    assert result["retest_anchor"] == "CROSS_RETEST"
    assert result["retest_anchor_low"] == 101.8
    assert result["retest_anchor_high"] == 102.0

