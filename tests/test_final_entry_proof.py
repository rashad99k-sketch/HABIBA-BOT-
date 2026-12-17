from types import SimpleNamespace

import pandas as pd

import ggpbot
from ggpbot import _final_entry_proof, _entry_authorized_for

LATEST = 1_800_000_000_000
CROSS_TS = LATEST - 1_800_000
BREAKOUT_TS = LATEST - 900_000
FRAME = pd.DataFrame({"timestamp": [CROSS_TS, BREAKOUT_TS, LATEST]})


def _context(side="BUY"):
    direction = "BULLISH" if side == "BUY" else "BEARISH"
    cross_id = f"{side}:EMA50_EMA100:{CROSS_TS}"
    zone_id = f"ob:{side.lower()}:zone-1"
    golden = {
        "state": "ENTRY_READY",
        "cross": {"status": "CONFIRMED", "cross_timestamp": CROSS_TS,
                  "cross_event_id": cross_id, "ema50": 101.0 if side == "BUY" else 99.0,
                  "ema100": 100.0 if side == "BUY" else 100.0},
        "zone": {"zone_id": zone_id, "low": 99.5, "high": 100.5},
        "zone_quality": {"status": "VALID", "score": 80, "classification": f"STRONG {direction}"},
        "retest": {"timestamp": LATEST, "cross_event_id": cross_id,
                   "breakout_timestamp": BREAKOUT_TS, "confirmed": True,
                   "mode": "TREND_RETEST"},
        "confirmations": {"entry_allowed": True},
        "zone_event_id": zone_id,
    }
    return {
        "setup_type": "INSTITUTIONAL_GOLDEN_CROSS",
        "event_id": "golden-event-1",
        "side": side,
        "golden_cross": golden,
        "golden_cross_event_id": cross_id,
        "zone_retest_gate": {"allowed": True, "mode": "GOLDEN_CROSS", "cross_event_id": cross_id,
                             "zone_event_id": zone_id},
        "evidence": ["closed_ema50_ema100_cross", f"retest_confirmed:{LATEST}"],
        "closed_candle_frame": FRAME,
        "timeframe_ms": 900_000,
        "final_entry_proof_required": True,
    }


def test_final_proof_accepts_ema50_100_zone_breakout_and_fresh_retest_for_both_sides():
    for side in ("BUY", "SELL"):
        ok, reason = _final_entry_proof(_context(side), side, 100.2, 1.0)
        assert ok, reason


def test_final_proof_rejects_missing_or_mismatched_cross_identity():
    context = _context()
    context["golden_cross_event_id"] = "wrong-cross"
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]
    context = _context()
    context["zone_retest_gate"]["cross_event_id"] = "wrong-cross"
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]


def test_final_proof_rejects_missing_breakout_or_retest_order():
    context = _context()
    context["golden_cross"]["retest"]["breakout_timestamp"] = CROSS_TS
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]
    context = _context()
    context["golden_cross"]["retest"]["timestamp"] = BREAKOUT_TS
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]


def test_final_proof_rejects_stale_retest():
    context = _context()
    context["golden_cross"]["retest"]["timestamp"] = LATEST - 2 * 900_000
    context["closed_candle_frame"] = pd.DataFrame(
        {"timestamp": [CROSS_TS - 900_000, CROSS_TS, BREAKOUT_TS, LATEST - 900_000, LATEST]}
    )
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]


def test_final_proof_rejects_price_chased_away_from_institutional_zone():
    ok, reason = _final_entry_proof(_context(), "BUY", 102.0, 1.0)
    assert not ok
    assert "outside_institutional_zone" in reason


def _independent_context(setup):
    context = _context()
    context.update({
        "setup_type": setup,
        "event_id": "independent-event-1",
        "evidence": ["closed_candle_institutional_setup", "directional_retest_confirmed"],
        "independent_setup_gate": {
            "allowed": True,
            "mode": "INDEPENDENT_SETUP",
            "setup_type": setup,
            "event_id": "independent-event-1",
            "origin_timestamp": CROSS_TS,
            "retest_timestamp": LATEST,
            "max_event_age_bars": 48,
            "entry_zone_low": 99.5,
            "entry_zone_high": 100.5,
            "max_entry_zone_distance_atr": 1.5,
            "zone_id": "zone-independent-1",
            "zone_trade_mode": "TREND",
            "zone_retest_event_id": "independent-event-1",
            "zone_formation_timestamp": CROSS_TS,
            "zone_quality_as_of_timestamp": LATEST,
            "zone_quality": {
                "zone_id": "zone-independent-1",
                "side": "BUY",
                "status": "VALID",
                "classification": "STRONG BULLISH",
                "score": 80,
            },
        },
    })
    return context


def test_final_proof_accepts_independent_price_action_reversal():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert ok, reason
    assert "independent_setup_verified" in reason


def test_final_proof_accepts_independent_trend_continuation_with_bos_retest():
    context = _independent_context("TREND_CONTINUATION_RETEST")
    context["independent_setup_gate"].update({
        "structure_timestamp": CROSS_TS,
        "structure_retest_timestamp": LATEST,
        "structure_event": "BULLISH_BOS",
    })
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert ok, reason
    assert "TREND_CONTINUATION_RETEST" in reason


def test_final_proof_rejects_independent_event_identity_mismatch():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    context["independent_setup_gate"]["event_id"] = "different-event"
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "independent_setup_event_zone_or_freshness_mismatch"


def test_final_proof_keeps_legacy_ema9_cross_path_disabled():
    context = _context()
    context["setup_type"] = "EARLY_CROSS_CONTINUATION"
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "unsupported_institutional_setup_type"


def test_final_proof_rejects_side_mismatch_and_missing_proof_flag():
    context = _context("BUY")
    assert not _final_entry_proof(context, "SELL", 100.2, 1.0)[0]
    context["final_entry_proof_required"] = False
    assert not _final_entry_proof(context, "BUY", 100.2, 1.0)[0]


def test_final_proof_accepts_moderate_zone_only_as_confirmed_scalp():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    gate = context["independent_setup_gate"]
    gate["zone_trade_mode"] = "SCALP"
    gate["zone_quality"]["score"] = 60
    gate["zone_quality"]["classification"] = "MODERATE BULLISH"
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert ok, reason


def test_final_proof_rejects_weak_zone_even_if_entry_gate_claims_allowed():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    gate = context["independent_setup_gate"]
    gate["zone_quality"]["score"] = 49
    gate["zone_quality"]["classification"] = "WEAK / EXHAUSTED"
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "independent_zone_quality_identity_or_policy_mismatch"


def test_final_proof_rejects_zone_identity_mismatch():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    context["independent_setup_gate"]["zone_id"] = "different-zone"
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "independent_zone_quality_identity_or_policy_mismatch"



def _authorization_context(setup, *, side="BUY"):
    canonical = ggpbot.roro_canonical_symbol("BTC/USDT:USDT")
    event_id = "independent-event-auth-1"
    gate = {
        "allowed": True,
        "mode": "INDEPENDENT_SETUP",
        "setup_type": setup,
        "event_id": event_id,
        "origin_timestamp": CROSS_TS,
        "retest_timestamp": LATEST,
    }
    return {
        "entry_authority": "UNIFIED_WATCHLIST",
        "setup_type": setup,
        "event_id": event_id,
        "symbol": canonical,
        "side": side,
        "entry_type": "RORO_INSTITUTIONAL",
        "final_entry_proof_required": True,
        "authorization": {
            "authority": "UNIFIED_WATCHLIST",
            "event_id": event_id,
            "symbol": canonical,
            "side": side,
        },
        "independent_setup_gate": gate,
    }


def test_entry_authorization_accepts_each_independent_setup_only_with_matching_event_capability():
    setups = (
        "LIQUIDITY_SWEEP_REVERSAL",
        "FAILED_AUCTION_REVERSAL",
        "EXHAUSTION_REVERSAL",
        "TREND_CONTINUATION_RETEST",
        "ACCEPTANCE_CONTINUATION",
    )
    for setup in setups:
        context = _authorization_context(setup)
        ggpbot._ENTRY_AUTHORITY_LOCAL.context = context
        assert _entry_authorized_for(
            "BTC/USDT:USDT", "BUY", "RORO_INSTITUTIONAL"
        ) is True, setup


def test_entry_authorization_rejects_independent_event_side_and_gate_mismatches():
    context = _authorization_context("FAILED_AUCTION_REVERSAL")
    ggpbot._ENTRY_AUTHORITY_LOCAL.context = context
    context["independent_setup_gate"]["event_id"] = "different-event"
    assert _entry_authorized_for("BTC/USDT:USDT", "BUY", "RORO_INSTITUTIONAL") is False

    context = _authorization_context("FAILED_AUCTION_REVERSAL")
    ggpbot._ENTRY_AUTHORITY_LOCAL.context = context
    assert _entry_authorized_for("BTC/USDT:USDT", "SELL", "RORO_INSTITUTIONAL") is False

    context = _authorization_context("FAILED_AUCTION_REVERSAL")
    context["independent_setup_gate"]["allowed"] = False
    ggpbot._ENTRY_AUTHORITY_LOCAL.context = context
    assert _entry_authorized_for("BTC/USDT:USDT", "BUY", "RORO_INSTITUTIONAL") is False


def test_final_proof_checks_independent_setup_identity_quality_timestamp_and_distance():
    for setup in (
        "LIQUIDITY_SWEEP_REVERSAL",
        "FAILED_AUCTION_REVERSAL",
        "EXHAUSTION_REVERSAL",
        "ACCEPTANCE_CONTINUATION",
    ):
        context = _independent_context(setup)
        ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
        assert ok, (setup, reason)

        stale_quality = _independent_context(setup)
        stale_quality["independent_setup_gate"]["zone_quality_as_of_timestamp"] = LATEST - 900_000
        assert not _final_entry_proof(stale_quality, "BUY", 100.2, 1.0)[0]

        chased = _independent_context(setup)
        assert not _final_entry_proof(chased, "BUY", 103.0, 1.0)[0]

    continuation = _independent_context("TREND_CONTINUATION_RETEST")
    continuation["independent_setup_gate"].update({
        "structure_timestamp": CROSS_TS,
        "structure_retest_timestamp": LATEST,
        "structure_event": "BULLISH_BOS",
    })
    ok, reason = _final_entry_proof(continuation, "BUY", 100.2, 1.0)
    assert ok, reason



def test_execute_entry_runs_authority_then_final_proof_before_existing_risk_gate(monkeypatch):
    calls = []

    def authorize(symbol, side, entry_type):
        calls.append(("authorization", symbol, side, entry_type))
        return True

    def prove(context, side, *, execution_price=None, atr_value=None):
        calls.append(("final_proof", side, execution_price, atr_value))
        return True, "independent_setup_verified"

    monkeypatch.setattr(ggpbot, "_entry_authorized_for", authorize)
    monkeypatch.setattr(ggpbot, "_final_entry_proof", prove)
    # Stop at the next existing safety gate: this test must never submit an order.
    monkeypatch.setattr(ggpbot, "daily_loss_cooldown_active", lambda: True)

    result = ggpbot.execute_entry(
        "BUY", "BTC/USDT:USDT", 100.0, 99.0, 101.0, 102.0,
        90.0, "test independent setup", 1.0, "TREND",
        "RORO_INSTITUTIONAL", "TEST",
    )
    assert result is False
    assert [call[0] for call in calls] == ["authorization", "final_proof"]


def test_execute_entry_stops_before_final_proof_when_authority_rejects(monkeypatch):
    calls = []
    monkeypatch.setattr(
        ggpbot, "_entry_authorized_for",
        lambda *args: calls.append("authorization") or False,
    )
    monkeypatch.setattr(
        ggpbot, "_final_entry_proof",
        lambda *args, **kwargs: calls.append("final_proof") or (True, "unexpected"),
    )
    result = ggpbot.execute_entry(
        "BUY", "BTC/USDT:USDT", 100.0, 99.0, 101.0, 102.0,
        90.0, "test rejected authority", 1.0, "TREND",
        "RORO_INSTITUTIONAL", "TEST",
    )
    assert result is False
    assert calls == ["authorization"]


def test_execute_entry_stops_before_existing_risk_path_when_final_proof_rejects(monkeypatch):
    calls = []
    monkeypatch.setattr(
        ggpbot, "_entry_authorized_for",
        lambda *args: calls.append("authorization") or True,
    )
    monkeypatch.setattr(
        ggpbot, "_final_entry_proof",
        lambda *args, **kwargs: calls.append("final_proof") or (False, "zone_identity_mismatch"),
    )
    monkeypatch.setattr(
        ggpbot, "daily_loss_cooldown_active",
        lambda: calls.append("risk_gate") or False,
    )
    result = ggpbot.execute_entry(
        "BUY", "BTC/USDT:USDT", 100.0, 99.0, 101.0, 102.0,
        90.0, "test rejected final proof", 1.0, "TREND",
        "RORO_INSTITUTIONAL", "TEST",
    )
    assert result is False
    assert calls == ["authorization", "final_proof"]



def test_smart_opportunity_selection_accepts_exact_independent_zone_at_fresh_execution_quote(monkeypatch):
    setup = "FAILED_AUCTION_REVERSAL"
    event_id = "independent-event-ready"
    zone_id = "zone-independent-ready"
    context = _independent_context(setup)
    gate = context["independent_setup_gate"]
    gate.update({
        "event_id": event_id,
        "zone_retest_event_id": event_id,
        "entry_zone_low": 99.5,
        "entry_zone_high": 100.5,
        "max_entry_zone_distance_atr": 1.5,
        "zone_id": zone_id,
        "zone_quality_as_of_timestamp": LATEST,
        "zone_formation_timestamp": CROSS_TS,
        "retest_timestamp": LATEST,
    })
    gate["zone_quality"].update({
        "zone_id": zone_id, "side": "BUY", "status": "VALID",
        "classification": "STRONG BULLISH", "score": 80,
    })
    item = {
        "symbol": "BTC/USDT:USDT",
        "exchange_symbol": "BTC/USDT:USDT",
        "side": "BUY",
        "decision_state": "ENTRY_READY",
        "decision_setup_type": setup,
        "setup_type": setup,
        "event_id": event_id,
        "origin_timestamp": CROSS_TS,
        "evidence": ["fresh_engine_event", "directional_retest_confirmed"],
        "zone_retest_gate": gate,
        "structural_stop": 98.0,
        "score": 90.0,
        "market_intelligence": {},
        "order_block": None,
        "fvg": None,
        "support_resistance": {"supports": [], "resistances": []},
        "capital_allocation_tier": "STANDARD_50_PERCENT",
    }
    closed = FRAME.assign(
        open=[100.0, 100.0, 100.0],
        high=[100.3, 100.3, 100.3],
        low=[99.7, 99.7, 99.7],
        close=[100.0, 100.0, 100.0],
        volume=[1000.0, 1000.0, 1000.0],
    )
    monkeypatch.setattr(ggpbot, "daily_loss_cooldown_active", lambda: False)
    monkeypatch.setattr(ggpbot, "refresh_unified_institutional_watchlist", lambda: None)
    monkeypatch.setattr(ggpbot, "MEMORY", {
        "_unified_watchlist_refresh_ok": True,
        "watchlist": {"BTCUSDT": item},
        "position_status": "FLAT",
    })
    monkeypatch.setattr(ggpbot, "STATE", {"open": False, "recovery_hold": False, "execution_unresolved": False})
    monkeypatch.setattr(ggpbot, "TRADE_STATE", {"in_position": False})
    monkeypatch.setattr(ggpbot, "RECOVERY_BLOCK_ENTRIES", False)
    monkeypatch.setattr(ggpbot, "_integration_fetch_frame", lambda symbol: closed)
    monkeypatch.setattr(ggpbot, "roro_validate_closed_frame", lambda *args, **kwargs: closed)
    monkeypatch.setattr(ggpbot, "validate_dataframe", lambda *args, **kwargs: True)
    monkeypatch.setattr(ggpbot, "roro_analyze_symbol_both", lambda *args, **kwargs: {
        **item,
        "decision_state": "ENTRY_READY",
        "decision_setup_type": setup,
        "zone_retest_gate": gate,
        "event_id": event_id,
        "side": "BUY",
    })
    monkeypatch.setattr(ggpbot, "_enrich_with_existing_gpp_engines", lambda *args, **kwargs: {})
    monkeypatch.setattr(ggpbot, "compute_atr", lambda frame: pd.Series([1.0] * len(frame), index=frame.index))
    monkeypatch.setattr(ggpbot, "get_ticker_safe", lambda symbol: 100.2)
    monkeypatch.setattr(ggpbot, "getattr", getattr, raising=False)
    monkeypatch.setattr(ggpbot, "compute_sl_tp", lambda *args, **kwargs: (98.0, 102.0, 103.0))
    monkeypatch.setattr(ggpbot, "is_strong_candidate", lambda item: False)
    monkeypatch.setattr(ggpbot, "_persist_trade_journal_start", lambda *args, **kwargs: None)
    monkeypatch.setattr(ggpbot, "INSTITUTIONAL_TRADE_JOURNAL", None)
    consumed = []
    monkeypatch.setattr(ggpbot, "RORO_ENTRY_AUTHORITY", SimpleNamespace(consume=lambda event: consumed.append(event)))
    called = {}

    def execute(side, symbol, price, sl, tp1, tp2, score, reason, atr, trade_type, entry_type, classification):
        called.update({
            "side": side, "symbol": symbol, "price": price, "sl": sl,
            "tp1": tp1, "tp2": tp2, "entry_type": entry_type,
            "context": dict(ggpbot._get_institutional_entry_context()),
        })
        return False

    monkeypatch.setattr(ggpbot, "execute_entry", execute)
    assert ggpbot.smart_opportunity_selection() is False
    assert called["entry_type"] == "RORO_INSTITUTIONAL"
    assert called["context"]["setup_type"] == setup
    assert called["context"]["independent_setup_gate"]["zone_id"] == zone_id
    assert called["context"]["authorization"]["event_id"] == event_id
    assert called["price"] == 100.2
    assert consumed == [event_id]
