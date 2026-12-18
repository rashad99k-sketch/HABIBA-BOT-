from ggpbot import _requires_primary_trend_momentum_gate


def test_reversal_paths_use_independent_structural_authority():
    assert _requires_primary_trend_momentum_gate("REVERSAL_ENGINE") is False
    assert _requires_primary_trend_momentum_gate("LIQUIDITY_SWEEP_REVERSAL") is False
    assert _requires_primary_trend_momentum_gate("FAILED_AUCTION_REVERSAL") is False


def test_continuation_and_other_paths_keep_primary_momentum_gate():
    assert _requires_primary_trend_momentum_gate("TREND_CONTINUATION_ENGINE") is True
    assert _requires_primary_trend_momentum_gate("TREND_CONTINUATION_RETEST") is True
    assert _requires_primary_trend_momentum_gate("ACCEPTANCE_CONTINUATION") is True
    assert _requires_primary_trend_momentum_gate("GOLDEN_CROSS") is True
    assert _requires_primary_trend_momentum_gate("UNKNOWN") is True
