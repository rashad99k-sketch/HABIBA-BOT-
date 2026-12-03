import pytest

from macd_extreme_watchlist import MacdExtremeWatchlist, validate_post_cross_retest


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
            "decision_state": "ENTRY_READY",
        }],
        "consumed": {},
    }
    assert watchlist.restore(snapshot, now_ms=1_000_000 + 900_000) == 1
    row = watchlist.candidates()[0]
    assert row["decision_state"] == "WAITING_FOR_CONFIRMATION"
    assert row["fresh_revalidation_required"] is True


def test_macd_watchlist_rejects_malformed_snapshot():
    watchlist = MacdExtremeWatchlist()
    assert watchlist.restore([], now_ms=10_000_000) == 0


def test_production_entry_authority_requires_macd_event_and_unified_watchlist():
    from pathlib import Path

    source = (Path(__file__).resolve().parent / "ggpbot.py").read_text(encoding="utf-8")
    gate_start = source.index("def _entry_authorized_for(")
    gate_end = source.index("\ndef smart_opportunity_selection(", gate_start)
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
    assert 'results = [row for row in results if str(row.get("side") or "").upper() == macd_side]' in source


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
