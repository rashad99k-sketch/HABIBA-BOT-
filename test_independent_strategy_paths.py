import numpy as np
import pandas as pd

from roro_institutional import (
    AcceptanceContinuationEngine,
    ExhaustionReversalEngine,
    DecisionState,
    InstitutionalDecision,
    UnifiedEntryAuthority,
)


def _flat_frame(n=90):
    ts = np.arange(n) * 900_000 + 1_700_000_000_000
    close = 100.0 + np.sin(np.arange(n) / 3.0) * 0.1
    return pd.DataFrame({
        "timestamp": ts,
        "open": close - 0.02,
        "high": close + 0.2,
        "low": close - 0.2,
        "close": close,
        "volume": np.full(n, 1000.0),
    })


def test_acceptance_engine_fails_closed_without_a_confirmed_breakout():
    engine = AcceptanceContinuationEngine()
    for side in ("BUY", "SELL"):
        result = engine.analyze("BTC/USDT", side, _flat_frame())
        assert result.setup_type == "ACCEPTANCE_CONTINUATION"
        assert result.state in {
            DecisionState.WAITING_FOR_CONFIRMATION.value,
            DecisionState.REJECTED.value,
        }
        assert result.state != DecisionState.ENTRY_READY.value


def test_exhaustion_engine_does_not_trade_divergence_without_structure():
    engine = ExhaustionReversalEngine()
    for side in ("BUY", "SELL"):
        result = engine.analyze("BTC/USDT", side, _flat_frame())
        assert result.setup_type == "EXHAUSTION_REVERSAL"
        assert result.state in {
            DecisionState.WAITING_FOR_CONFIRMATION.value,
            DecisionState.REJECTED.value,
            DecisionState.WAITING_FOR_RETEST.value,
        }
        assert result.state != DecisionState.ENTRY_READY.value


def test_authority_considers_independent_acceptance_candidate():
    authority = UnifiedEntryAuthority()
    reversal = InstitutionalDecision(
        DecisionState.REJECTED.value, "LIQUIDITY_SWEEP_REVERSAL", "BUY", "no_sweep"
    )
    continuation = InstitutionalDecision(
        DecisionState.WAITING_FOR_CONFIRMATION.value,
        "TREND_CONTINUATION_RETEST", "BUY", "no_bos"
    )
    acceptance = InstitutionalDecision(
        DecisionState.ENTRY_READY.value, "ACCEPTANCE_CONTINUATION", "BUY",
        "accepted_breakout_retest", ("breakout", "acceptance", "retest", "trigger"),
        (), "acceptance-event", 100, 101, 99, 82,
    )
    result = authority.decide(reversal, continuation, additional=(acceptance,))
    assert result.state == DecisionState.ENTRY_READY.value
    assert result.setup_type == "ACCEPTANCE_CONTINUATION"
    assert result.event_id == "acceptance-event"


def test_authority_considers_independent_exhaustion_candidate():
    authority = UnifiedEntryAuthority()
    reversal = InstitutionalDecision(
        DecisionState.WAITING_FOR_CONFIRMATION.value,
        "LIQUIDITY_SWEEP_REVERSAL", "SELL", "sweep_pending"
    )
    continuation = InstitutionalDecision(
        DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", "SELL", "trend_not_aligned"
    )
    exhaustion = InstitutionalDecision(
        DecisionState.ENTRY_READY.value, "EXHAUSTION_REVERSAL", "SELL",
        "divergence_mss_retest", ("divergence", "mss", "retest", "trigger"),
        (), "exhaustion-event", 200, 105, 107, 80,
    )
    result = authority.decide(reversal, continuation, additional=(exhaustion,))
    assert result.state == DecisionState.ENTRY_READY.value
    assert result.setup_type == "EXHAUSTION_REVERSAL"
    assert result.event_id == "exhaustion-event"
