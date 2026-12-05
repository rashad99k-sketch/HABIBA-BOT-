"""Regression tests for the narrowly scoped LIVE liquidation guard."""
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def test_live_liquidation_guard_is_after_native_stop_verification_and_before_manager():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    live_entry = source[source.index("order = open_position("):source.index("def dynamic_spread_tolerance(")]
    native_verified = live_entry.index('if native_status != "VERIFIED":')
    liquidation_guard = live_entry.index("LIQUIDATION_GUARD")
    manager_start = live_entry.index("_live_manager.start_trade(symbol, side, price, qty, sl, tp1, tp2)")
    assert native_verified < liquidation_guard < manager_start
    assert "fetch_position_tri_state(symbol)" in live_entry
    assert "liquidation_stop_is_safe(" in live_entry
    assert 'if not PAPER_MODE and native_status == "VERIFIED":' in live_entry
    assert 'if PAPER_MODE or native_status == "VERIFIED":' in live_entry


def test_liquidation_guard_blocks_manager_when_exchange_price_is_unavailable():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    live_entry = source[source.index("order = open_position("):source.index("def dynamic_spread_tolerance(")]
    unavailable = live_entry.index('MEMORY["recovery_status"] = "LIQUIDATION_PRICE_UNAVAILABLE"')
    manager_start = live_entry.index("_live_manager.start_trade(symbol, side, price, qty, sl, tp1, tp2)")
    assert unavailable < manager_start
    assert 'STATE.update({"recovery_hold": True})' in live_entry[unavailable:manager_start]
    assert '"execution_unresolved": True' not in live_entry[unavailable:manager_start]
    assert 'globals()["RECOVERY_BLOCK_ENTRIES"] = True' in live_entry[unavailable:manager_start]


def test_unsafe_liquidation_geometry_uses_existing_verified_close_path():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    live_entry = source[source.index("order = open_position("):source.index("def dynamic_spread_tolerance(")]
    unsafe = live_entry.index('MEMORY["recovery_status"] = "LIQUIDATION_NOT_BEYOND_STOP"')
    manager_start = live_entry.index("_live_manager.start_trade(symbol, side, price, qty, sl, tp1, tp2)")
    block = live_entry[unsafe:manager_start]
    close_call = block.index('safe_close_position(symbol, close_reason="LIQUIDATION_BEFORE_NATIVE_SL")')
    assert '"execution_unresolved": True' not in block[:close_call]
    assert 'safe_close_position(symbol, close_reason="LIQUIDATION_BEFORE_NATIVE_SL")' in block
    assert "if STATE.get(\"close_verified\"):" in block
    assert "finalize_trade_with_reality(" in block
    assert 'MEMORY["recovery_status"] = "LIQUIDATION_GUARD_CLOSE_UNRESOLVED"' in block
