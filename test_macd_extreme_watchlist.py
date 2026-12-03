import pytest

from macd_extreme_watchlist import (
    MacdExtremeWatchlist, validate_post_cross_retest, validate_structural_stop,
)


def test_macd_watchlist_event_is_reserved_once():
    watchlist = MacdExtremeWatchlist()
    event = {
        "event_id": "event-1", "symbol": "BTC/USDT:USDT",
        "side": "BUY", "cross_timestamp": 1_000_000,
    }
    watchlist.events[event["event_id"]] = event
    assert watchlist.candidates()[0]["side"] == "BUY"
    assert watchlist.update_state("event-1", "INSTITUTIONAL_ANALYSIS")
    assert watchlist.update_state("event-1", "REJECTED", "weak_zone")
    assert watchlist.candidates() == []
    assert "event-1" in watchlist.consumed


def test_macd_watchlist_restore_requires_fresh_revalidation():
    watchlist = MacdExtremeWatchlist()
    snapshot = {
        "schema_version": 1, "saved_at": 1,
        "events": [{
            "event_id": "event-2", "symbol": "ETH/USDT:USDT",
            "side": "SELL", "cross_timestamp": 1_000_000,
            "extreme_percentile": 0.96,
            "decision_state": "ENTRY_READY",
        }],
        "consumed": {},
    }
    assert watchlist.restore(snapshot, now_ms=1_000_000 + 900_000) == 1
    row = watchlist.candidates()[0]
    assert row["decision_state"] == "WAITING_FOR_CONFIRMATION"
    assert row["fresh_revalidation_required"] is True


def test_restore_discards_legacy_non_extreme_macd_candidates():
    watchlist = MacdExtremeWatchlist()
    snapshot = {
        "schema_version": 1, "saved_at": 1,
        "events": [{
            "event_id": "standard-cross", "symbol": "BTC/USDT:USDT",
            "side": "BUY", "cross_timestamp": 1_000_000,
            "extreme_percentile": 0.52,
        }],
        "consumed": {},
    }
    assert watchlist.restore(snapshot, now_ms=1_900_000) == 0
    assert watchlist.candidates() == []


def test_macd_watchlist_rejects_malformed_snapshot():
    watchlist = MacdExtremeWatchlist()
    assert watchlist.restore([], now_ms=10_000_000) == 0


def test_production_entry_authority_requires_macd_event_and_unified_watchlist():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "ggpbot.py").read_text(encoding="utf-8")
    gate_start = source.index("def _entry_authorized_for(")
    gate_end = source.index("def smart_opportunity_selection(", gate_start)
    gate = source[gate_start:gate_end]
    assert 'context.get("entry_authority") == "UNIFIED_WATCHLIST"' in gate
    assert 'context.get("macd_extreme_event_id")' in gate
    assert 'context.get("macd_cross_side")' in gate
    assert 'str(entry_type or "").upper() == "RORO_INSTITUTIONAL"' in gate


def test_macd_events_are_merged_into_existing_institutional_analyzer():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "ggp_institutional_bridge.py").read_text(encoding="utf-8")
    assert '("macd_extreme_candidates", memory.get("macd_extreme_candidates", []), None)' in source
    assert 'entry["macd_cross_side"] = side' in source
    assert 'entry["macd_event_id"] = str(item.get("macd_event_id") or item.get("event_id") or "")' in source
    assert 'analysis_sides = (' in source
    assert '(macd_side,) if macd_event_id and macd_side in {"BUY", "SELL"}' in source
    assert 'for row in (macd_all_results if macd_event_id else results)' in source


def test_open_position_has_only_one_production_call_site():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "ggpbot.py").read_text(encoding="utf-8")
    assert source.count("def open_position(") == 1
    assert source.count("open_position(side, qty, symbol") == 1
    assert "order = open_position(side, qty, symbol" in source


def test_post_cross_retest_requires_preexisting_zone_and_closed_directional_rejection():
    import pandas as pd

    frame = pd.DataFrame([
        {"timestamp": 900_000, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 10.0},
        {"timestamp": 1_800_000, "open": 99.7, "high": 100.2, "low": 98.8, "close": 100.0, "volume": 12.0},
    ])
    result = validate_post_cross_retest(
        frame, "BUY", 900_000,
        [{"low": 99.0, "high": 100.0, "available_timestamp": 800_000}],
    )
    assert result["ready"] is True
    assert result["state"] == "REJECTION_CONFIRMED"
    assert result["timestamp"] == 1_800_000
    assert result["selected_zone"]["low"] == 99.0
    assert result["selected_zone"]["high"] == 100.0


def test_post_cross_retest_rejects_zone_formed_after_macd_cross():
    import pandas as pd

    frame = pd.DataFrame([
        {"timestamp": 1_800_000, "open": 99.7, "high": 100.2, "low": 98.8, "close": 100.0, "volume": 12.0},
    ])
    result = validate_post_cross_retest(
        frame, "BUY", 900_000,
        [{"low": 99.0, "high": 100.0, "available_timestamp": 1_000_000}],
    )
    assert result["ready"] is False
    assert result["reason"] == "no_causal_pre_cross_zone"


def test_post_cross_retest_waits_when_price_does_not_revisit_zone():
    import pandas as pd

    frame = pd.DataFrame([
        {"timestamp": 1_800_000, "open": 102.0, "high": 103.0, "low": 101.0, "close": 102.5, "volume": 12.0},
    ])
    result = validate_post_cross_retest(
        frame, "BUY", 900_000,
        [{"low": 99.0, "high": 100.0, "available_timestamp": 800_000}],
    )
    assert result["ready"] is False
    assert result["state"] == "WAITING_FOR_RETEST"


def test_post_cross_retest_waits_for_rejection_after_touch():
    import pandas as pd

    frame = pd.DataFrame([
        {"timestamp": 1_800_000, "open": 100.0, "high": 101.0, "low": 99.0, "close": 99.5, "volume": 12.0},
    ])
    result = validate_post_cross_retest(
        frame, "BUY", 900_000,
        [{"low": 99.0, "high": 100.0, "available_timestamp": 800_000}],
    )
    assert result["ready"] is False
    assert result["state"] == "WAITING_FOR_REJECTION"


def test_post_cross_retest_sell_side_is_symmetric():
    import pandas as pd

    frame = pd.DataFrame([
        {"timestamp": 1_800_000, "open": 100.3, "high": 101.2, "low": 99.8, "close": 100.0, "volume": 12.0},
    ])
    result = validate_post_cross_retest(
        frame, "SELL", 900_000,
        [{"low": 100.0, "high": 101.0, "available_timestamp": 800_000}],
    )
    assert result["ready"] is True
    assert result["state"] == "REJECTION_CONFIRMED"


def test_restore_never_reactivates_an_already_consumed_event():
    watchlist = MacdExtremeWatchlist()
    snapshot = {
        "schema_version": 1, "saved_at": 1,
        "events": [{
            "event_id": "consumed-event", "symbol": "BTC/USDT:USDT",
            "side": "BUY", "cross_timestamp": 1_000_000,
        }],
        "consumed": {"consumed-event": 1_000_000},
    }
    assert watchlist.restore(snapshot, now_ms=1_900_000) == 0
    assert watchlist.candidates() == []



def test_repository_order_submission_callsites_are_confined_to_reviewed_execution_modules():
    """AST audit for unified CCXT order methods, generated BingX POST methods and raw order requests."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parent
    excluded = {".git", ".venv", "venv", "__pycache__", "site-packages"}
    write_methods = {
        "create_order", "create_market_order", "create_limit_order",
        "create_stop_market_order", "create_stop_limit_order",
        "swapv1privateposttradeorder", "swapv2privateposttradeorder",
        "swapv1privateposttradecancelreplace", "swapv2privateposttradecancelreplace",
    }
    allowed = {"ggpbot.py", "bingx_execution.py"}
    findings = []

    for path in root.rglob("*.py"):
        if any(part in excluded for part in path.parts) or path.name.startswith("test_"):
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError as exc:
            raise AssertionError(f"cannot audit unparsable Python file {path}: {exc}") from exc
        relative = path.relative_to(root).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr.lower() in write_methods:
                findings.append((relative, node.lineno, node.attr))
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name) and func.id == "getattr" and len(node.args) >= 2:
                target = node.args[1]
                if isinstance(target, ast.Constant) and isinstance(target.value, str):
                    if target.value.lower() in write_methods:
                        findings.append((relative, node.lineno, target.value))
            if isinstance(func, ast.Attribute) and func.attr.lower() in {"request", "fetch2"}:
                constants = [
                    item.value.lower() for item in ast.walk(node)
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                ]
                if any("order" in value and ("trade" in value or "swap" in value) for value in constants) and any(
                    value in {"post", "put"} for value in constants
                ):
                    findings.append((relative, node.lineno, f"{func.attr}:raw-order-write"))
            if isinstance(func, ast.Attribute) and func.attr.lower() in {"post", "put"}:
                constants = [
                    item.value.lower() for item in ast.walk(node)
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                ]
                if any("order" in value and ("trade" in value or "swap" in value) for value in constants):
                    findings.append((relative, node.lineno, f"{func.attr}:http-order-write"))

    assert findings, "order API audit found no call sites; scan may be misconfigured"
    unexpected = [item for item in findings if item[0] not in allowed]
    assert not unexpected, f"unreviewed order-submission ports found: {unexpected}"
    assert any(path == "ggpbot.py" and method.lower() == "create_order" for path, _, method in findings)
    assert sum(1 for path, _, method in findings if path == "bingx_execution.py" and method.lower() == "create_order") == 3



def test_runtime_state_strict_read_rejects_corrupt_json(tmp_path):
    from roro_trade_journal import TradeJournal

    journal = TradeJournal(str(tmp_path / "journal.sqlite"))
    with journal._db() as db:
        db.execute(
            "INSERT INTO runtime_state(state_key,state_json,updated_ts) VALUES(?,?,?)",
            ("macd_extreme_watchlist_v1", "{corrupt-json", 1.0),
        )
    with pytest.raises(ValueError, match="runtime_state_corrupt"):
        journal.get_runtime_state("macd_extreme_watchlist_v1", {}, strict=True)
    assert journal.get_runtime_state("macd_extreme_watchlist_v1", {}) == {}


def test_macd_restore_schema_corruption_disables_entry_persistence(monkeypatch):
    import ggpbot

    class CorruptJournal:
        def get_runtime_state(self, state_key, default=None, *, strict=False):
            return {"schema_version": 99, "events": [], "consumed": {}}

    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", CorruptJournal())
    assert ggpbot._restore_macd_extreme_watchlist() == 0
    assert ggpbot.MEMORY["macd_extreme_persistence_ok"] is False



def test_macd_extreme_watchlist_terminal_rejection_removes_candidate_and_consumes_event():
    watchlist = MacdExtremeWatchlist(max_items=4)
    watchlist.events["bad-event"] = {
        "event_id": "bad-event", "macd_event_id": "bad-event",
        "symbol": "BAD/USDT:USDT", "side": "BUY",
        "cross_timestamp": 1_000_000,
    }
    assert watchlist.update_state("bad-event", "REJECTED", "institutional_setup_failed")
    assert watchlist.candidates() == []
    assert watchlist.consumed["bad-event"] == 1_000_000
    assert watchlist.update_state("bad-event", "CONSUMED", "duplicate") is False


def test_macd_event_side_cannot_be_overwritten_by_other_discovery_sources():
    from ggp_institutional_bridge import merge_candidates

    memory = {
        "macd_extreme_candidates": [{
            "symbol": "BTC/USDT:USDT", "side": "BUY",
            "macd_event_id": "event-buy", "macd_cross_side": "BUY",
            "cross_timestamp": 1_700_000_000_000,
        }],
        "scanner_v2_sell": [{"symbol": "BTC/USDT:USDT", "side": "SELL", "score": 99}],
    }
    merged = merge_candidates(memory)
    assert merged["BTC"]["macd_cross_side"] == "BUY"
    assert merged["BTC"]["macd_event_id"] == "event-buy"
    assert merged["BTC"]["macd_cross_timestamp"] == 1_700_000_000_000
    assert "BUY" in merged["BTC"]["sides"]
    assert "SELL" in merged["BTC"]["sides"]
    # Generic scanner direction is retained only in the sides/ranking evidence;
    # the event's BUY direction is the immutable authorization hypothesis.
    assert "side" not in merged["BTC"]


def test_watchlist_removes_institutionally_rejected_event_and_records_terminal_reason(monkeypatch):
    import pandas as pd
    import ggp_institutional_bridge as bridge
    from roro_institutional import DecisionState

    def fake_analyze(symbol, side, frame, now_ms=None):
        return {
            "symbol": "BTC", "exchange_symbol": symbol, "side": side,
            "decision_state": DecisionState.REJECTED.value,
            "entry_status": DecisionState.REJECTED.value,
            "decision_setup_type": "NONE",
            "decision_reason": "institutional_zone_invalidated",
            "rejection_reasons": ["institutional_zone_invalidated"],
            "structural_stop": None, "score": 0.0,
            "golden_zone": {"score": 0.0},
            "last_update": 1_700_000_000.0,
        }

    monkeypatch.setattr(bridge, "analyze_symbol", fake_analyze)
    frame = pd.DataFrame([{
        "timestamp": 1_700_000_000_000 + i * 900_000,
        "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "volume": 1000.0,
    } for i in range(60)])
    memory = {
        "watchlist": {},
        "macd_extreme_candidates": [{
            "symbol": "BTC/USDT:USDT", "side": "BUY",
            "macd_event_id": "event-terminal",
            "macd_cross_side": "BUY",
            "cross_timestamp": 1_700_000_000_000,
            "score": 10,
        }],
    }
    result = bridge.update_unified_watchlist(
        memory, lambda _symbol: frame, max_items=10, batch_size=10
    )
    assert "BTC" not in result
    assert memory["macd_extreme_terminal_events"]["event-terminal"]["state"] == "REJECTED"
    assert memory["macd_extreme_terminal_events"]["event-terminal"]["reason"] == "institutional_zone_invalidated"


def test_unified_watchlist_is_bounded_and_rotates_candidates(monkeypatch):
    import pandas as pd
    import ggp_institutional_bridge as bridge
    from roro_institutional import DecisionState

    calls = []

    def fake_analyze(symbol, side, frame, now_ms=None):
        return {
            "symbol": symbol.split("/")[0], "exchange_symbol": symbol, "side": side,
            "decision_state": DecisionState.WAITING_FOR_CONFIRMATION.value,
            "entry_status": DecisionState.WAITING_FOR_CONFIRMATION.value,
            "decision_setup_type": "NONE", "decision_reason": "awaiting_setup",
            "structural_stop": None, "score": 1.0,
            "golden_zone": {"score": 0.0}, "last_update": 1_700_000_000.0,
        }

    monkeypatch.setattr(bridge, "analyze_symbol", fake_analyze)
    frame = pd.DataFrame([{
        "timestamp": 1_700_000_000_000 + i * 900_000,
        "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "volume": 1000.0,
    } for i in range(60)])
    memory = {
        "watchlist": {},
        "candidates": [{"symbol": f"COIN{i}/USDT:USDT", "side": "BUY"} for i in range(8)],
    }
    fetch = lambda symbol: (calls.append(symbol) or frame)
    bridge.update_unified_watchlist(memory, fetch, max_items=8, batch_size=3)
    assert len(calls) == 3
    assert memory["unified_watchlist_last_batch_count"] == 3
    bridge.update_unified_watchlist(memory, fetch, max_items=8, batch_size=3)
    assert len(calls) == 6
    assert len(set(calls)) == 6




def test_macd_event_without_institutional_zone_is_terminally_evicted(monkeypatch):
    import pandas as pd
    import ggp_institutional_bridge as bridge
    from roro_institutional import DecisionState

    def fake_analyze(symbol, side, frame, now_ms=None):
        return {
            "symbol": "BTC", "exchange_symbol": symbol, "side": side,
            "decision_state": DecisionState.WAITING_FOR_RETEST.value,
            "entry_status": DecisionState.WAITING_FOR_RETEST.value,
            "decision_setup_type": "TREND_CONTINUATION_RETEST",
            "decision_reason": "waiting_for_fresh_institutional_location",
            "rejection_reasons": ["no_fresh_nearby_order_block_or_fvg"],
            "evidence": ["BULLISH_BOS", "displacement"],
            "structural_stop": None, "score": 55.0,
            "golden_zone": {"score": 0.0}, "last_update": 1_700_000_000.0,
        }

    monkeypatch.setattr(bridge, "analyze_symbol", fake_analyze)
    frame = pd.DataFrame([{
        "timestamp": 1_700_000_000_000 + i * 900_000,
        "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "volume": 1000.0,
    } for i in range(60)])
    memory = {
        "watchlist": {},
        "macd_extreme_candidates": [{
            "symbol": "BTC/USDT:USDT", "side": "BUY",
            "macd_event_id": "event-no-zone",
            "macd_cross_side": "BUY",
            "macd_cross_timestamp": 1_700_000_000_000,
        }],
    }
    result = bridge.update_unified_watchlist(
        memory, lambda _symbol: frame, max_items=10, batch_size=10
    )
    assert "BTC" not in result
    assert memory["macd_extreme_terminal_events"]["event-no-zone"]["state"] == "REJECTED"
    assert "waiting_for_fresh_institutional_location" in memory["macd_extreme_terminal_events"]["event-no-zone"]["reason"]


def test_macd_event_with_valid_structure_waits_for_retest_without_eviction(monkeypatch):
    import pandas as pd
    import ggp_institutional_bridge as bridge
    from roro_institutional import DecisionState

    def fake_analyze(symbol, side, frame, now_ms=None):
        return {
            "symbol": "BTC", "exchange_symbol": symbol, "side": side,
            "decision_state": DecisionState.WAITING_FOR_RETEST.value,
            "entry_status": DecisionState.WAITING_FOR_RETEST.value,
            "decision_setup_type": "TREND_CONTINUATION_RETEST",
            "decision_reason": "waiting_for_post_mss_retest",
            "rejection_reasons": ["post_mss_retest_pending"],
            "evidence": ["BULLISH_BOS", "displacement", "ORDER_BLOCK"],
            "structural_stop": None, "score": 65.0,
            "golden_zone": {"score": 0.0}, "last_update": 1_700_000_000.0,
        }

    monkeypatch.setattr(bridge, "analyze_symbol", fake_analyze)
    frame = pd.DataFrame([{
        "timestamp": 1_700_000_000_000 + i * 900_000,
        "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "volume": 1000.0,
    } for i in range(60)])
    memory = {
        "watchlist": {},
        "macd_extreme_candidates": [{
            "symbol": "BTC/USDT:USDT", "side": "BUY",
            "macd_event_id": "event-wait-retest",
            "macd_cross_side": "BUY",
            "macd_cross_timestamp": 1_700_000_000_000,
        }],
    }
    result = bridge.update_unified_watchlist(
        memory, lambda _symbol: frame, max_items=10, batch_size=10
    )
    assert result["BTC"]["decision_state"] == DecisionState.WAITING_FOR_RETEST.value
    assert "event-wait-retest" not in memory.get("macd_extreme_terminal_events", {})


def test_macd_event_runs_only_its_directional_institutional_analysis(monkeypatch):
    import pandas as pd
    import ggp_institutional_bridge as bridge
    from roro_institutional import DecisionState

    calls = []

    def fake_analyze(symbol, side, frame, now_ms=None):
        calls.append(side)
        return {
            "symbol": "BTC", "exchange_symbol": symbol, "side": side,
            "decision_state": DecisionState.WAITING_FOR_CONFIRMATION.value,
            "entry_status": DecisionState.WAITING_FOR_CONFIRMATION.value,
            "decision_setup_type": "NONE", "decision_reason": "waiting_for_post_retest_trigger",
            "structural_stop": None, "score": 1.0,
            "golden_zone": {"score": 0.0}, "last_update": 1_700_000_000.0,
        }

    monkeypatch.setattr(bridge, "analyze_symbol", fake_analyze)
    frame = pd.DataFrame([{
        "timestamp": 1_700_000_000_000 + i * 900_000,
        "open": 100.0, "high": 101.0, "low": 99.0,
        "close": 100.0, "volume": 1000.0,
    } for i in range(60)])
    memory = {
        "watchlist": {},
        "macd_extreme_candidates": [{
            "symbol": "BTC/USDT:USDT", "side": "BUY",
            "macd_event_id": "event-buy-only",
            "macd_cross_side": "BUY",
            "macd_cross_timestamp": 1_700_000_000_000,
        }],
    }
    result = bridge.update_unified_watchlist(
        memory, lambda _symbol: frame, max_items=10, batch_size=10
    )
    assert calls == ["BUY"]
    assert result["BTC"]["side"] == "BUY"
    assert result["BTC"]["macd_event_id"] == "event-buy-only"


def test_structural_stop_must_clear_the_retested_zone_with_atr_buffer():
    zone = {"low": 99.0, "high": 100.0, "kind": "ORDER_BLOCK"}

    buy_valid = validate_structural_stop("BUY", 98.5, 101.0, zone, 1.0)
    buy_too_close = validate_structural_stop("BUY", 98.9, 101.0, zone, 1.0)
    sell_valid = validate_structural_stop("SELL", 101.5, 99.0, zone, 1.0)
    sell_too_close = validate_structural_stop("SELL", 100.1, 99.0, zone, 1.0)

    assert buy_valid["valid"] is True
    assert buy_too_close["valid"] is False
    assert sell_valid["valid"] is True
    assert sell_too_close["valid"] is False


def test_structural_stop_rejects_wrong_side_and_malformed_zone():
    assert not validate_structural_stop(
        "BUY", 101.0, 100.0, {"low": 99.0, "high": 100.0}, 1.0
    )["valid"]
    assert not validate_structural_stop(
        "SELL", 99.0, 100.0, {"low": 99.0, "high": 100.0}, 1.0
    )["valid"]
    assert not validate_structural_stop(
        "BUY", 98.0, 100.0, {"low": 0.0, "high": 100.0}, 1.0
    )["valid"]



def test_post_cross_retest_prefers_the_zone_used_by_institutional_retest_evidence():
    import pandas as pd

    frame = pd.DataFrame([
        {"timestamp": 900_000, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 10.0},
        {"timestamp": 1_800_000, "open": 99.7, "high": 100.2, "low": 98.8, "close": 100.0, "volume": 12.0},
    ])
    zones = [
        {"kind": "ORDER_BLOCK", "low": 99.0, "high": 100.0, "available_timestamp": 800_000},
        {"kind": "FVG", "low": 99.2, "high": 100.1, "available_timestamp": 850_000},
    ]
    result = validate_post_cross_retest(
        frame, "BUY", 900_000, zones, preferred_zone_kind="FVG"
    )
    assert result["ready"] is True
    assert result["selected_zone"]["kind"] == "FVG"


@pytest.mark.parametrize(
    "side, candle",
    [
        ("BUY", {"timestamp": 900_000, "open": 100.0, "high": 102.0, "low": 98.0, "close": 101.8}),
        ("SELL", {"timestamp": 900_000, "open": 100.0, "high": 102.0, "low": 98.0, "close": 98.2}),
    ],
)
def test_first_extreme_cross_can_enter_on_same_closed_candle_after_institutional_rejection(side, candle):
    import pandas as pd

    frame = pd.DataFrame([candle])
    result = validate_post_cross_retest(
        frame, side, 900_000,
        [{"low": 99.0, "high": 101.0, "available_timestamp": 800_000, "kind": "ORDER_BLOCK"}],
        allow_cross_candle_entry=True,
    )
    assert result["ready"] is True
    assert result["state"] == "REJECTION_CONFIRMED"
    assert result["trigger_type"] == "CROSS_CANDLE"
    assert result["timestamp"] == 900_000
    assert result["selected_zone"]["available_timestamp"] <= 900_000


def test_first_cross_entry_waits_when_cross_candle_does_not_touch_causal_zone():
    import pandas as pd

    frame = pd.DataFrame([{
        "timestamp": 900_000, "open": 102.0, "high": 103.0,
        "low": 101.2, "close": 102.8,
    }])
    result = validate_post_cross_retest(
        frame, "BUY", 900_000,
        [{"low": 99.0, "high": 101.0, "available_timestamp": 800_000}],
        allow_cross_candle_entry=True,
    )
    assert result["ready"] is False
    assert result["state"] == "WAITING_FOR_RETEST"
    assert result["reason"] == "cross_candle_zone_touch_missing"


def test_first_cross_entry_rejects_zone_formed_after_cross():
    import pandas as pd

    frame = pd.DataFrame([{
        "timestamp": 900_000, "open": 100.0, "high": 102.0,
        "low": 98.0, "close": 101.8,
    }])
    result = validate_post_cross_retest(
        frame, "BUY", 900_000,
        [{"low": 99.0, "high": 101.0, "available_timestamp": 900_001}],
        allow_cross_candle_entry=True,
    )
    assert result["ready"] is False
    assert result["reason"] == "no_causal_pre_cross_zone"


def test_entry_authority_accepts_first_cross_proof_but_keeps_durable_event_and_direction_gates():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "ggpbot.py").read_text(encoding="utf-8")
    gate_start = source.index("def _entry_authorized_for(")
    gate_end = source.index("def smart_opportunity_selection(", gate_start)
    gate = source[gate_start:gate_end]
    assert "cross_candle_entry_proof_valid" in gate
    assert "post_cross_retest_proof_valid or cross_candle_entry_proof_valid" in gate
    assert 'context.get("entry_authority") == "UNIFIED_WATCHLIST"' in gate
    assert 'context.get("macd_cross_side")' in gate
    assert "durable_reservation_valid" in gate


def test_scanner_emits_directional_macd_cross_and_analysis_icons(monkeypatch):
    from macd_extreme_prototype import MacdEvent, Side
    import macd_extreme_watchlist as module

    event = MacdEvent(
        event_id="macd-buy-first-cross", symbol="BTC/USDT:USDT",
        side=Side.BUY, cross_timestamp=900_000,
        macd_atr=-2.0, signal_atr=-1.8, histogram_atr=0.2,
        extreme_threshold=-1.0, extreme_percentile=0.05,
    )
    monkeypatch.setattr(module, "detect_extreme_cross", lambda *args, **kwargs: event)
    row = MacdExtremeWatchlist().scan("BTC/USDT:USDT", None, 1_800_000)
    assert row["macd_event_id"] == event.event_id
    assert row["side"] == "BUY"
    assert row["icons"]["macd_cross"] == "🟢"
    assert row["icons"]["macd_lifecycle"] == "🔍"


def test_first_cross_candidate_falls_back_to_later_closed_retest_when_cross_candle_is_not_ready():
    import pandas as pd

    frame = pd.DataFrame([
        {"timestamp": 900_000, "open": 102.0, "high": 103.0, "low": 101.2, "close": 102.8},
        {"timestamp": 1_800_000, "open": 99.5, "high": 100.5, "low": 98.0, "close": 100.3},
    ])
    result = validate_post_cross_retest(
        frame, "BUY", 900_000,
        [{"low": 99.0, "high": 100.0, "available_timestamp": 800_000}],
        allow_cross_candle_entry=True,
    )
    assert result["ready"] is True
    assert result["trigger_type"] == "POST_CROSS_RETEST"
    assert result["timestamp"] == 1_800_000



def test_every_macd_cross_is_visible_and_institutionally_analyzed_immediately(monkeypatch):
    import ggp_institutional_bridge as bridge

    analyzed = []

    def fake_analyze(symbol, side, frame):
        analyzed.append((symbol, side))
        return {
            "symbol": symbol.split("/")[0], "exchange_symbol": symbol, "side": side,
            "decision_state": "WAITING_FOR_RETEST",
            "entry_status": "WAITING_FOR_RETEST",
            "decision_reason": "waiting_for_post_mss_retest",
            "rejection_reasons": ["post_mss_retest_pending"],
            "event_id": None, "structural_stop": None, "score": 50,
            "golden_zone": {"score": 50}, "icons": {},
        }

    monkeypatch.setattr(bridge, "analyze_symbol", fake_analyze)
    memory = {
        "watchlist": {},
        "macd_extreme_candidates": [
            {
                "symbol": "BTC/USDT:USDT", "side": "BUY",
                "macd_event_id": "macd-buy-1", "cross_timestamp": 1_700_000_000_000,
                "extreme_percentile": 0.04,
            },
            {
                "symbol": "ETH/USDT:USDT", "side": "SELL",
                "macd_event_id": "macd-sell-1", "cross_timestamp": 1_700_000_900_000,
                "extreme_percentile": 0.96,
            },
        ],
    }

    # Every active MACD event is analyzed on its own direction even when the
    # ordinary rotating batch is smaller than the MACD event set.
    bridge.update_unified_watchlist(
        memory, lambda _symbol: object(), max_items=20, batch_size=1,
    )

    assert analyzed == [("BTC/USDT:USDT", "BUY"), ("ETH/USDT:USDT", "SELL")]
    assert memory["unified_watchlist_macd_priority_count"] == 2
    assert memory["unified_watchlist_last_batch_count"] == 2
    assert set(memory["watchlist"]) == {"BTC", "ETH"}
    buy = memory["watchlist"]["BTC"]
    sell = memory["watchlist"]["ETH"]
    assert buy["macd_event_id"] == "macd-buy-1"
    assert sell["macd_event_id"] == "macd-sell-1"
    assert buy["macd_label"] == "MACD BUY EXTREME CROSS"
    assert sell["macd_label"] == "MACD SELL EXTREME CROSS"
    assert buy["icons"]["macd_cross"] == "🟢"
    assert sell["icons"]["macd_cross"] == "🔴"
    assert buy["icons"]["macd_lifecycle"] == "🔄"
    assert sell["icons"]["macd_lifecycle"] == "🔄"
    assert buy["macd_analysis_status"] == "WAITING_FOR_RETEST"
    assert sell["macd_analysis_status"] == "WAITING_FOR_RETEST"
    assert buy["decision_state"] == "WAITING_FOR_RETEST"
    assert sell["decision_state"] == "WAITING_FOR_RETEST"
    assert buy["event_id"] is None and sell["event_id"] is None



def test_scanner_labels_non_extreme_cross_as_a_valid_macd_event(monkeypatch):
    from macd_extreme_prototype import MacdEvent, Side
    import macd_extreme_watchlist as module

    event = MacdEvent(
        event_id="macd-buy-standard-cross", symbol="ETH/USDT:USDT",
        side=Side.BUY, cross_timestamp=900_000,
        macd_atr=0.25, signal_atr=0.20, histogram_atr=0.05,
        extreme_threshold=-1.0, extreme_percentile=0.52,
        extreme_confirmed=False,
    )
    monkeypatch.setattr(module, "detect_extreme_cross", lambda *args, **kwargs: event)

    row = MacdExtremeWatchlist().scan("ETH/USDT:USDT", None, 1_800_000)
    assert row is None  # Standard, non-extreme cross is not a production Watchlist event.


def test_dashboard_and_scanner_expose_macd_scan_ready_and_verified_entry_states():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "ggpbot.py").read_text(encoding="utf-8")
    assert "_MACD_EXTREME_SCAN_BATCH_SIZE = min(SCANNER_UNIVERSE_MAX, INSTITUTIONAL_WATCHLIST_MAX_SYMBOLS)" in source
    assert "require_extreme=True" in source
    assert '_MACD_EXTREME_FRAME_CACHE_TTL = _env_float_range("MACD_EXTREME_FRAME_CACHE_TTL", 30.0, 10.0, 60.0)' in source
    assert "cache_ttl = _MACD_EXTREME_FRAME_CACHE_TTL if int(limit) >= 320 else _SCANNER_FRAME_CACHE_TTL" in source
    assert '"macd_extreme_scan_meta": MEMORY.get("macd_extreme_scan_meta", {})' in source
    assert '"macd_execution_status": entry_execution_status' in source
    assert '"ENTRY_SIMULATED" if PAPER_MODE else "ENTRY_VERIFIED"' in source
    assert '"ENTRY_VERIFIED", "ENTRY_SIMULATED"' in source
    assert '"decision_state": "ENTRY_OPEN" if entry_is_verified else "ENTRY_UNRESOLVED"' in source
    assert "MACD CROSS MONITOR" in source
    assert "Missing frames" in source
    assert "EXECUTION:" in source
    bridge_source = (Path(__file__).resolve().parent / "ggp_institutional_bridge.py").read_text(encoding="utf-8")
    assert '"ENTRY_OPEN", "ENTRY_UNRESOLVED"' in bridge_source
    assert "entry_needs_recovery" in source
    assert 'item["macd_execution_status"] = "ENTRY_UNRESOLVED"' in source
    assert 'item_icons["macd_execution"] = "⚠️"' in source
