import pytest

from trade_protection import (
    MAX_TRADE_LOSS_PCT,
    assess_liquidation_safety,
    estimate_stop_loss,
    live_loss_cap_breached,
)


def test_long_liquidation_before_stop_is_danger():
    result = assess_liquidation_safety(
        side="BUY", entry_price=100, mark_price=96, stop_price=95,
        liquidation_price=95.1, updated_at=100, now=101,
    )
    assert result.status == "DANGER"
    assert result.reason == "liquidation_before_or_inside_stop_buffer"


def test_long_stop_precedes_liquidation():
    result = assess_liquidation_safety(
        side="BUY", entry_price=100, mark_price=98, stop_price=95,
        liquidation_price=90, updated_at=100, now=101,
    )
    assert result.status == "SAFE"


def test_short_liquidation_before_stop_is_danger():
    result = assess_liquidation_safety(
        side="SELL", entry_price=100, mark_price=104, stop_price=105,
        liquidation_price=104.9, updated_at=100, now=101,
    )
    assert result.status == "DANGER"


def test_short_stop_precedes_liquidation():
    result = assess_liquidation_safety(
        side="SELL", entry_price=100, mark_price=102, stop_price=105,
        liquidation_price=110, updated_at=100, now=101,
    )
    assert result.status == "SAFE"


@pytest.mark.parametrize("liq", [None, 0, -1, float("nan"), "bad"])
def test_missing_zero_or_invalid_liquidation_price_is_unknown(liq):
    result = assess_liquidation_safety(
        side="BUY", entry_price=100, mark_price=98, stop_price=95,
        liquidation_price=liq, updated_at=100, now=101,
    )
    assert result.status == "UNKNOWN"


def test_stale_snapshot_is_unknown_not_safe():
    result = assess_liquidation_safety(
        side="BUY", entry_price=100, mark_price=98, stop_price=95,
        liquidation_price=90, updated_at=10, now=50, max_age_seconds=30,
    )
    assert result.status == "UNKNOWN"
    assert result.reason == "stale_exchange_snapshot"


def test_wrong_side_liquidation_or_stop_is_unknown():
    result = assess_liquidation_safety(
        side="BUY", entry_price=100, mark_price=98, stop_price=101,
        liquidation_price=90, updated_at=100, now=101,
    )
    assert result.status == "UNKNOWN"


def test_loss_cap_counts_taker_fees_and_both_sides_of_slippage():
    result = estimate_stop_loss(
        side="BUY", entry_price=100, stop_price=99, quantity=1,
        contract_size=1, leverage=20, margin_usdt=10,
        stop_buffer_pct=0, taker_fee_pct_per_side=0.05,
        slippage_pct_per_side=0.10,
    )
    assert result.price_loss_usdt == pytest.approx(1.0)
    assert result.fee_estimate_usdt == pytest.approx(0.0995)
    assert result.slippage_estimate_usdt == pytest.approx(0.199)
    assert result.loss_pct_of_margin == pytest.approx(12.985)
    assert result.allowed is False


def test_loss_cap_accepts_below_and_exactly_nine_percent():
    below = estimate_stop_loss(
        side="BUY", entry_price=100, stop_price=91.1, quantity=1,
        contract_size=1, leverage=20, margin_usdt=100,
        stop_buffer_pct=0, taker_fee_pct_per_side=0, slippage_pct_per_side=0,
    )
    exact = estimate_stop_loss(
        side="SELL", entry_price=100, stop_price=109, quantity=1,
        contract_size=1, leverage=1, margin_usdt=100,
        stop_buffer_pct=0, taker_fee_pct_per_side=0, slippage_pct_per_side=0,
    )
    assert below.loss_pct_of_margin == pytest.approx(8.9)
    assert below.allowed is True
    assert exact.loss_pct_of_margin == pytest.approx(MAX_TRADE_LOSS_PCT)
    assert exact.allowed is True


def test_loss_cap_rejects_more_than_nine_percent_for_sell_and_contract_size():
    result = estimate_stop_loss(
        side="SELL", entry_price=100, stop_price=101, quantity=2,
        contract_size=5, leverage=20, margin_usdt=100,
        stop_buffer_pct=0, taker_fee_pct_per_side=0, slippage_pct_per_side=0,
    )
    assert result.loss_pct_of_margin == pytest.approx(10.0)
    assert result.allowed is False


@pytest.mark.parametrize("pnl,margin,breached", [(-9, 100, True), (-8.99, 100, False), (0, 100, False)])
def test_live_loss_cap_uses_exchange_unrealized_pnl_and_position_margin(pnl, margin, breached):
    actual, loss_pct, state = live_loss_cap_breached(
        unrealized_pnl_usdt=pnl, margin_usdt=margin,
    )
    assert actual is breached
    assert loss_pct == pytest.approx(max(0, -pnl) / margin * 100)
    assert state == ("LOSS_CAP_BREACH" if breached else "WITHIN_LIMIT")


def test_live_loss_cap_unknown_margin_does_not_claim_safe():
    breached, loss_pct, state = live_loss_cap_breached(
        unrealized_pnl_usdt=-10, margin_usdt=0,
    )
    assert breached is False
    assert loss_pct is None
    assert state == "LOSS_CAP_DATA_UNKNOWN"


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({"liquidation_price": 0.0}, "UNKNOWN"),
        ({"liquidation_price": 95.1}, "DANGER"),
        ({"unrealized_pnl_usdt": -0.9}, "LOSS_CAP_BREACH"),
    ],
)
def test_live_manager_protection_decision_is_fail_closed_and_uses_exchange_margin(monkeypatch, overrides, expected):
    import time
    from types import SimpleNamespace
    import ggpbot

    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    fields = {
        "side": "BUY", "entry": 100.0, "mark_price": 98.0,
        "sl": 95.0, "synthetic_sl": 95.0, "liquidation_price": 90.0,
        "native_sl_original_price": 95.0,
        "margin": 10.0, "unrealized_pnl_usdt": 0.0,
        "exchange_snapshot_updated_at": time.time(), "remaining_qty": 1.0,
        "trade_id": "MOCK-PROTECTION", "pending_close_order_id": None,
        "pending_close_client_order_id": None,
    }
    fields.update(overrides)
    for key, value in fields.items():
        monkeypatch.setitem(ggpbot.STATE, key, value)
    monkeypatch.setattr(ggpbot, "LIQUIDATION_GUARD_ENTRIES_BLOCKED", False)
    result = ggpbot.LiveTradeManager._evaluate_protection_snapshot(
        SimpleNamespace(), "BTC/USDT:USDT", time.time())
    assert result == expected
    if expected != "SAFE":
        assert ggpbot.LIQUIDATION_GUARD_ENTRIES_BLOCKED is True
    if expected in {"DANGER", "LOSS_CAP_BREACH"}:
        assert ggpbot.STATE["emergency_exit"] is True
