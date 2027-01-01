import os
os.environ.setdefault("PAPER_MODE", "true")
os.environ.setdefault("BINGX_API_KEY", "")
os.environ.setdefault("BINGX_API_SECRET", "")

import pytest
import ggpbot


def snapshot(*, qty=10.0, entry=100.0, mark=99.1, pnl=-9.0, side="BUY"):
    s = ggpbot.PositionSnapshot()
    s.symbol, s.side, s.qty = "BTC/USDT", side, qty
    s.contract_size = 1.0
    s.entry_price, s.mark_price, s.unrealized_pnl = entry, mark, pnl
    return s


def test_9pct_guard_uses_net_exchange_pnl_and_cost_reserves():
    result = ggpbot.calculate_emergency_loss_guard(
        snapshot(), 100.0, fee_rate=0.0005, exit_slippage_rate=0.001,
        entry_qty=10.0, loss_limit_pct=9.0)
    assert result is not None
    assert result["estimated_fees_usdt"] == pytest.approx(0.9955)
    assert result["estimated_exit_slippage_usdt"] == pytest.approx(0.991)
    assert result["net_pnl_usdt"] == pytest.approx(-10.9865)
    assert result["triggered"] is True


def test_9pct_guard_does_not_trigger_before_net_threshold():
    result = ggpbot.calculate_emergency_loss_guard(
        snapshot(mark=99.5, pnl=-5.0), 100.0, fee_rate=0.0005,
        exit_slippage_rate=0.001, entry_qty=10.0)
    assert result["net_pnl_usdt"] > -9.0
    assert result["triggered"] is False


def test_9pct_guard_accounts_for_partial_close_realized_pnl_and_original_entry_fees():
    result = ggpbot.calculate_emergency_loss_guard(
        snapshot(qty=5.0, mark=99.5, pnl=-2.5), 100.0,
        fee_rate=0.0005, exit_slippage_rate=0.001,
        realized_pnl=-4.0, entry_qty=10.0)
    assert result["estimated_fees_usdt"] == pytest.approx(0.9975)
    assert result["net_pnl_usdt"] == pytest.approx(-7.995)


def test_9pct_guard_refuses_incomplete_or_invalid_exchange_economics():
    assert ggpbot.calculate_emergency_loss_guard(snapshot(mark=0), 100.0) is None
    assert ggpbot.calculate_emergency_loss_guard(snapshot(), 0.0) is None
    assert ggpbot.calculate_emergency_loss_guard(snapshot(), 100.0, fee_rate=0.1) is None
    invalid_contract = snapshot()
    invalid_contract.contract_size = 0.0
    assert ggpbot.calculate_emergency_loss_guard(invalid_contract, 100.0) is None


def test_loss_guard_is_independent_and_does_not_mutate_structural_protection():
    source = open(ggpbot.__file__, encoding="utf-8").read()
    start = source.index("def calculate_emergency_loss_guard")
    end = source.index("class LiveTradeManager:", start)
    helper = source[start:end]
    assert "synthetic_sl" not in helper and 'STATE["sl"]' not in helper
    method_start = source.index("def _enforce_independent_9pct_loss_guard")
    method_end = source.index("def manage_live_trade", method_start)
    method = source[method_start:method_end]
    assert "safe_close_position" in method
    assert "INDEPENDENT_9_PERCENT_NET_LOSS_CAP" in method
    assert "synthetic_sl" not in method and 'STATE["sl"]' not in method
