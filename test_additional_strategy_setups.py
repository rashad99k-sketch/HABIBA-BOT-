import numpy as np
import pandas as pd

from roro_additional_setups import EarlyExpansionEngine, RangeLiquidityEngine
from roro_institutional import (
    ContinuationEngine,
    DecisionState,
    InstitutionalDecision,
    UnifiedEntryAuthority,
)


def _flat_frame(n=250):
    ts = np.arange(n, dtype=np.int64) * 900_000 + 1_700_000_000_000
    close = np.full(n, 100.0)
    return pd.DataFrame({
        "timestamp": ts,
        "open": close.copy(),
        "high": close + 0.1,
        "low": close - 0.1,
        "close": close.copy(),
        "volume": np.full(n, 1000.0),
    })


def test_early_expansion_fails_closed_without_a_real_compression_breakout_sequence():
    result = EarlyExpansionEngine().analyze("BTC", "BUY", _flat_frame())
    assert result.state != DecisionState.ENTRY_READY.value
    assert result.reason == "prior_compression_not_confirmed"


def test_range_liquidity_never_bypasses_habiba_adx_floor():
    result = RangeLiquidityEngine().analyze("BTC", "BUY", _flat_frame())
    assert result.state == DecisionState.REJECTED.value
    assert result.reason in {"universal_adx_minimum_not_met", "atr_unavailable"}


def test_trend_continuation_requires_enough_history_for_ema200():
    result = ContinuationEngine().analyze("BTC", "BUY", _flat_frame(199))
    assert result.state == DecisionState.REJECTED.value
    assert result.reason == "insufficient_closed_data_for_ema200"


def test_unified_authority_accepts_additional_setup_without_a_parallel_authority():
    authority = UnifiedEntryAuthority()
    reversal = InstitutionalDecision(
        DecisionState.REJECTED.value, "LIQUIDITY_SWEEP_REVERSAL", "BUY", "not_ready"
    )
    continuation = InstitutionalDecision(
        DecisionState.REJECTED.value, "TREND_CONTINUATION_RETEST", "BUY", "not_ready"
    )
    expansion = InstitutionalDecision(
        DecisionState.ENTRY_READY.value, "EARLY_EXPANSION_RETEST", "BUY",
        "confirmed", ("compression", "breakout", "retest"), (), "expansion-event",
        123, 99.0, 98.0, 82.0,
    )
    selected = authority.decide(reversal, continuation, additional_candidates=(expansion,))
    assert selected is expansion
    assert authority.consume("expansion-event") is True
    assert authority.decide(reversal, continuation, additional_candidates=(expansion,)).reason == "duplicate_event"
