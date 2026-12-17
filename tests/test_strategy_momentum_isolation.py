"""Acceptance tests for routing each strategy to its own momentum authority."""
import numpy as np
import pandas as pd
import pytest


def _frame(bars=160):
    x = np.arange(bars, dtype=float)
    close = 100.0 * np.exp(0.0015 * x + 0.005 * np.sin(x / 2.7))
    return pd.DataFrame({"close": close})


def test_golden_cross_uses_its_dedicated_confirmed_momentum(monkeypatch):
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
        _frame(), "BUY", "INSTITUTIONAL_GOLDEN_CROSS", [], context
    )

    assert result["status"] == "ACCEPT"
    assert result["momentum_mode"] == "GOLDEN_CROSS_DEDICATED"
    assert result["reason"] == "GOLDEN_CROSS_NATIVE_CONFIRMATION_ACCEPTED"
    assert result["macd"] == "SUPPORTIVE"
    assert result["tsi"] == "SUPPORTIVE"


def test_golden_cross_waits_when_its_own_final_confirmation_is_missing(monkeypatch):
    import ggpbot

    monkeypatch.setattr(
        ggpbot, "evaluate_trend_momentum_gate",
        lambda *args, **kwargs: pytest.fail("Golden Cross must not fall through to a sibling gate"),
    )
    result = ggpbot._entry_momentum_policy(
        _frame(), "BUY", "INSTITUTIONAL_GOLDEN_CROSS",
        ["failed_auction", "BULLISH_BOS"],
        {"golden_cross": {"state": "ENTRY_READY", "confirmations": {"entry_allowed": False}}},
    )

    assert result["status"] == "WAIT"
    assert result["reason"] == "GOLDEN_CROSS_NATIVE_CONFIRMATION_INCOMPLETE"


@pytest.mark.parametrize("setup", ["FAILED_AUCTION_REVERSAL", "TREND_CONTINUATION_RETEST"])
def test_reversal_and_continuation_use_their_own_structural_momentum_policies(monkeypatch, setup):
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
        _frame(), "BUY", setup, ["closed_structure", "directional_trigger"], {}
    )

    assert result["status"] == "ACCEPT"
    assert seen["setup_type"] == setup
    assert seen["evidence"] == ["closed_structure", "directional_trigger"]
