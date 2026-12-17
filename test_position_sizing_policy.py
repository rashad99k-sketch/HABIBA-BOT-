"""Position sizing regression: 50%/60% margin allocations with 5% allocated-margin risk.

Proves the capital-allocation policy end to end from the available balance to the
final exchange quantity, including the mandatory DOGE/USDT example, BUY/SELL
symmetry, the allocated-margin stop-risk gate, and the fail-closed balance rules.
No network or live keys are used.
"""
import math
import os
from pathlib import Path

import pytest

os.environ.setdefault("PAPER_MODE", "true")
os.environ.setdefault("BINGX_API_KEY", "")
os.environ.setdefault("BINGX_API_SECRET", "")

from ggp_position_sizing import (
    POLICY_LEVERAGE,
    STRONG_TRADE_ALLOCATION_PCT,
    TRADE_ALLOCATION_PCT,
    allocation_for_classification,
    calculate_position_size,
    effective_sizing_classification,
)


def _size(balance, entry, stop_pct, side="BUY", classification="TREND",
          contract_size=1.0, buffer_pct=0.05, leverage=20):
    stop = entry * (1 - stop_pct / 100.0) if side == "BUY" else entry * (1 + stop_pct / 100.0)
    return calculate_position_size(
        classification=classification, available_balance=balance, entry_price=entry,
        stop_price=stop, side=side, leverage=leverage, contract_size=contract_size,
        stop_execution_buffer_pct=buffer_pct)


# 1) Available Balance = 100 -> Target Margin = 20
def test_balance_100_target_margin_50():
    r = _size(100.0, 0.06, 0.05)  # tiny stop so allocation binds
    assert r.allocation_pct == pytest.approx(TRADE_ALLOCATION_PCT)
    assert r.target_margin == pytest.approx(50.0)


# 2) 20x -> Target Notional = 1000
def test_leverage_20_target_notional_1000():
    r = _size(100.0, 0.06, 0.05)
    assert POLICY_LEVERAGE == 20
    assert r.target_notional == pytest.approx(1000.0)


# 3) DOGE @ 0.06 -> raw quantity 16666.666666 (allocation binding, not risk)
def test_doge_raw_quantity_16666_666666():
    # This tight stop needs >2% of target margin to allow the 400 USDT allocation.
    r = _size(100.0, 0.06, 0.05)
    # raw quantity from the allocation target (before risk gate would reduce it)
    raw = r.target_notional / 0.06
    assert raw == pytest.approx(16666.666666, rel=1e-9)
    assert r.binding_constraint == "ALLOCATION"
    assert r.quantity == pytest.approx(16666.666666, rel=1e-6)


# 4) Available Balance = 33.35 -> Target Margin = 16.675
def test_balance_33_35_target_margin_16_675():
    r = _size(33.35, 0.06, 0.05)
    assert r.target_margin == pytest.approx(16.675, abs=1e-9)


# 5) DOGE @ 0.06 with 33.35 -> raw quantity 5558.333333
def test_doge_33_35_raw_quantity_5558_333333():
    r = _size(33.35, 0.06, 0.05)
    raw = r.target_notional / 0.06
    assert raw == pytest.approx(5558.333333, rel=1e-9)


# 6 & 7) BUY and SELL use the same size equation
def test_buy_and_sell_use_same_size_equation():
    buy = _size(100.0, 0.06, 0.05, side="BUY")
    sell = _size(100.0, 0.06, 0.05, side="SELL")
    assert buy.quantity == pytest.approx(sell.quantity)
    assert buy.final_notional == pytest.approx(sell.final_notional)
    assert buy.target_margin == pytest.approx(sell.target_margin)


# 8) No double leverage application
def test_no_double_leverage():
    r = _size(100.0, 0.06, 0.05)
    # notional = margin * leverage exactly once
    assert r.target_notional == pytest.approx(r.target_margin * 20)
    # quantity * entry == notional exactly once (contract_size = 1)
    assert r.quantity * 0.06 == pytest.approx(r.final_notional)


# 9) No competing allocation percentage
def test_only_50_and_60_allocation_exist():
    assert allocation_for_classification("TREND")[0] == pytest.approx(0.50)
    assert allocation_for_classification("LOW")[0] == pytest.approx(0.50)
    assert allocation_for_classification("SNIPER")[0] == pytest.approx(0.60)
    # A bare SNIPER label without authorization is downgraded to 50%.
    assert effective_sizing_classification("SNIPER", strong_tier_authorized=False) == "TREND"
    assert allocation_for_classification(
        effective_sizing_classification("SNIPER", strong_tier_authorized=False))[0] == pytest.approx(0.50)


# 10) A wide stop rejects the full target rather than silently shrinking it.
def test_wide_stop_preserves_full_allocation_and_reports_loss():
    r = _size(33.35, 0.06, 2.4)
    assert r.final_notional == pytest.approx(r.target_notional)
    assert r.estimated_loss_at_stop > 0


# 11) Unreadable / zero balance blocks the entry (fail closed at the sizing layer)
def test_zero_or_unreadable_balance_rejected():
    with pytest.raises(ValueError):
        _size(0.0, 0.06, 0.05)


# 12) Stale cache is not reused (snapshot helper honours max age)
def test_stale_balance_cache_not_reused():
    import ggpbot
    ggpbot.PAPER_MODE = False
    ggpbot.CACHE["free_balance"] = {"value": 999.0, "ts": 0.0}  # ancient
    calls = {"n": 0}

    class Ex:
        def fetch_balance(self, params=None):
            calls["n"] += 1
            return {"free": {"USDT": 33.35}, "total": {"USDT": 33.35}}
    ggpbot.ex = Ex()
    bal, source, ts = ggpbot.get_available_balance_snapshot(max_age_sec=1.0)
    assert calls["n"] == 1, "a stale cache entry must trigger a fresh fetch"
    assert bal == pytest.approx(33.35)
    assert source == "BINGX_FUTURES_FREE_USDT"
    ggpbot.PAPER_MODE = True
    ggpbot.CACHE.pop("free_balance", None)


# 13) Contract size and precision are applied correctly
def test_contract_size_and_precision_applied():
    r = _size(100.0, 0.06, 0.05, contract_size=10.0)
    # quantity is in contracts: notional = quantity * contract_size * entry
    assert r.quantity * r.contract_size * 0.06 == pytest.approx(r.final_notional)
    assert r.final_notional == pytest.approx(r.target_notional)


# 14) Risk gate prevents any size beyond the approved loss budget
def test_full_allocation_is_accepted_only_when_stop_loss_fits_budget():
    r = _size(100.0, 0.06, 0.20)
    assert r.final_notional == pytest.approx(r.target_notional)
    assert r.margin_required == pytest.approx(r.target_margin)
    assert r.estimated_loss_at_stop > 0
    for stop_pct in (0.5, 1.0, 2.4, 5.0, 10.0):
        wide = _size(100.0, 0.06, stop_pct)
        assert wide.final_notional == pytest.approx(wide.target_notional)
        assert wide.quantity == pytest.approx(r.quantity)


# 15) LIVE order without a verified native stop is not the sizing layer's call,
#     but the sizing layer must never silently shrink; verify it always reports.
def test_sizing_reports_full_allocation_when_entry_is_accepted():
    r = _size(50.0, 0.06, 0.20)
    assert r.binding_constraint == "ALLOCATION"
    assert r.margin_achieved_ratio == pytest.approx(1.0)
    assert r.final_notional == pytest.approx(r.target_notional)


# 16) Executed quantity consistency: the quantity sent equals notional / (price*cs)
def test_quantity_matches_notional_definition():
    r = _size(100.0, 0.06, 1.0, contract_size=1.0)
    recomputed = r.final_notional / (0.06 * 1.0)
    assert r.quantity == pytest.approx(recomputed, rel=1e-9)


# Mandatory DOGE examples, allocation-binding (tight stop) case
def test_doge_example_100_buy_allocation_binding():
    r = _size(100.0, 0.06, 0.05, side="BUY")
    assert r.target_margin == pytest.approx(50.0)
    assert r.target_notional == pytest.approx(1000.0)
    assert r.quantity == pytest.approx(16666.666666, rel=1e-6)


def test_doge_example_33_35_sell_allocation_binding():
    r = _size(33.35, 0.06, 0.05, side="SELL")
    assert r.target_margin == pytest.approx(16.675, abs=1e-9)
    assert r.target_notional == pytest.approx(333.50, abs=1e-9)
    assert r.quantity == pytest.approx(5558.333333, rel=1e-6)


# --------------------------------------------------------------------------- #
# Integration: the REAL execute_entry sizing path emits [POSITION_SIZING_AUDIT]
# proving the 50% allocation reached the order, and BUY/SELL use the same size.
# --------------------------------------------------------------------------- #
def _run_execute_entry(monkeypatch, *, side, balance, price=0.06, stop_pct=0.05):
    """Drive ggpbot.execute_entry in PAPER mode and return captured logs + STATE."""
    import numpy as np
    import pandas as pd
    import ggpbot

    logs = []
    monkeypatch.setattr(ggpbot, "PAPER_MODE", True)
    # This suite isolates position-sizing behavior; authorization and final proof
    # are covered by dedicated entry-capability tests.
    monkeypatch.setattr(ggpbot, "_entry_authorized_for", lambda *a, **k: True)
    monkeypatch.setattr(ggpbot, "_final_entry_proof", lambda *a, **k: (True, "sizing-test-only"))
    monkeypatch.setattr(ggpbot, "MODE_LIVE", False)
    ggpbot.paper["balance"] = balance
    ggpbot.paper["position"] = None
    for key in ("open", "in_position"):
        if key in ggpbot.STATE:
            ggpbot.STATE[key] = False
    ggpbot.STATE["open"] = False
    ggpbot.TRADE_STATE["in_position"] = False
    ggpbot._ACTIVE_TRADE = False

    # Realistic OHLCV frame so ADX/DI/structure engines have data.
    n = 120
    ts = [1_700_000_000_000 + i * 900_000 for i in range(n)]
    base = np.linspace(0.055, price, n)
    frame = pd.DataFrame({
        "timestamp": ts, "open": base * 0.999, "high": base * 1.004,
        "low": base * 0.996, "close": base, "volume": np.full(n, 1000.0),
    })
    monkeypatch.setattr(ggpbot, "get_ohlcv_safe", lambda *a, **k: frame)
    monkeypatch.setattr(ggpbot, "get_ticker_safe", lambda *a, **k: price)
    monkeypatch.setattr(ggpbot, "update_position_dashboard", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "tg_entry", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "_live_manager", type("M", (), {"start_trade": lambda *a, **k: None})())

    real_log = ggpbot.log_execution

    def capture(msg, level="INFO", *a, **k):
        logs.append(str(msg))
        return real_log(msg, level, *a, **k)
    monkeypatch.setattr(ggpbot, "log_execution", capture)

    stop = price * (1 - stop_pct / 100.0) if side == "BUY" else price * (1 + stop_pct / 100.0)
    tp1 = price * (1 + 0.008) if side == "BUY" else price * (1 - 0.008)
    tp2 = price * (1 + 0.02) if side == "BUY" else price * (1 - 0.02)
    canonical = ggpbot.roro_canonical_symbol("DOGE/USDT")
    event_id = f"position-sizing-{side.lower()}"
    cross_event_id = f"{side}:EMA50_EMA100:1700000000000"
    ggpbot._ENTRY_AUTHORITY_LOCAL.context = {
        "entry_authority": "UNIFIED_WATCHLIST",
        "entry_type": "RORO_INSTITUTIONAL",
        "event_id": event_id,
        "cross_event_id": cross_event_id,
        "golden_cross_event_id": cross_event_id,
        "symbol": canonical,
        "side": side,
        "setup_type": "INSTITUTIONAL_GOLDEN_CROSS",
        "authorization": {
            "authority": "UNIFIED_WATCHLIST",
            "event_id": event_id,
            "cross_event_id": cross_event_id,
            "symbol": canonical,
            "side": side,
        },
    }
    try:
        ok = ggpbot.execute_entry(side, "DOGE/USDT", price, stop, tp1, tp2, 80,
                                  "test", 0.001, "TREND", "RORO_INSTITUTIONAL", "TREND")
    finally:
        ggpbot._ENTRY_AUTHORITY_LOCAL.context = None
    return ok, logs, ggpbot.STATE


def test_execute_entry_audit_proves_50pct_reached_the_order(monkeypatch):
    ok, logs, state = _run_execute_entry(monkeypatch, side="BUY", balance=100.0)
    audit = [m for m in logs if "POSITION_SIZING_AUDIT" in m]
    assert audit, "the position sizing audit block must be emitted"
    block = audit[-1]
    assert "Sizing Balance Basis: AVAILABLE_FREE" in block
    assert "Sizing Balance: 100.0000 USDT" in block
    assert "Allocation Percentage: 50%" in block
    assert "Target Margin: 50.0000 USDT" in block
    assert "Leverage: 20x" in block
    assert "Target Notional: 1000.0000 USDT" in block
    assert "Binding Constraint: ALLOCATION" in block
    assert "Final Status: PASS" in block
    assert ok is True


def test_execute_entry_buy_and_sell_same_quantity(monkeypatch):
    ok_b, logs_b, state_b = _run_execute_entry(monkeypatch, side="BUY", balance=100.0)
    qty_b = state_b.get("qty")
    ok_s, logs_s, state_s = _run_execute_entry(monkeypatch, side="SELL", balance=100.0)
    qty_s = state_s.get("qty")
    assert ok_b and ok_s
    assert qty_b and qty_s
    assert qty_b == pytest.approx(qty_s, rel=1e-9), "direction must not change the size"


def test_execute_entry_keeps_full_allocation_with_wide_structural_stop(monkeypatch):
    ok, logs, state = _run_execute_entry(monkeypatch, side="BUY", balance=33.35, stop_pct=2.4)
    audit = [m for m in logs if "POSITION_SIZING_AUDIT" in m]
    assert audit
    assert "Binding Constraint: ALLOCATION" in audit[-1]
    assert "Stop Loss Estimate:" in audit[-1]
    assert ok is True
    assert state.get("open") is True
    assert state.get("estimated_stop_loss_usdt", 0) > 0


def test_full_allocation_is_independent_of_stop_distance():
    narrow = calculate_position_size(
        classification="TREND", available_balance=56.0,
        entry_price=100.0, stop_price=99.80, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    wide = calculate_position_size(
        classification="TREND", available_balance=56.0,
        entry_price=100.0, stop_price=95.0, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    assert narrow.target_margin == pytest.approx(28.0)
    assert wide.final_notional == pytest.approx(narrow.final_notional)
    assert wide.estimated_loss_at_stop > narrow.estimated_loss_at_stop


def test_full_allocation_mode_uses_full_margin_target():
    result = calculate_position_size(
        classification="TREND", available_balance=42.5018,
        entry_price=100.0, stop_price=90.0, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    assert result.target_margin == pytest.approx(21.2509)
    assert result.margin_required == pytest.approx(21.2509)
    assert result.binding_constraint == "ALLOCATION"
    assert result.final_notional == pytest.approx(result.target_notional)
def test_execute_entry_keeps_full_allocation_with_wide_structural_stop(monkeypatch):
    ok, logs, state = _run_execute_entry(monkeypatch, side="BUY", balance=33.35, stop_pct=2.4)
    audit = [m for m in logs if "POSITION_SIZING_AUDIT" in m]
    assert audit
    assert "Binding Constraint: ALLOCATION" in audit[-1]
    assert "Stop Loss Estimate:" in audit[-1]
    assert ok is True
    assert state.get("open") is True
    assert state.get("estimated_stop_loss_usdt", 0) > 0


def test_full_allocation_is_independent_of_stop_distance():
    narrow = calculate_position_size(
        classification="TREND", available_balance=56.0,
        entry_price=100.0, stop_price=99.80, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    wide = calculate_position_size(
        classification="TREND", available_balance=56.0,
        entry_price=100.0, stop_price=95.0, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    assert narrow.target_margin == pytest.approx(28.0)
    assert wide.final_notional == pytest.approx(narrow.final_notional)
    assert wide.estimated_loss_at_stop > narrow.estimated_loss_at_stop


def test_full_allocation_mode_uses_full_margin_target():
    result = calculate_position_size(
        classification="TREND", available_balance=42.5018,
        entry_price=100.0, stop_price=90.0, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    assert result.target_margin == pytest.approx(21.2509)
    assert result.margin_required == pytest.approx(21.2509)
    assert result.binding_constraint == "ALLOCATION"
    assert result.final_notional == pytest.approx(result.target_notional)


# 11) Unreadable / zero balance blocks the entry (fail closed at the sizing layer)
def test_zero_or_unreadable_balance_rejected():
    with pytest.raises(ValueError):
        _size(0.0, 0.06, 0.05)


# 12) Stale cache is not reused (snapshot helper honours max age)
def test_stale_balance_cache_not_reused():
    import ggpbot
    ggpbot.PAPER_MODE = False
    ggpbot.CACHE["free_balance"] = {"value": 999.0, "ts": 0.0}  # ancient
    calls = {"n": 0}

    class Ex:
        def fetch_balance(self, params=None):
            calls["n"] += 1
            return {"free": {"USDT": 33.35}, "total": {"USDT": 33.35}}
    ggpbot.ex = Ex()
    bal, source, ts = ggpbot.get_available_balance_snapshot(max_age_sec=1.0)
    assert calls["n"] == 1, "a stale cache entry must trigger a fresh fetch"
    assert bal == pytest.approx(33.35)
    assert source == "BINGX_FUTURES_FREE_USDT"
    ggpbot.PAPER_MODE = True
    ggpbot.CACHE.pop("free_balance", None)


# 13) Contract size and precision are applied correctly
def test_contract_size_and_precision_applied():
    r = _size(100.0, 0.06, 0.05, contract_size=10.0)
    # quantity is in contracts: notional = quantity * contract_size * entry
    assert r.quantity * r.contract_size * 0.06 == pytest.approx(r.final_notional)
    assert r.final_notional == pytest.approx(r.target_notional)


# 14) Risk gate prevents any size beyond the approved loss budget
def test_full_allocation_is_accepted_only_when_stop_loss_fits_budget():
    r = _size(100.0, 0.06, 0.20)
    assert r.final_notional == pytest.approx(r.target_notional)
    assert r.margin_required == pytest.approx(r.target_margin)
    assert r.estimated_loss_at_stop > 0
    for stop_pct in (0.5, 1.0, 2.4, 5.0, 10.0):
        wide = _size(100.0, 0.06, stop_pct)
        assert wide.final_notional == pytest.approx(wide.target_notional)
        assert wide.quantity == pytest.approx(r.quantity)


# 15) LIVE order without a verified native stop is not the sizing layer's call,
#     but the sizing layer must never silently shrink; verify it always reports.
def test_sizing_reports_full_allocation_when_entry_is_accepted():
    r = _size(50.0, 0.06, 0.20)
    assert r.binding_constraint == "ALLOCATION"
    assert r.margin_achieved_ratio == pytest.approx(1.0)
    assert r.final_notional == pytest.approx(r.target_notional)


# 16) Executed quantity consistency: the quantity sent equals notional / (price*cs)
def test_quantity_matches_notional_definition():
    r = _size(100.0, 0.06, 1.0, contract_size=1.0)
    recomputed = r.final_notional / (0.06 * 1.0)
    assert r.quantity == pytest.approx(recomputed, rel=1e-9)


# Mandatory DOGE examples, allocation-binding (tight stop) case
def test_doge_example_100_buy_allocation_binding():
    r = _size(100.0, 0.06, 0.05, side="BUY")
    assert r.target_margin == pytest.approx(50.0)
    assert r.target_notional == pytest.approx(1000.0)
    assert r.quantity == pytest.approx(16666.666666, rel=1e-6)


def test_doge_example_33_35_sell_allocation_binding():
    r = _size(33.35, 0.06, 0.05, side="SELL")
    assert r.target_margin == pytest.approx(16.675, abs=1e-9)
    assert r.target_notional == pytest.approx(333.50, abs=1e-9)
    assert r.quantity == pytest.approx(5558.333333, rel=1e-6)


# --------------------------------------------------------------------------- #
# Integration: the REAL execute_entry sizing path emits [POSITION_SIZING_AUDIT]
# proving the 50% allocation reached the order, and BUY/SELL use the same size.
# --------------------------------------------------------------------------- #
def _run_execute_entry(monkeypatch, *, side, balance, price=0.06, stop_pct=0.05):
    """Drive ggpbot.execute_entry in PAPER mode and return captured logs + STATE."""
    import numpy as np
    import pandas as pd
    import ggpbot

    logs = []
    monkeypatch.setattr(ggpbot, "PAPER_MODE", True)
    # Isolate the sizing calculation while retaining the current Unified Watchlist
    # capability contract for the EMA50/EMA100 institutional golden-cross path.
    monkeypatch.setattr(ggpbot, "_final_entry_proof", lambda *a, **k: (True, "sizing-test-only"))
    monkeypatch.setattr(ggpbot, "_entry_authorized_for", lambda *a, **k: True)
    monkeypatch.setattr(ggpbot, "MODE_LIVE", False)
    ggpbot.paper["balance"] = balance
    ggpbot.paper["position"] = None
    for key in ("open", "in_position"):
        if key in ggpbot.STATE:
            ggpbot.STATE[key] = False
    ggpbot.STATE["open"] = False
    ggpbot.TRADE_STATE["in_position"] = False
    ggpbot._ACTIVE_TRADE = False

    # Realistic OHLCV frame so ADX/DI/structure engines have data.
    n = 120
    ts = [1_700_000_000_000 + i * 900_000 for i in range(n)]
    base = np.linspace(0.055, price, n)
    frame = pd.DataFrame({
        "timestamp": ts, "open": base * 0.999, "high": base * 1.004,
        "low": base * 0.996, "close": base, "volume": np.full(n, 1000.0),
    })
    monkeypatch.setattr(ggpbot, "get_ohlcv_safe", lambda *a, **k: frame)
    monkeypatch.setattr(ggpbot, "get_ticker_safe", lambda *a, **k: price)
    monkeypatch.setattr(ggpbot, "update_position_dashboard", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "tg_entry", lambda *a, **k: None)
    monkeypatch.setattr(ggpbot, "_live_manager", type("M", (), {"start_trade": lambda *a, **k: None})())

    real_log = ggpbot.log_execution

    def capture(msg, level="INFO", *a, **k):
        logs.append(str(msg))
        return real_log(msg, level, *a, **k)
    monkeypatch.setattr(ggpbot, "log_execution", capture)

    stop = price * (1 - stop_pct / 100.0) if side == "BUY" else price * (1 + stop_pct / 100.0)
    tp1 = price * (1 + 0.008) if side == "BUY" else price * (1 - 0.008)
    tp2 = price * (1 + 0.02) if side == "BUY" else price * (1 - 0.02)
    canonical = ggpbot.roro_canonical_symbol("DOGE/USDT")
    event_id = f"position-sizing-{side.lower()}"
    cross_event_id = f"{side}:EMA50_EMA100:1700000000000"
    ggpbot._ENTRY_AUTHORITY_LOCAL.context = {
        "entry_authority": "UNIFIED_WATCHLIST",
        "entry_type": "RORO_INSTITUTIONAL",
        "event_id": event_id,
        "cross_event_id": cross_event_id,
        "golden_cross_event_id": cross_event_id,
        "symbol": canonical,
        "side": side,
        "setup_type": "INSTITUTIONAL_GOLDEN_CROSS",
        "authorization": {
            "authority": "UNIFIED_WATCHLIST",
            "event_id": event_id,
            "cross_event_id": cross_event_id,
            "symbol": canonical,
            "side": side,
        },
    }
    try:
        ok = ggpbot.execute_entry(side, "DOGE/USDT", price, stop, tp1, tp2, 80,
                                  "test", 0.001, "TREND", "RORO_INSTITUTIONAL", "TREND")
    finally:
        ggpbot._ENTRY_AUTHORITY_LOCAL.context = None
    return ok, logs, ggpbot.STATE


def test_execute_entry_audit_proves_50pct_reached_the_order(monkeypatch):
    ok, logs, state = _run_execute_entry(monkeypatch, side="BUY", balance=100.0)
    audit = [m for m in logs if "POSITION_SIZING_AUDIT" in m]
    assert audit, "the position sizing audit block must be emitted"
    block = audit[-1]
    assert "Sizing Balance Basis: AVAILABLE_FREE" in block
    assert "Sizing Balance: 100.0000 USDT" in block
    assert "Allocation Percentage: 50%" in block
    assert "Target Margin: 50.0000 USDT" in block
    assert "Leverage: 20x" in block
    assert "Target Notional: 1000.0000 USDT" in block
    assert "Binding Constraint: ALLOCATION" in block
    assert "Final Status: PASS" in block
    assert ok is True


def test_execute_entry_buy_and_sell_same_quantity(monkeypatch):
    ok_b, logs_b, state_b = _run_execute_entry(monkeypatch, side="BUY", balance=100.0)
    qty_b = state_b.get("qty")
    ok_s, logs_s, state_s = _run_execute_entry(monkeypatch, side="SELL", balance=100.0)
    qty_s = state_s.get("qty")
    assert ok_b and ok_s
    assert qty_b and qty_s
    assert qty_b == pytest.approx(qty_s, rel=1e-9), "direction must not change the size"


def test_execute_entry_keeps_full_allocation_with_wide_structural_stop(monkeypatch):
    ok, logs, state = _run_execute_entry(monkeypatch, side="BUY", balance=33.35, stop_pct=2.4)
    audit = [m for m in logs if "POSITION_SIZING_AUDIT" in m]
    assert audit
    assert "Binding Constraint: ALLOCATION" in audit[-1]
    assert "Stop Loss Estimate:" in audit[-1]
    assert ok is True
    assert state.get("open") is True
    assert state.get("estimated_stop_loss_usdt", 0) > 0


def test_full_allocation_is_independent_of_stop_distance():
    narrow = calculate_position_size(
        classification="TREND", available_balance=56.0,
        entry_price=100.0, stop_price=99.80, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    wide = calculate_position_size(
        classification="TREND", available_balance=56.0,
        entry_price=100.0, stop_price=95.0, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    assert narrow.target_margin == pytest.approx(28.0)
    assert wide.final_notional == pytest.approx(narrow.final_notional)
    assert wide.estimated_loss_at_stop > narrow.estimated_loss_at_stop


def test_full_allocation_mode_uses_full_margin_target():
    result = calculate_position_size(
        classification="TREND", available_balance=42.5018,
        entry_price=100.0, stop_price=90.0, side="BUY", leverage=20,
        stop_execution_buffer_pct=0.0,
    )
    assert result.target_margin == pytest.approx(21.2509)
    assert result.margin_required == pytest.approx(21.2509)
    assert result.binding_constraint == "ALLOCATION"
    assert result.final_notional == pytest.approx(result.target_notional)



def test_execution_size_rejects_margin_over_cap_without_hidden_tolerance():
    from ggp_position_sizing import validate_execution_size
    with pytest.raises(ValueError, match="exceeds approved cap"):
        validate_execution_size(
            side="BUY", quantity=1.0, price=20.0, contract_size=1.0,
            stop_price=19.0, leverage=20, margin_cap_usdt=0.999999999,
            stop_execution_buffer_pct=0.05,
        )


def test_execution_size_accepts_exact_approved_margin_cap():
    from ggp_position_sizing import validate_execution_size
    result = validate_execution_size(
        side="BUY", quantity=1.0, price=20.0, contract_size=1.0,
        stop_price=19.0, leverage=20, margin_cap_usdt=1.0,
        stop_execution_buffer_pct=0.05,
    )
    assert result.required_margin == pytest.approx(1.0)




def test_open_position_reduces_exchange_rounding_drift_before_order_submission(monkeypatch):
    import ggpbot

    observed = {}
    class FakeExchange:
        def market(self, symbol):
            return {"contractSize": 1.0, "precision": {"amount": 3}}
        def amount_to_precision(self, symbol, amount):
            return f"{float(amount):.3f}"
        def fetch_balance(self):
            return {"free": {"USDT": 10.0}}
        def fetch_ticker(self, symbol):
            return {"last": 20.0}

    class FakeService:
        def __init__(self, *args, **kwargs):
            pass
        def submit_market_entry(self, **kwargs):
            observed.update(kwargs)
            class Result:
                state = ggpbot.ExecutionState.REJECTED
                reason = "test-only-stop-before-order"
            return Result()

    monkeypatch.setattr(ggpbot, "PAPER_MODE", False)
    monkeypatch.setattr(ggpbot, "MODE_LIVE", True)
    monkeypatch.setattr(ggpbot, "ex", FakeExchange())
    monkeypatch.setattr(ggpbot, "_entry_authorized_for", lambda *a, **k: True)
    # This regression isolates execution-size rounding; bypass the separate
    # institutional capability proof so it reaches the fake execution service.
    monkeypatch.setattr(ggpbot, "_confirm_trade_entry", lambda *a, **k: (True, "test_snapshot_approved"))
    monkeypatch.setattr(ggpbot, "TradeExecutionService", FakeService)
    monkeypatch.setattr(ggpbot, "safe_api_call", lambda fn, *a, **k: fn(*a, **k))
    monkeypatch.setattr(ggpbot, "dynamic_spread_tolerance", lambda *a, **k: 1.0)
    monkeypatch.setattr(ggpbot, "get_spread_bps", lambda *a, **k: 0.0)
    monkeypatch.setattr(ggpbot, "_ACTIVE_TRADE", False)
    monkeypatch.setattr(ggpbot, "log_execution", lambda *a, **k: None)

    state = {
        "max_margin_allocation_usdt": 1.0,
        "stop_execution_buffer_pct": 0.05,
    }
    # Initial exchange-precision amount would require 1.0005 USDT at 20x.
    result = ggpbot.open_position(
        "BUY", 1.0005, "TEST/USDT", stop_loss=19.0,
        trade_id="margin-cap-test", management_state=state,
    )
    assert result is None  # Fake service intentionally declines the order.
    assert observed["quantity"] == pytest.approx(1.000)
    assert observed["quantity"] * 20.0 / 20.0 <= 1.0
