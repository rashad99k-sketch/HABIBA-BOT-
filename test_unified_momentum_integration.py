from pathlib import Path
import numpy as np
import pandas as pd
from macd_tsi_early_expansion_gate import evaluate_unified_momentum, _classify_expansion_state

ROOT = Path(__file__).resolve().parent


def _expansion_frame():
    x = np.arange(120, dtype=float)
    close = 100 + 0.2 * np.sin(x / 12) + 0.01 * x + 0.02 * np.maximum(x - 105, 0) ** 1.3
    return pd.DataFrame(
        {"high": close * 1.002, "low": close * 0.998, "close": close},
        index=pd.date_range("2026-01-01", periods=len(close), freq="15min"),
    )


def test_early_expansion_does_not_require_recent_synchronized_crosses():
    result = evaluate_unified_momentum(_expansion_frame(), "BUY")
    assert result["status"] in {"EARLY_EXPANSION", "CONFIRMED_EXPANSION"}
    assert result["macd_cross_age"] is None
    assert result["tsi_cross_age"] is None
    assert result["data_quality"] == "VALID_CLOSED_CANDLES"


def test_diagnostics_include_macd_tsi_ema_and_extension():
    result = evaluate_unified_momentum(_expansion_frame(), "BUY")
    for field in (
        "macd", "macd_signal", "histogram", "macd_gap", "tsi", "tsi_signal",
        "tsi_gap", "macd_cross_age", "tsi_cross_age", "ema20", "ema50",
        "ema_alignment", "ema9_extension_atr", "closed_candle_timestamp",
    ):
        assert field in result


def test_sell_direction_is_supported():
    frame = _expansion_frame()
    frame["close"] = frame["close"].iloc[0] - (frame["close"] - frame["close"].iloc[0])
    frame["high"] = frame["close"] * 1.002
    frame["low"] = frame["close"] * 0.998
    result = evaluate_unified_momentum(frame, "SELL")
    assert result["side"] == "SELL"
    assert result["status"] in {
        "EARLY_EXPANSION", "CONFIRMED_EXPANSION", "EXTENDED_WAIT_RETEST"
    }


def test_entry_path_computes_momentum_before_risk_sizing_and_uses_same_decision():
    source = (ROOT / "ggpbot.py").read_text()
    entry = source[source.index("def execute_entry("):source.index("def dynamic_spread_tolerance(")]
    assert entry.index("resolve_entry_closed_candles(symbol, institutional_entry_ctx)") < entry.index("evaluate_unified_momentum(df, side)")
    assert entry.index("evaluate_unified_momentum(df, side)") < entry.index("risk_tier_decision = select_risk_tier(risk_context)")
    assert entry.index("risk_tier_decision = select_risk_tier(risk_context)") < entry.index("sizing = calculate_position_size(")
    assert "evaluate_early_expansion_gate(df, side)" not in entry
    assert "evaluate_trend_momentum_gate(df, side)" not in entry


def test_momentum_gate_is_evaluated_outside_live_only_branch():
    source = (ROOT / "ggpbot.py").read_text()
    entry = source[source.index("def execute_entry("):source.index("def dynamic_spread_tolerance(")]
    gate_index = entry.index("momentum_decision = evaluate_unified_momentum(df, side)")
    assert entry.rfind("if not PAPER_MODE and MODE_LIVE", 0, gate_index) == -1


def test_post_fill_validation_enforces_risk_margin_and_stop_geometry_limits():
    source = (ROOT / "ggpbot.py").read_text()
    assert "margin_cap_breach = actual_margin > sizing.target_margin * 1.000001" in source
    assert "risk_cap_breach = (" in source
    assert "actual_risk_pct > sizing.selected_risk_pct + 1e-8 or stop_geometry_breach" in source
    assert "stop_geometry_breach = (" in source
    assert "if risk_cap_breach or margin_cap_breach:" in source
    assert "validate_geometry=False" in source


def test_neutral_but_improving_indicator_can_support_early_expansion():
    state = _classify_expansion_state(
        macd_gap=0.02, tsi_gap=-0.001, macd_slope=0.01,
        tsi_slope=0.002, histogram_slope=0.003,
    )
    assert state == "EARLY_EXPANSION"


def test_clear_opposing_indicator_blocks_early_expansion():
    state = _classify_expansion_state(
        macd_gap=0.02, tsi_gap=-0.02, macd_slope=0.01,
        tsi_slope=-0.004, histogram_slope=0.003,
    )
    assert state == "OPPOSING_MOMENTUM"
