"""Regression tests for the single, verified LIVE entry path.

The former execute_entry liquidity veto duplicated the spread check in
open_position and introduced a second mandatory order-book request plus
hard-coded depth/slippage thresholds before the exchange gateway.
"""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def _function_calls(source: str, function_name: str) -> set[str]:
    tree = ast.parse(source)
    target = next(
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == function_name
    )
    calls = set()
    for node in ast.walk(target):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                calls.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                calls.add(node.func.attr)
    return calls


def test_execute_entry_does_not_apply_a_second_orderbook_liquidity_veto():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    calls = _function_calls(source, "execute_entry")

    # The institutional analysis and sizing checks remain upstream. The
    # established spread validation is retained at open_position; execute_entry
    # must not make a second direct order-book request or impose another
    # 1.25x-depth / 1.5x-slippage hard veto before reaching that gateway.
    assert "fetch_orderbook" not in calls


def test_open_position_keeps_spread_and_verified_bingx_execution_gates():
    source = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    calls = _function_calls(source, "open_position")

    assert "get_spread_bps" in calls
    assert "submit_market_entry" in calls
    assert "place_and_verify_native_stop" in calls
