import numpy as np
import pandas as pd

from macd_tsi_confluence import score_macd_tsi_confluence


def _frame(closes):
    n = len(closes)
    return pd.DataFrame({
        "timestamp": np.arange(n, dtype=np.int64) * 900_000,
        "open": closes,
        "high": np.asarray(closes) + 0.1,
        "low": np.asarray(closes) - 0.1,
        "close": closes,
        "volume": np.full(n, 1000.0),
    })


def test_aligned_expanding_buy_receives_confluence_points():
    closes = [100 + (0.03 if i % 2 else -0.03) for i in range(75)]
    closes += [99.9, 99.85, 99.8, 99.75, 100.0, 101.0, 102.0, 103.5]
    result = score_macd_tsi_confluence(_frame(closes), "BUY")
    assert result["score"] > 0
    assert result["max_score"] == 18.0
    assert result["state"] in {"ALIGNED", "PARTIAL", "NEUTRAL", "OPPOSED"}


def test_aligned_expanding_sell_receives_confluence_points():
    base = [100 + (0.03 if i % 2 else -0.03) for i in range(75)]
    closes = [200.0 - x for x in base + [99.9, 99.85, 99.8, 99.75, 100.0, 101.0, 102.0, 103.5]]
    result = score_macd_tsi_confluence(_frame(closes), "SELL")
    assert result["score"] > 0
    assert result["max_score"] == 18.0


def test_insufficient_data_is_neutral_not_a_hard_veto():
    result = score_macd_tsi_confluence(_frame(np.linspace(100, 105, 30).tolist()), "BUY")
    assert result["score"] == 0.0
    assert result["state"] == "UNAVAILABLE"


def test_invalid_side_returns_zero_points():
    result = score_macd_tsi_confluence(_frame(np.linspace(100, 105, 100).tolist()), "HOLD")
    assert result["score"] == 0.0
    assert result["state"] == "UNAVAILABLE"


def test_proximity_discovery_exposes_real_shared_confluence_score():
    from ggp_strategy_proximity import score_strategy_proximity
    closes = [100.0 + i * 0.05 for i in range(120)]
    frame = _frame(closes)
    # Force all rows to be closed under a deterministic clock.
    result = score_strategy_proximity(frame, timeframe_seconds=900,
                                      min_adx=0.0, now_ms=int(frame.timestamp.iloc[-1] + 900_001))
    assert "macd_tsi_confluence_score" in result
    assert "macd_tsi_confluence_state" in result
    assert result["macd_tsi_confluence_state"] != "UNAVAILABLE"
    assert 0.0 <= result["macd_tsi_confluence_score"] <= 18.0


def test_institutional_legacy_entry_gate_uses_scoring_not_macd_tsi_veto():
    from pathlib import Path
    source = Path("ggpbot.py").read_text(encoding="utf-8")
    entry = source[source.index("def execute_entry("):source.index("# Explicit alias for auditability")]
    assert "score_macd_tsi_confluence(df, side)" in entry
    assert "if gate_status != \"ACCEPT\":" not in entry
    assert "momentum_gate" in entry
    assert "Institutional authorization incomplete" in entry
