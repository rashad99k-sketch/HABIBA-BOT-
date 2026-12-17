"""Acceptance tests that keep the three entry momentum policies distinct."""
import numpy as np
import pandas as pd
import pytest

from trend_momentum_authority import evaluate_trend_momentum_gate


def _up_frame(bars=160):
    x = np.arange(bars, dtype=float)
    close = 100.0 * np.exp(0.0015 * x + 0.005 * np.sin(x / 2.7))
    return pd.DataFrame({"close": close})


def test_golden_cross_does_not_inherit_reversal_or_continuation_momentum_override(monkeypatch):
    import trend_momentum_authority as authority

    frame = _up_frame()
    tsi = pd.Series(np.linspace(-3.0, 2.0, len(frame)))
    signal = tsi - 0.15
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: None)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: False)

    # Even if the diagnostic payload contains structural reversal and continuation
    # tokens, the canonical EMA50/EMA100 setup must not consume either override.
    mixed_evidence = [
        "failed_auction", "outside_acceptance_failed", "reclaim", "closed_mss",
        "post_mss_retest:ORDER_BLOCK", "directional_trigger",
        "BULLISH_BOS", "displacement", "PULLBACK:ORDER_BLOCK",
        "post_retest_trigger", "trend_ema20_ema50_alignment",
    ]
    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="INSTITUTIONAL_GOLDEN_CROSS",
        evidence=mixed_evidence,
    )

    assert result["setup_type"] == "INSTITUTIONAL_GOLDEN_CROSS"
    assert result["momentum_mode"] == "LEGACY_PAIRED_ONSET"
    assert result["status"] == "WAIT"
    assert result["reason"] == "MOMENTUM_CROSS_NOT_AT_ONSET"
    assert "trend_override" not in result
    assert "momentum_confirmation" not in result


def test_golden_cross_uses_strict_paired_onset_without_structural_overrides(monkeypatch):
    import trend_momentum_authority as authority

    frame = _up_frame()
    tsi = pd.Series(np.linspace(-3.0, 2.0, len(frame)))
    signal = tsi - 0.15
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: 0)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: True)

    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="INSTITUTIONAL_GOLDEN_CROSS",
        evidence=["closed_ema50_ema100_cross", "retest_confirmed"],
    )

    assert result["momentum_mode"] == "LEGACY_PAIRED_ONSET"
    assert result["fresh_cross_pair"] is True
    assert result["momentum_onset"] is True
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_FRESH_MACD_TSI_CROSS_ONSET"


def test_execution_routes_golden_cross_to_its_dedicated_confirmed_momentum(monkeypatch):
    import ggpbot

    def unexpected_shared_gate(*args, **kwargs):
        pytest.fail("Golden Cross must not enter the Reversal/Continuation momentum gate")

    monkeypatch.setattr(ggpbot, "evaluate_trend_momentum_gate", unexpected_shared_gate)
    context = {
        "golden_cross": {
            "state": "ENTRY_READY",
            "confirmations": {"entry_allowed": True},
            "momentum_assessment": {
                "signal": "SUPPORTIVE",
                "grade": "STRONG",
                "components": {
                    "macd": {"state": "SUPPORTIVE"},
                    "tsi": {"state": "SUPPORTIVE"},
                },
            },
        }
    }

    result = ggpbot._entry_momentum_policy(
        _up_frame(), "BUY", "INSTITUTIONAL_GOLDEN_CROSS", [], context
    )

    assert result["status"] == "ACCEPT"
    assert result["momentum_mode"] == "GOLDEN_CROSS_DEDICATED"
    assert result["reason"] == "GOLDEN_CROSS_NATIVE_CONFIRMATION_ACCEPTED"
    assert result["macd"] == "SUPPORTIVE"
    assert result["tsi"] == "SUPPORTIVE"


def test_execution_keeps_golden_cross_waiting_without_its_own_final_confirmation(monkeypatch):
    import ggpbot

    monkeypatch.setattr(
        ggpbot, "evaluate_trend_momentum_gate",
        lambda *args, **kwargs: pytest.fail("Golden Cross must not fall through to a sibling gate"),
    )
    result = ggpbot._entry_momentum_policy(
        _up_frame(), "BUY", "INSTITUTIONAL_GOLDEN_CROSS",
        ["failed_auction", "BULLISH_BOS"],
        {"golden_cross": {"state": "ENTRY_READY", "confirmations": {"entry_allowed": False}}},
    )

    assert result["status"] == "WAIT"
    assert result["reason"] == "GOLDEN_CROSS_NATIVE_CONFIRMATION_INCOMPLETE"


@pytest.mark.parametrize("setup", ["FAILED_AUCTION_REVERSAL", "TREND_CONTINUATION_RETEST"])
def test_reversal_and_continuation_keep_their_own_structural_momentum_policies(monkeypatch, setup):
    import ggpbot

    seen = {}

    def capture_gate(frame, side, *, setup_type=None, evidence=None, cross_timestamp=None):
        seen.update({
            "setup_type": setup_type,
            "evidence": evidence,
            "cross_timestamp": cross_timestamp,
        })
        return {"status": "ACCEPT", "reason": "TEST_POLICY_ROUTED"}

    monkeypatch.setattr(ggpbot, "evaluate_trend_momentum_gate", capture_gate)
    result = ggpbot._entry_momentum_policy(
        _up_frame(), "BUY", setup, ["closed_structure", "directional_trigger"], {}
    )

    assert result["status"] == "ACCEPT"
    assert seen["setup_type"] == setup
    assert seen["evidence"] == ["closed_structure", "directional_trigger"]
