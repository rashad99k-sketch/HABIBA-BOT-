"""Regression checks for LIVE mode activation and exchange entry routing.

These tests do not contact BingX and never submit real orders. They lock the
intended environment contract and prevent signal/analysis state from being
mistaken for a LIVE exchange fill.
"""
from pathlib import Path

import pytest

from ggp_runtime_config import resolve_trading_mode

ROOT = Path(__file__).resolve().parent


@pytest.mark.parametrize(
    "env, expected_paper, expected_live",
    [
        ({}, True, False),
        ({"PAPER_MODE": "true", "ENABLE_LIVE_TRADING": "true",
          "BINGX_API_KEY": "key", "BINGX_API_SECRET": "secret"}, True, False),
        ({"PAPER_MODE": "false", "ENABLE_LIVE_TRADING": "false",
          "BINGX_API_KEY": "key", "BINGX_API_SECRET": "secret"}, True, False),
        ({"PAPER_MODE": "false", "ENABLE_LIVE_TRADING": "true",
          "BINGX_API_KEY": "", "BINGX_API_SECRET": "secret"}, True, False),
        ({"PAPER_MODE": "false", "ENABLE_LIVE_TRADING": "true",
          "BINGX_API_KEY": "key", "BINGX_API_SECRET": "secret"}, False, True),
    ],
)
def test_live_mode_requires_explicit_dual_opt_in_and_credentials(
    env, expected_paper, expected_live
):
    paper, live, _reason = resolve_trading_mode(env)
    assert paper is expected_paper
    assert live is expected_live


def test_runtime_entry_routes_live_orders_through_verified_bingx_gateway():
    bot = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert "if not PAPER_MODE:" in bot
    assert "TradeExecutionService(" in bot
    assert "service.submit_market_entry(" in bot
    assert "if result.state not in {ExecutionState.FILLED}:" in bot
    assert "service.place_and_verify_native_stop(" in bot
    assert 'safe_api_call(ex.create_order, sym, "market"' in bot


def test_signal_readiness_is_not_exchange_execution_confirmation():
    bot = (ROOT / "ggpbot.py").read_text(encoding="utf-8")
    assert "ExecutionState.FILLED" in bot
    assert "ENTRY_READY" not in bot[bot.find("def open_position"):bot.find("def close_position")]


def test_env_template_keeps_paper_as_safe_default_and_live_requires_opt_in():
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "PAPER_MODE=" in template
    assert "ENABLE_LIVE_TRADING=" in template
    assert "# PAPER is the default." in template
