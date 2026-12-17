from entry_readiness_diagnostics import evaluate_entry_readiness


VALID_ZONE = {"zone_id": "zone-1", "status": "VALID", "low": 99.5, "high": 100.5}


def _base(**overrides):
    values = {
        "event_id": "setup-event-1",
        "zone": dict(VALID_ZONE),
        "retest_confirmed": True,
        "rejection_confirmed": True,
        "confirmations": {},
        "adx": 25.0,
        "volume_ratio": 1.1,
        "distance_atr": 0.2,
        "data_quality": "VALID_CLOSED_CANDLES",
        "decision_state": "ENTRY_READY",
        "entry_authorized": False,
    }
    values.update(overrides)
    return values


def test_reversal_readiness_uses_its_own_event_and_does_not_require_cross_macd_or_volume():
    result = evaluate_entry_readiness(
        setup_type="FAILED_AUCTION_REVERSAL",
        cross={},
        early_cross={"status": "NOT_USED"},
        **_base(volume_ratio=None),
    )

    assert result["points"]["setup_event"] == 10
    assert result["evidence"]["momentum"] == "NOT_REQUIRED_FOR_SETUP"
    assert result["evidence"]["volume"] == "NOT_REQUIRED_FOR_SETUP"
    assert not any("cross" in blocker.lower() for blocker in result["blockers"])
    assert result["entry_authorized"] is False


def test_trend_readiness_uses_engine_bos_volume_result_not_cross_or_macd():
    result = evaluate_entry_readiness(
        setup_type="TREND_CONTINUATION_RETEST",
        cross={},
        early_cross={"status": "NOT_USED"},
        volume_confirmed=True,
        **_base(confirmations={}, volume_ratio=None),
    )

    assert result["evidence"]["momentum"] == "NOT_REQUIRED_FOR_SETUP"
    assert result["points"]["volume"] == 10
    assert not any("cross" in blocker.lower() for blocker in result["blockers"])


def test_trend_readiness_reports_unconfirmed_bos_volume_without_inventing_cross_requirement():
    result = evaluate_entry_readiness(
        setup_type="TREND_CONTINUATION_RETEST",
        cross={},
        early_cross={"status": "NOT_USED"},
        volume_confirmed=False,
        **_base(confirmations={}, volume_ratio=None),
    )

    assert result["points"]["volume"] == 0
    assert "Continuation BOS volume has not been confirmed" in result["blockers"]
    assert not any("cross" in blocker.lower() for blocker in result["blockers"])


def test_golden_cross_readiness_still_requires_its_own_cross_momentum_and_volume():
    result = evaluate_entry_readiness(
        setup_type="INSTITUTIONAL_GOLDEN_CROSS",
        cross={"status": "CONFIRMED", "cross_event_id": "golden-event-1", "cross_age_bars": 1},
        early_cross={},
        **_base(
            event_id="golden-event-1",
            confirmations={"macd": True, "tsi": True},
            volume_ratio=1.1,
        ),
    )

    assert result["points"]["setup_event"] == 10
    assert result["points"]["momentum"] == 10
    assert result["points"]["volume"] == 10



def test_independent_strategy_event_freshness_uses_its_own_age_not_cross_age():
    result = evaluate_entry_readiness(
        setup_type="FAILED_AUCTION_REVERSAL",
        cross={},
        early_cross={"status": "NOT_USED"},
        cross_age_bars=49,
        **_base(),
    )

    assert result["points"]["event_freshness"] == 0
    assert "Setup freshness unavailable or stale" in result["blockers"]
