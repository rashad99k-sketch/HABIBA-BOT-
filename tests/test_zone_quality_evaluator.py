from zone_quality_evaluator import apply_crossover_quality_gate, evaluate_zone_quality, evaluate_watchlist_zone_quality


def candle(ts, o, h, l, c, **extra):
    return {"timestamp": ts, "open": o, "high": h, "low": l, "close": c, **extra}


def zone(side="BUY", **overrides):
    data = {
        "zone_id": "zone-1", "low": 99.0, "high": 100.0,
        "formation_timestamp": 90, "displacement_confirmed": True,
        "bos_confirmed": True, "structure_direction": "BULLISH" if side == "BUY" else "BEARISH",
        "liquidity_sweep_confirmed": True, "fvg_confirmed": True,
        "volume_confirmed": True, "volume_direction": "BULLISH" if side == "BUY" else "BEARISH",
        "higher_timeframe_aligned": True, "opposing_room_confirmed": True,
        "fresh": True, "test_count": 0,
    }
    data.update(overrides)
    return data


def test_strong_buy_zone_has_full_explanation_and_normal_quality():
    result = evaluate_zone_quality(
        "BUY", zone(),
        [candle(100, 99.5, 100.4, 99.2, 100.2)],
        crossover={"event_id": "cross-1", "displacement_confirmed": True},
        retest={"timestamp": 100, "event_id": "cross-1"}, as_of_timestamp=100,
    )
    assert result["classification"] == "STRONG BULLISH"
    assert result["trade_quality"] == "NORMAL_TRADE_QUALITY"
    assert result["score"] == 100
    assert set(result["evidence"]) == {
        "directional_displacement", "bos_choch", "liquidity_sweep", "fvg_imbalance",
        "zone_freshness", "retest_rejection", "volume_confirmation",
        "higher_timeframe_alignment", "opposing_structure_room",
    }
    assert result["evidence"]["retest_rejection"]["confirmed"] is True


def test_strong_sell_zone_is_symmetric():
    result = evaluate_zone_quality(
        "SELL", zone("SELL", low=100.0, high=101.0),
        [candle(100, 100.5, 101.0, 99.8, 99.5)],
        retest={"timestamp": 100}, as_of_timestamp=100,
    )
    assert result["classification"] == "STRONG BEARISH"
    assert result["zone_type"] == "SUPPLY"


def test_moderate_zone_is_scalp_quality_and_reports_missing_evidence():
    result = evaluate_zone_quality(
        "BUY", zone(displacement_confirmed=True, bos_confirmed=True,
                     liquidity_sweep_confirmed=True, fvg_confirmed=True,
                     volume_confirmed=False, higher_timeframe_aligned=False,
                     opposing_room_confirmed=False, fresh=False, test_count=2),
        [candle(100, 99.5, 100.2, 99.2, 99.8)],
        retest={"timestamp": 100}, as_of_timestamp=100,
    )
    assert result["score"] == 50
    assert result["classification"] == "MODERATE BULLISH"
    assert result["trade_quality"] == "SCALP_QUALITY"
    assert result["evidence"]["volume_confirmation"]["points"] == 0
    assert "repeated zone tests" in result["warnings"]


def test_weak_exhausted_zone_does_not_keep_strong_label():
    result = evaluate_zone_quality(
        "SELL", zone("SELL", low=100, high=101, fresh=False, test_count=4,
                       exhausted=True, displacement_confirmed=False,
                       bos_confirmed=False, liquidity_sweep_confirmed=False,
                       fvg_confirmed=False, volume_confirmed=False,
                       higher_timeframe_aligned=False, opposing_room_confirmed=False),
        [candle(100, 100.5, 101.0, 100.1, 100.7)],
        retest={"timestamp": 100}, as_of_timestamp=100,
    )
    assert result["classification"] == "EXHAUSTED"
    assert result["status"] == "EXHAUSTED"
    assert result["trade_quality"] == "LOW_QUALITY"
    assert result["score"] == 0
    assert "zone may be exhausted" in result["warnings"]


def test_touch_or_wick_without_directional_close_is_not_retest_confirmation():
    result = evaluate_zone_quality(
        "BUY", zone(),
        [candle(100, 99.8, 100.4, 98.9, 99.9)],
        retest={"timestamp": 100}, as_of_timestamp=100,
    )
    assert result["retest_quality"] == "MODERATE"
    assert result["evidence"]["retest_rejection"]["points"] == 0
    assert "simple touch or wick is not confirmation" in result["warnings"]


def test_explicitly_exhausted_zone_is_rejected_even_with_otherwise_strong_evidence():
    result = evaluate_zone_quality(
        "BUY", zone(exhausted=True),
        [candle(100, 99.5, 100.4, 99.2, 100.2)],
        retest={"timestamp": 100}, as_of_timestamp=100,
    )
    assert result["score"] >= 70
    assert result["status"] == "EXHAUSTED"
    assert result["classification"] == "EXHAUSTED"
    assert result["trade_quality"] == "LOW_QUALITY"
    assert result["zone_exhausted"] is True


def test_watchlist_zone_quality_preserves_explicit_exhaustion_as_hard_reject():
    result = evaluate_watchlist_zone_quality(
        "BUY", {**zone(), "strength": 10, "exhausted": True},
        [candle(100, 99.5, 100.4, 99.2, 100.2)],
        retest={"timestamp": 100}, as_of_timestamp=100,
    )
    assert result["score"] >= 70
    assert result["status"] == "EXHAUSTED"
    assert result["classification"] == "EXHAUSTED"
    assert result["trade_quality"] == "LOW_QUALITY"
    assert result["exhausted"] is True


def test_confirmed_close_through_zone_invalidates_it():
    result = evaluate_zone_quality(
        "BUY", zone(),
        [candle(100, 99.5, 99.8, 98.5, 98.8)],
        as_of_timestamp=100,
    )
    assert result["status"] == "INVALIDATED"
    assert result["classification"] == "INVALIDATED"
    assert result["trade_quality"] == "LOW_QUALITY"


def test_opposing_momentum_and_liquidity_warnings_are_explainable():
    result = evaluate_zone_quality(
        "SELL", zone("SELL", low=100, high=101, opposing_momentum=True,
                       consolidating=True, opposing_room_confirmed=False),
        [candle(100, 100.4, 101.0, 100.1, 100.5)], as_of_timestamp=100,
    )
    assert "opposing momentum developing" in result["warnings"]
    assert "price consolidating inside/near zone" in result["warnings"]
    assert result["evidence"]["opposing_structure_room"]["points"] == 0


def test_repeated_crossover_identity_and_only_verified_failures_are_counted():
    result = evaluate_zone_quality(
        "BUY", zone(), [],
        crossover={"event_id": "cross-3"},
        crossover_history=[
            {"event_id": "cross-1", "zone_id": "zone-1", "side": "BUY"},
            {"event_id": "cross-2", "zone_id": "zone-1", "side": "BUY"},
        ],
        trade_history=[
            {"zone_id": "zone-1", "side": "BUY", "outcome": "STOPPED_OUT"},
            {"zone_id": "zone-1", "side": "BUY", "outcome": "OPEN"},
            {"zone_id": "other", "side": "BUY", "outcome": "LOSS"},
        ],
    )
    assert result["previous_crossover_attempts"] == 2
    assert result["latest_crossover_is_new"] is True
    assert result["verified_failed_attempts"] == 1


def test_future_candle_cannot_invalidate_as_of_crossover():
    result = evaluate_zone_quality(
        "BUY", zone(),
        [candle(100, 99.5, 100.2, 99.2, 100.1),
         candle(200, 99.0, 99.2, 98.0, 98.5)],
        crossover={"timestamp": 100}, as_of_timestamp=100,
    )
    assert result["invalidated"] is False


def test_missing_stale_data_fails_closed_without_positive_points():
    result = evaluate_zone_quality("BUY", zone(), [], as_of_timestamp=100)
    assert result["score"] == 85  # explicit stage-one evidence remains; retest is absent
    assert result["retest_quality"] == "NOT_CONFIRMED"
    assert result["retest_evaluated_on_closed_candles"] is False


def test_invalid_input_is_safe_and_non_authorizing():
    result = evaluate_zone_quality("BUY", {"low": 10}, [], as_of_timestamp=1)
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["score"] == 0


def test_strong_valid_retest_preserves_existing_ema_vwap_authorization():
    gate = apply_crossover_quality_gate(
        {"allowed": True, "status": "ACCEPT", "reason": "CROSS_RETEST_CONFIRMED"},
        {"status": "VALID", "classification": "STRONG BULLISH", "score": 84, "retest_quality": "STRONG"},
    )
    assert gate["allowed"] is True
    assert gate["status"] == "ACCEPT"


def test_moderate_quality_waits_and_weak_or_invalidated_quality_rejects():
    base = {"allowed": True, "status": "ACCEPT", "reason": "CROSS_RETEST_CONFIRMED"}
    moderate = apply_crossover_quality_gate(base, {"status": "VALID", "score": 58, "retest_quality": "STRONG"})
    weak = apply_crossover_quality_gate(base, {"status": "VALID", "score": 34, "retest_quality": "NOT_CONFIRMED"})
    invalid = apply_crossover_quality_gate(base, {"status": "INVALIDATED", "score": 90, "retest_quality": "STRONG"})
    exhausted = apply_crossover_quality_gate(base, {"status": "EXHAUSTED", "score": 95, "retest_quality": "STRONG"})
    assert (moderate["allowed"], moderate["status"]) == (False, "WAIT")
    assert (weak["allowed"], weak["status"]) == (False, "REJECT")
    assert (invalid["allowed"], invalid["status"]) == (False, "REJECT")
    assert (exhausted["allowed"], exhausted["status"]) == (False, "REJECT")


def test_missing_or_unconfirmed_retest_never_authorizes_even_with_strong_score():
    result = apply_crossover_quality_gate(
        {"allowed": True, "status": "ACCEPT"},
        {"status": "VALID", "classification": "STRONG BULLISH", "score": 82, "retest_quality": "NOT_CONFIRMED"},
    )
    assert result["allowed"] is False
    assert result["reason"] == "CROSS_ZONE_RETEST_QUALITY_NOT_CONFIRMED"


def test_pre_formation_candle_cannot_invalidate_new_zone():
    result = evaluate_zone_quality(
        "BUY", zone(formation_timestamp=200),
        [candle(100, 99.5, 99.8, 98.0, 98.5),
         candle(210, 99.5, 100.3, 99.2, 100.2)],
        as_of_timestamp=210,
    )
    assert result["invalidated"] is False


def test_retest_rejection_must_be_same_timestamp_candle_and_same_cross_identity():
    candles = [
        candle(100, 99.5, 100.2, 99.2, 99.8),
        candle(110, 100.2, 101.0, 100.2, 100.8),
    ]
    mismatch = evaluate_zone_quality(
        "BUY", zone(), candles,
        crossover={"status": "ACCEPT", "cross_event_id": "cross-A"},
        retest={"timestamp": 100, "cross_event_id": "cross-B"},
        as_of_timestamp=110,
    )
    assert mismatch["retest_quality"] == "NOT_CONFIRMED"
    assert mismatch["evidence"]["retest_rejection"]["points"] == 0

    wrong_candle = evaluate_zone_quality(
        "BUY", zone(), candles,
        crossover={"status": "ACCEPT", "cross_event_id": "cross-A"},
        retest={"timestamp": 110, "cross_event_id": "cross-A"},
        as_of_timestamp=110,
    )
    assert wrong_candle["retest_quality"] == "NOT_CONFIRMED"


def test_opposing_bos_choch_direction_gets_no_structure_points():
    result = evaluate_zone_quality(
        "BUY", zone(structure_direction="BEARISH"), [],
        as_of_timestamp=210,
    )
    assert result["evidence"]["bos_choch"]["confirmed"] is False
    assert result["evidence"]["bos_choch"]["points"] == 0


def test_volume_ratio_without_matching_direction_gets_no_volume_points():
    result = evaluate_zone_quality(
        "BUY", zone(volume_direction="UNKNOWN"), [],
        as_of_timestamp=210,
    )
    assert result["evidence"]["volume_confirmation"]["confirmed"] is False
    assert result["evidence"]["volume_confirmation"]["points"] == 0


def test_missing_zone_test_count_is_unknown_not_fresh():
    data = zone()
    data.pop("test_count")
    data.pop("fresh")
    result = evaluate_zone_quality("BUY", data, [], as_of_timestamp=210)
    assert result["zone_tests"] is None
    assert result["evidence"]["zone_freshness"]["confirmed"] is False
    assert result["evidence"]["zone_freshness"]["points"] == 0
    assert "zone test count unknown; freshness not credited" in result["warnings"]


def test_quality_gate_requires_valid_strong_and_confirmed_retest():
    base = {"allowed": True, "status": "ACCEPT"}
    not_valid = apply_crossover_quality_gate(
        base, {"status": "INSUFFICIENT_DATA", "classification": "STRONG BULLISH",
               "score": 90, "retest_quality": "STRONG"}
    )
    wrong_class = apply_crossover_quality_gate(
        base, {"status": "VALID", "classification": "MODERATE BULLISH",
               "score": 80, "retest_quality": "STRONG"}
    )
    assert not_valid["allowed"] is False
    assert wrong_class["allowed"] is False


def test_watchlist_strength_is_normalized_to_a_common_zero_to_100_scale():
    candles = [candle(100, 99.5, 100.2, 99.2, 100.1)]
    ten_scale = evaluate_watchlist_zone_quality(
        "BUY", {**zone(), "strength": 9.0}, candles, strength_scale=10.0,
        as_of_timestamp=100,
    )
    hundred_scale = evaluate_watchlist_zone_quality(
        "BUY", {**zone(), "strength": 90.0}, candles, strength_scale=100.0,
        as_of_timestamp=100,
    )
    assert ten_scale["source_strength_100"] == 90.0
    assert hundred_scale["source_strength_100"] == 90.0
    assert ten_scale["points"]["origin_strength"] == hundred_scale["points"]["origin_strength"]


def test_unconfirmed_break_and_overfill_do_not_invalidate_without_close_through():
    result = evaluate_watchlist_zone_quality(
        "BUY", zone(status="BROKEN_UNCONFIRMED", fill_pct=175.0,
                    penetration_pct_raw=175.0, formation_timestamp=90),
        [candle(100, 99.2, 100.1, 98.5, 99.2)],
        as_of_timestamp=100,
    )
    assert result["invalidated"] is False
    assert result["fill_pct"] == 100.0
    assert result["mitigation_overflow"] is True
    assert any("not an invalidation by itself" in warning for warning in result["warnings"])


def test_confirmed_close_through_keeps_retest_as_historical_not_active():
    result = evaluate_watchlist_zone_quality(
        "BUY", zone(status="FULLY_MITIGATED", formation_timestamp=90,
                    fill_pct=100.0),
        [candle(100, 99.2, 99.4, 98.5, 98.8),
         candle(110, 99.7, 100.3, 99.5, 100.2)],
        retest={"timestamp": 110}, as_of_timestamp=110,
    )
    assert result["status"] == "INVALIDATED"
    assert result["retest_quality"] == "HISTORICAL_RETEST"
    assert result["retest_was_historical"] is True
