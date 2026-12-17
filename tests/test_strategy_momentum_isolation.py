"""Acceptance tests that keep the three entry momentum policies distinct."""
import numpy as np
import pandas as pd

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


def test_golden_cross_requires_its_own_fresh_momentum_onset_when_using_shared_gate(monkeypatch):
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
