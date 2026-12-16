from types import SimpleNamespace

import pandas as pd

from zone_quality_evaluator import evaluate_watchlist_zone_quality
import ggp_institutional_bridge as bridge
from ggp_institutional_bridge import classify_watchlist_opportunity


def _candles():
    rows = []
    start = 1_800_000_000_000
    for index in range(60):
        rows.append({
            "timestamp": start + index * 900_000,
            "open": 100.0, "high": 100.3, "low": 99.7,
            "close": 100.0, "volume": 1000.0,
        })
    rows[-1].update({
        "open": 99.5, "high": 101.0, "low": 99.0,
        "close": 100.5, "volume": 1800.0,
    })
    return pd.DataFrame(rows)


def test_watchlist_score_explains_origin_strength_and_all_major_evidence():
    frame = _candles()
    ts = int(frame.timestamp.iloc[10])
    zone = {
        "zone_id": "ob-buy-1", "low": 99.0, "high": 100.0,
        "strength": 10.0, "formation_timestamp": ts,
        "test_count": 0, "fresh": True, "fill_pct": 0.0,
        "distance_atr": 0.25, "displacement_confirmed": True,
        "bos_confirmed": True, "structure_direction": "BULLISH",
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH",
    }
    result = evaluate_watchlist_zone_quality(
        "BUY", zone, frame.to_dict("records"), strength_scale=10.0,
        retest={"timestamp": int(frame.timestamp.iloc[-1])},
        as_of_timestamp=int(frame.timestamp.iloc[-1]),
    )

    assert result["score"] == 100
    assert result["classification"] == "VERY STRONG"
    assert result["points"]["origin_strength"] == 15
    assert result["points"]["liquidity_sweep"] == 10
    assert result["points"]["volume_confirmation"] == 10
    assert result["points"]["retest_rejection"] == 10
    assert result["entry_gate_score"] is not None


def test_missing_zone_inputs_are_unrated_by_evidence_not_fabricated():
    frame = _candles()
    zone = {"zone_id": "unknown-zone", "low": 99.0, "high": 100.0}
    result = evaluate_watchlist_zone_quality(
        "BUY", zone, frame.to_dict("records"),
        as_of_timestamp=int(frame.timestamp.iloc[-1]),
    )

    assert result["score"] is None
    assert result["classification"] == "UNRATED"
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["points"]["origin_strength"] == 0
    assert result["points"]["zone_freshness"] == 0
    assert result["points"]["mitigation_health"] == 0
    assert any("source strength unavailable" in item for item in result["warnings"])


def test_watchlist_bridge_scores_order_block_and_directional_structure_zones():
    frame = _candles()
    ts = int(frame.timestamp.iloc[10])
    context = {
        "price": 100.5,
        "atr": 1.0,
        "order_block": {
            "zone_id": "causal-ob", "low": 99.0, "high": 100.0,
            "strength": 9.0, "distance_atr": 0.25,
            "zone_definition": "BULLISH_LOW_TO_OPEN",
            "timestamp": ts, "impulse_timestamp": ts + 900_000,
            "fill_pct": 0.0,
            "validation": {"valid": True, "status": "FRESH"},
        },
        "support_resistance": {
            "supports": [{
                "low": 98.8, "high": 99.2, "strength": 85.0,
                "distance_atr": 0.4, "interaction_tests": 1,
                "confirmed_at_timestamp": ts, "reaction_atr": 0.8,
                "status": "CONFIRMED", "deepest_penetration_atr": 0.02,
            }],
            "resistances": [{
                "low": 101.5, "high": 102.0, "strength": 90.0,
                "distance_atr": 1.0, "interaction_tests": 0,
                "confirmed_at_timestamp": ts, "reaction_atr": 0.8,
                "status": "CONFIRMED",
            }],
        },
        "structure": {"bos": "BULLISH_BOS", "choch": None, "mss": None},
        "liquidity": SimpleNamespace(event="SWEEP", direction="BULLISH"),
        "fvg": {"direction": "BULLISH", "status": "UNFILLED"},
        "volume_ratio": 1.8,
    }

    buy = bridge._watchlist_zone_assessments(context, "BUY", frame)
    sell = bridge._watchlist_zone_assessments(context, "SELL", frame)

    assert {zone["kind"] for zone in buy} == {"ORDER_BLOCK", "SUPPORT"}
    assert all(zone["side"] == "BUY" for zone in buy)
    assert all(zone["quality_score"] is not None for zone in buy)
    ob = next(zone for zone in buy if zone["kind"] == "ORDER_BLOCK")
    assert ob["touch_count"] == 1  # adjacent candles in one visit are one retest episode
    assert all(zone["classification"] in {"VERY STRONG", "STRONG", "MODERATE", "WEAK", "INVALIDATED"} for zone in buy)
    assert {zone["kind"] for zone in sell} == {"RESISTANCE"}
    assert all(zone["side"] == "SELL" for zone in sell)


def test_best_watchlist_zone_selects_scored_zone_without_fake_zero_fallback():
    row = {
        "watchlist_zones": [
            {"side": "BUY", "quality_score": 54, "invalidation_status": "VALID",
             "distance_atr": 0.2, "label": "DEMAND"},
            {"side": "BUY", "quality_score": 86, "invalidation_status": "VALID",
             "distance_atr": 0.8, "label": "ORDER BLOCK"},
        ]
    }
    best = bridge._best_watchlist_zone(row, "BUY")
    missing = bridge._best_watchlist_zone({}, "SELL")

    assert best["quality_score"] == 86
    assert best["label"] == "ORDER BLOCK"
    assert missing["quality_score"] is None
    assert missing["classification"] == "UNRATED"
    assert missing["color"] == "#475569"


def test_watchlist_zone_scoring_is_observational_and_not_an_entry_authority():
    frame = _candles()
    zone = {
        "zone_id": "display-only", "low": 99.0, "high": 100.0,
        "strength": 9.0, "distance_atr": 0.2, "fill_pct": 0.0,
        "test_count": 0, "fresh": True,
    }
    before = dict(zone)
    evaluate_watchlist_zone_quality("BUY", zone, frame.to_dict("records"))
    assert zone == before


def test_old_zone_rejection_is_not_misreported_as_a_current_retest():
    frame = _candles()
    ts = int(frame.timestamp.iloc[10])
    frame.loc[30, ["open", "high", "low", "close"]] = [99.5, 101.0, 99.0, 100.5]
    frame.loc[30, "volume"] = 1800.0
    frame.loc[59, ["open", "high", "low", "close"]] = [100.0, 100.3, 99.7, 100.0]
    context = {
        "price": 100.0, "atr": 1.0,
        "order_block": {
            "zone_id": "old-ob", "low": 99.0, "high": 100.0,
            "strength": 9.0, "distance_atr": 0.0,
            "timestamp": ts, "impulse_timestamp": ts + 900_000,
            "fill_pct": 0.0, "validation": {"valid": True},
        },
        "support_resistance": {"supports": [], "resistances": []},
        "structure": {"bos": None, "choch": None, "mss": None},
        "liquidity": SimpleNamespace(event="NONE", direction="UNKNOWN"),
        "fvg": None, "volume_ratio": 1.0,
    }
    result = bridge._watchlist_zone_assessments(context, "BUY", frame)
    assert result
    assert result[0]["retest_status"] == "NOT_CONFIRMED"


def test_market_wide_structure_liquidity_fvg_and_volume_do_not_score_unrelated_zone():
    frame = _candles()
    start_ts = int(frame.timestamp.iloc[10])
    latest_ts = int(frame.timestamp.iloc[-1])
    context = {
        "price": 100.5,
        "atr": 1.0,
        "support_resistance": {
            "supports": [{
                "zone_id": "unrelated-support",
                "low": 99.0, "high": 100.0, "strength": 90.0,
                "distance_atr": 0.25, "interaction_tests": 0,
                "confirmed_at_timestamp": start_ts,
                "reaction_atr": 0.2, "status": "CONFIRMED",
                "deepest_penetration_atr": 0.0,
            }],
        },
        # These events exist in the market snapshot but are too late to be
        # causally associated with this zone's formation.
        "structure": {"bos": "BULLISH_BOS", "choch": None, "mss": None},
        "liquidity": SimpleNamespace(
            event="SWEEP", direction="BULLISH", level=99.5,
            candle_timestamp=latest_ts,
        ),
        "fvg": {
            "direction": "BULLISH", "status": "UNFILLED",
            "lower": 99.1, "upper": 99.4, "timestamp": latest_ts,
        },
        "volume_ratio": 3.0,
    }

    zones = bridge._watchlist_zone_assessments(context, "BUY", frame)
    assert len(zones) == 1
    evidence = zones[0]["evidence"]
    assert evidence["bos_choch"]["points"] == 0
    assert evidence["liquidity_sweep"]["points"] == 0
    assert evidence["fvg_imbalance"]["points"] == 0
    assert evidence["volume_confirmation"]["points"] == 0


def test_bridge_keeps_zone_with_only_price_bounds_unrated():
    frame = _candles()
    context = {
        "price": 100.5,
        "atr": 1.0,
        "support_resistance": {
            "supports": [{"low": 99.0, "high": 100.0}],
        },
    }

    zones = bridge._watchlist_zone_assessments(context, "BUY", frame)
    assert len(zones) == 1
    assert zones[0]["quality_score"] is None
    assert zones[0]["classification"] == "UNRATED"
    assert zones[0]["color"] == "#475569"


def test_zone_specific_bos_is_derived_from_closed_candles_near_its_impulse():
    frame = _candles()
    formation_ts = int(frame.timestamp.iloc[30])
    impulse_ts = int(frame.timestamp.iloc[31])
    frame.loc[31, ["open", "high", "low", "close", "volume"]] = [
        100.2, 101.1, 100.1, 100.9, 1800.0,
    ]
    context = {
        "price": 100.5,
        "atr": 1.0,
        "order_block": {
            "zone_id": "causal-bos-ob",
            "low": 99.0, "high": 100.0,
            "strength": 9.0,
            "zone_definition": "BULLISH_LOW_TO_OPEN",
            "timestamp": formation_ts,
            "impulse_timestamp": impulse_ts,
            "volume_ratio": 1.8,
            "validation": {"valid": True, "status": "FRESH"},
        },
        "support_resistance": {"supports": [], "resistances": []},
        # These events are explicitly aligned to the OB impulse and zone.
        "liquidity": SimpleNamespace(
            event="SWEEP", direction="BULLISH", level=99.5,
            candle_timestamp=impulse_ts,
        ),
        "fvg": {
            "direction": "BULLISH", "status": "UNFILLED",
            "lower": 99.5, "upper": 100.2,
            "timestamp": impulse_ts + 900_000,
        },
        # The global structure label is intentionally absent: the evaluator
        # must tie the break to this OB's own impulse candle.
        "structure": {"bos": None, "choch": None, "mss": None},
    }

    zones = bridge._watchlist_zone_assessments(context, "BUY", frame)
    assert len(zones) == 1
    assert zones[0]["evidence"]["bos_choch"]["points"] == 15
    assert zones[0]["evidence"]["liquidity_sweep"]["points"] == 10
    assert zones[0]["evidence"]["fvg_imbalance"]["points"] == 10
    assert zones[0]["evidence"]["volume_confirmation"]["points"] == 10


def test_penetration_over_zone_depth_is_capped_without_auto_invalidation():
    frame = _candles()
    ts = int(frame.timestamp.iloc[10])
    context = {
        "price": 100.0, "atr": 1.0,
        "order_block": {
            "zone_id": "deep-penetration", "low": 99.0, "high": 100.0,
            "strength": 9.0, "distance_atr": 0.1,
            "timestamp": ts, "impulse_timestamp": ts + 900_000,
            "deepest_penetration_atr": 1.5,
            "validation": {"valid": True, "status": "BROKEN_UNCONFIRMED"},
            "status": "BROKEN_UNCONFIRMED",
        },
        "support_resistance": {"supports": [], "resistances": []},
        "structure": {"bos": None, "choch": None, "mss": None},
        "liquidity": SimpleNamespace(event="NONE", direction="UNKNOWN"),
        "fvg": None, "volume_ratio": 1.0,
    }
    zones = bridge._watchlist_zone_assessments(context, "BUY", frame)
    assert zones
    zone = zones[0]
    assert zone["fill_pct"] == 100.0
    assert zone["penetration_pct_raw"] == 150.0
    assert zone["mitigation_overflow"] is True
    assert zone["invalidation_status"] == "VALID"


def test_close_through_invalidates_and_relabels_retest_as_historical():
    frame = _candles()
    ts = int(frame.timestamp.iloc[10])
    frame.loc[40, ["open", "high", "low", "close"]] = [99.2, 99.4, 98.5, 98.8]
    frame.loc[59, ["open", "high", "low", "close"]] = [99.7, 100.3, 99.5, 100.2]
    context = {
        "price": 100.2, "atr": 1.0,
        "order_block": {
            "zone_id": "historical-retest", "low": 99.0, "high": 100.0,
            "strength": 9.0, "distance_atr": 0.1,
            "timestamp": ts, "impulse_timestamp": ts + 900_000,
            "fill_pct": 20.0, "validation": {"valid": True},
        },
        "support_resistance": {"supports": [], "resistances": []},
        "structure": {"bos": None, "choch": None, "mss": None},
        "liquidity": SimpleNamespace(event="NONE", direction="UNKNOWN"),
        "fvg": None, "volume_ratio": 1.0,
    }
    zones = bridge._watchlist_zone_assessments(context, "BUY", frame)
    assert zones
    assert zones[0]["invalidation_status"] == "INVALIDATED"
    assert zones[0]["retest_status"] == "HISTORICAL_RETEST"


def test_opportunity_labels_only_use_existing_entry_state_and_zone_evidence():
    strong = {"side": "BUY", "quality_score": 82, "retest_status": "STRONG", "invalidation_status": "VALID"}
    moderate = {"side": "SELL", "quality_score": 62, "retest_status": "NOT_CONFIRMED", "invalidation_status": "VALID"}
    invalid = {"side": "BUY", "quality_score": 95, "retest_status": "STRONG", "invalidation_status": "INVALIDATED"}
    assert classify_watchlist_opportunity(strong, "WAITING_FOR_CONFIRMATION", "BUY") == "STRONG WATCH"
    assert classify_watchlist_opportunity(moderate, "WAITING_FOR_RETEST", "SELL") == "WAIT FOR RETEST"
    assert classify_watchlist_opportunity(strong, "ENTRY_READY", "SELL") == "STRONG WATCH"
    assert classify_watchlist_opportunity(strong, "ENTRY_READY", "BUY") == "STRONG WATCH"
    authorized = {**strong, "entry_authorized": True}
    assert classify_watchlist_opportunity(authorized, "ENTRY_READY", "BUY") == "ENTRY READY"
    assert classify_watchlist_opportunity(invalid, "ENTRY_READY", "BUY") == "INVALIDATED"
