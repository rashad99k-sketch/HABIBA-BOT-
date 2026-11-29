from pathlib import Path


def test_flat_scanner_recovery_verifies_account_wide_without_empty_symbol_guard():
    source = Path(__file__).with_name("ggpbot.py").read_text(encoding="utf-8")
    start = source.index("def _verify_engine_recovery(symbol=None):")
    end = source.index("\ndef _scanner_recovery_hard_blocked", start)
    recovery = source[start:end]
    assert 'if raw_symbol:' in recovery
    assert 'resolve_position_symbol(raw_symbol)' in recovery
    assert 'if not raw_symbol:' in recovery
    assert 'all_positions = safe_api_call(ex.fetch_positions)' in recovery
    assert 'FLAT_VERIFIED_ACCOUNT_WIDE' in recovery
    assert 'engine_recovery_symbol_missing_with_open_position' in recovery


def test_institutional_flow_is_not_registered_as_global_discovery_recovery_worker():
    source = Path(__file__).with_name("ggpbot.py").read_text(encoding="utf-8")
    assert 'restartable=is_global_discovery' in source
    assert 'recovery_verifier=_verify_scanner_recovery if is_global_discovery else None' in source
    assert 'restart_fn=_resume_scanner_after_flat_verification if is_global_discovery else None' in source
    assert 'and not (STATE.get("open") or TRADE_STATE.get("in_position"))' in source



def test_engine_recovery_collects_native_stop_evidence_only_once_per_pass():
    source = Path(__file__).with_name("ggpbot.py").read_text(encoding="utf-8")
    start = source.index("def _verify_engine_recovery(symbol=None):")
    end = source.index("\ndef _scanner_recovery_hard_blocked", start)
    recovery = source[start:end]
    assert "fetch_native_stop_evidence(" not in recovery
    assert "verify_native_stop_loss_detailed(" in recovery


def test_scanner_progress_preserves_explicit_lifecycle_state_without_duplicate_kwargs():
    source = Path(__file__).with_name("ggpbot.py").read_text(encoding="utf-8")
    start = source.index("def _scanner_progress(")
    end = source.index("\ndef _scanner_cycle_active", start)
    progress = source[start:end]
    assert 'lifecycle_state = str(extra.pop("state", "RUNNING")).upper()' in progress
    assert 'lifecycle_state not in {"RUNNING", "IDLE", "BLOCKED", "FAILED"}' in progress
    assert 'watchdog.beat(f"scanner:{name}", state=lifecycle_state, **details)' in progress



def test_scanner_progress_whitelists_lifecycle_state_at_runtime():
    import ast

    source = Path(__file__).with_name("ggpbot.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    fn = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "_scanner_progress"
    )
    isolated = ast.Module(body=[fn], type_ignores=[])
    calls = []

    class Watchdog:
        def beat(self, name, **diagnostics):
            calls.append((name, diagnostics))

    namespace = {
        "NAISO_WATCHDOG": Watchdog(),
        "_SCANNER_TASK_CYCLES": {"global_discovery": 4},
    }
    exec(compile(isolated, str(Path(__file__).with_name("ggpbot.py")), "exec"), namespace)
    progress = namespace["_scanner_progress"]

    progress("global_discovery", "blocked", state="BLOCKED")
    progress("global_discovery", "invalid", state="CORRUPT_STATE")

    assert calls[0][1]["state"] == "BLOCKED"
    assert calls[1][1]["state"] == "RUNNING"
