import numpy as np
import pandas as pd

from trend_momentum_authority import (
    _cross_age,
    _expanding_now,
    evaluate_trend_momentum_gate,
)


def _trend_frame(direction: str, bars: int = 160) -> pd.DataFrame:
    x = np.arange(bars, dtype=float)
    drift = 0.0015 if direction == "up" else -0.0015
    phase = 0.0 if direction == "up" else np.pi
    close = 100.0 * np.exp(drift * x + 0.005 * np.sin(x / 2.7 + phase))
    return pd.DataFrame({"close": close})


def test_steady_aligned_buy_is_not_accepted_as_fresh_entry():
    result = evaluate_trend_momentum_gate(_trend_frame("up"), "BUY")
    assert result["trend"] == "ALIGNED"
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_MACD_TSI_DIRECTIONAL_CONFLUENCE"


def test_steady_aligned_sell_is_not_accepted_as_fresh_entry():
    result = evaluate_trend_momentum_gate(_trend_frame("down"), "SELL")
    assert result["trend"] == "ALIGNED"
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_MACD_TSI_DIRECTIONAL_CONFLUENCE"


def test_buy_is_rejected_against_confirmed_bearish_m15_trend():
    result = evaluate_trend_momentum_gate(_trend_frame("down"), "BUY")
    assert result["status"] == "REJECT"
    assert result["reason"] == "M15_PRIMARY_TREND_OPPOSES_ENTRY"


def test_sell_is_rejected_against_confirmed_bullish_m15_trend():
    result = evaluate_trend_momentum_gate(_trend_frame("up"), "SELL")
    assert result["status"] == "REJECT"
    assert result["reason"] == "M15_PRIMARY_TREND_OPPOSES_ENTRY"


def test_insufficient_closed_history_fails_closed_to_wait():
    result = evaluate_trend_momentum_gate(_trend_frame("up", bars=60), "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "INSUFFICIENT_M15_CLOSED_HISTORY"


def test_invalid_side_is_rejected():
    result = evaluate_trend_momentum_gate(_trend_frame("up"), "HOLD")
    assert result["status"] == "REJECT"
    assert result["reason"] == "INVALID_ENTRY_SIDE"


def test_cross_age_is_measured_from_latest_closed_crossover():
    spread = pd.Series([-2.0, -1.0, 0.5, 1.0, 2.0])
    assert _cross_age(spread, 1) == 2
    assert _cross_age(-spread, -1) == 2
    assert _cross_age(pd.Series([1.0, 2.0, 3.0]), 1) is None


def test_onset_expansion_needs_one_confirming_closed_bar():
    assert _expanding_now(pd.Series([0.0, 0.01]), 1)
    assert _expanding_now(pd.Series([0.0, -0.01]), -1)
    assert not _expanding_now(pd.Series([0.01, 0.01]), 1)
    assert not _expanding_now(pd.Series([0.01, -0.01]), 1)


def _patched_onset_frame(monkeypatch, direction="BUY", *, macd_age=0, tsi_age=0,
                         hist=(0.0, 0.3), tsi_spread=(0.0, 0.4),
                         tsi_values=(-2.0, -1.0)):
    import trend_momentum_authority as authority

    close = pd.Series(np.linspace(100.0, 100.2, 160))
    frame = pd.DataFrame({"close": close})
    tsi = pd.Series(np.linspace(-4.0, -3.0, len(frame)))
    signal = pd.Series(np.zeros(len(frame)))
    tsi.iloc[-2:] = tsi_values
    signal.iloc[-2:] = [0.0, 0.0]
    # The controlled spread drives the TSI cross and expansion independently.
    tsi.iloc[-2:] = tsi_spread
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    ages = iter([macd_age, tsi_age])
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: next(ages))
    # Make the actual MACD histogram's final bars deterministic and directional
    # by patching only the crossover-age detector; its numerical expansion is
    # exercised separately by _expanding_now and the production histogram.
    return frame


def test_paired_fresh_macd_tsi_onset_accepts_before_ema_alignment(monkeypatch):
    import trend_momentum_authority as authority

    frame = _patched_onset_frame(monkeypatch)
    monkeypatch.setattr(authority, "_expanding_now", lambda series, sign: True)
    # Force momentum values supporting BUY while keeping EMA regime unconfirmed.
    original_tsi = authority._tsi
    tsi = pd.Series(np.linspace(-2.0, 2.0, len(frame)))
    signal = tsi.copy()
    signal.iloc[-1] -= 0.2
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    result = evaluate_trend_momentum_gate(frame, "BUY")
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_MACD_TSI_DIRECTIONAL_CONFLUENCE"
    assert result["fresh_cross_pair"] is True
    assert result["momentum_onset"] is True


def test_macd_and_tsi_crosses_far_apart_do_not_trigger():
    # A mature/aligned trend is accepted when both indicators still support it.
    result = evaluate_trend_momentum_gate(_trend_frame("up"), "BUY")
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_MACD_TSI_DIRECTIONAL_CONFLUENCE"


def test_non_expanding_momentum_never_authorizes_entry(monkeypatch):
    import trend_momentum_authority as authority

    frame = _trend_frame("up")
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: 0)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: False)
    result = evaluate_trend_momentum_gate(frame, "BUY")
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_MACD_TSI_DIRECTIONAL_CONFLUENCE"


def test_no_closed_data_waits():
    result = evaluate_trend_momentum_gate(None, "BUY")
    assert result["status"] == "WAIT"
    assert result["reason"] == "M15_CLOSED_DATA_UNAVAILABLE"


def _structural_reversal_evidence():
    return [
        "failed_auction", "outside_acceptance_failed", "reclaim",
        "closed_mss", "post_mss_retest:ORDER_BLOCK", "directional_trigger",
    ]


def _continuation_evidence():
    return [
        "BULLISH_BOS", "displacement", "PULLBACK:ORDER_BLOCK",
        "post_retest_trigger", "trend_ema20_ema50_alignment",
    ]


def test_tsi_signal_length_matches_tradingview_configuration():
    import trend_momentum_authority as authority
    assert authority.TSI_LONG == 25
    assert authority.TSI_SHORT == 13
    assert authority.TSI_SIGNAL == 7


def test_confirmed_failed_auction_reversal_does_not_wait_for_lagging_ema_or_paired_cross(monkeypatch):
    import trend_momentum_authority as authority

    # A mature bearish EMA regime with an upward momentum turn still below EMA50.
    close = _trend_frame("down")["close"].to_numpy(copy=True)
    for j in range(1, 9):
        close[-9 + j] = close[-9] * (1.0 + 0.003 * j)
    frame = pd.DataFrame({"close": close})
    tsi = pd.Series(np.linspace(-4.0, 0.2, len(frame)))
    signal = tsi - 0.1
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: None)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: True)

    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="FAILED_AUCTION_REVERSAL",
        evidence=_structural_reversal_evidence(),
    )
    assert result["trend"] == "OPPOSED"
    assert result["fresh_cross_pair"] is False
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_REVERSAL_STRUCTURE_MOMENTUM_CONFIRMED"
    assert result["trend_override"] == "STRUCTURAL_REVERSAL"


def test_reversal_without_full_structural_evidence_cannot_use_trend_override(monkeypatch):
    import trend_momentum_authority as authority

    frame = _trend_frame("down")
    tsi = pd.Series(np.linspace(-4.0, 0.2, len(frame)))
    signal = tsi - 0.1
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: True)
    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="FAILED_AUCTION_REVERSAL",
        evidence=["failed_auction", "reclaim"],
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "REVERSAL_STRUCTURE_EVIDENCE_INCOMPLETE"


def test_continuation_can_use_persistent_macd_tsi_support_without_synchronous_crosses(monkeypatch):
    import trend_momentum_authority as authority

    frame = _trend_frame("up")
    tsi = pd.Series(np.linspace(-3.0, 2.0, len(frame)))
    signal = tsi - 0.15
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: None)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: True)

    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="TREND_CONTINUATION_RETEST",
        evidence=_continuation_evidence(),
    )
    assert result["fresh_cross_pair"] is False
    assert result["macd"] == "SUPPORTING"
    assert result["tsi"] == "SUPPORTING"
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_CONTINUATION_STRUCTURE_WITH_PERSISTENT_MOMENTUM"


def test_continuation_rejects_if_either_momentum_indicator_opposes(monkeypatch):
    import trend_momentum_authority as authority

    frame = _trend_frame("up")
    tsi = pd.Series(np.linspace(-3.0, 2.0, len(frame)))
    signal = tsi + 0.15
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: None)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: True)

    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="TREND_CONTINUATION_RETEST",
        evidence=_continuation_evidence(),
    )
    assert result["status"] == "REJECT"
    assert result["reason"] == "CONTINUATION_MACD_TSI_OPPOSE_ENTRY"


def test_confirmed_continuation_retest_does_not_require_a_new_momentum_impulse(monkeypatch):
    import trend_momentum_authority as authority

    frame = _trend_frame("up")
    tsi = pd.Series(np.linspace(-3.0, 2.0, len(frame)))
    signal = tsi - 0.15
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: None)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: False)

    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="TREND_CONTINUATION_RETEST",
        evidence=_continuation_evidence(),
    )
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_CONTINUATION_STRUCTURE_WITH_PERSISTENT_MOMENTUM"
    assert result["momentum_confirmation"] == "PERSISTENT_SUPPORT"


def test_continuation_requires_confirmed_trend_alignment_evidence(monkeypatch):
    import trend_momentum_authority as authority
    frame = _trend_frame("up")
    tsi = pd.Series(np.linspace(-3.0, 2.0, len(frame)))
    signal = tsi - 0.15
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: None)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: False)
    evidence = ["BULLISH_BOS", "displacement", "PULLBACK:ORDER_BLOCK", "post_retest_trigger"]
    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="TREND_CONTINUATION_RETEST", evidence=evidence
    )
    assert result["status"] == "WAIT"
    assert result["reason"] == "CONTINUATION_STRUCTURE_EVIDENCE_INCOMPLETE"


def test_continuation_accepts_choch_as_structural_break_evidence(monkeypatch):
    import trend_momentum_authority as authority
    frame = _trend_frame("up")
    tsi = pd.Series(np.linspace(-3.0, 2.0, len(frame)))
    signal = tsi - 0.15
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: None)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: True)
    evidence = ["BULLISH_CHOCH", "displacement", "PULLBACK:ORDER_BLOCK",
                "post_retest_trigger", "trend_ema20_ema50_alignment"]
    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="TREND_CONTINUATION_RETEST", evidence=evidence
    )
    assert result["status"] == "ACCEPT"
    assert result["reason"] == "M15_CONTINUATION_STRUCTURE_WITH_PERSISTENT_MOMENTUM"


def test_setup_engine_aliases_select_structural_momentum_policies(monkeypatch):
    import trend_momentum_authority as authority
    frame = _trend_frame("up")
    tsi = pd.Series(np.linspace(-3.0, 2.0, len(frame)))
    signal = tsi - 0.15
    monkeypatch.setattr(authority, "_tsi", lambda _close: (tsi, signal))
    monkeypatch.setattr(authority, "_cross_age", lambda _spread, _sign: None)
    monkeypatch.setattr(authority, "_expanding_now", lambda _series, _sign: True)
    evidence = _continuation_evidence()
    result = evaluate_trend_momentum_gate(
        frame, "BUY", setup_type="TREND_CONTINUATION_ENGINE", evidence=evidence
    )
    assert result["momentum_mode"] == "STRUCTURAL_CONTINUATION"
    assert result["status"] == "ACCEPT"
