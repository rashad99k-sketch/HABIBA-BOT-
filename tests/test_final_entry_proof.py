from types import SimpleNamespace
import hashlib

import pandas as pd
import pytest

import ggpbot
from ggpbot import _final_entry_proof, _entry_authorized_for

LATEST = 1_800_000_000_000
CROSS_TS = LATEST - 1_800_000
BREAKOUT_TS = LATEST - 900_000
FRAME = pd.DataFrame({"timestamp": [CROSS_TS, BREAKOUT_TS, LATEST]})


def _context(side="BUY"):
    direction = "BULLISH" if side == "BUY" else "BEARISH"
    cross_id = f"{side}:EMA50_EMA100:{CROSS_TS}"
    zone_id = hashlib.sha256(
        f"{ggpbot.roro_canonical_symbol('BTC/USDT:USDT')}|ORDER_BLOCK|ORDER_BLOCK|{side}|99.5|100.5|{CROSS_TS}".encode()
    ).hexdigest()[:24]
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
    symbol_key = ggpbot.roro_canonical_symbol("BTC/USDT:USDT")
    zone_id = hashlib.sha256(
        f"{symbol_key}|ORDER_BLOCK|ORDER_BLOCK|BUY|99.5|100.5|{CROSS_TS}".encode()
    ).hexdigest()[:24]
    context.update({
        "symbol": symbol_key,
        "exchange_symbol": "BTC/USDT:USDT",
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
            "zone_id": zone_id,
            "entry_zone_source": "ORDER_BLOCK",
            "entry_zone_kind": "ORDER_BLOCK",
            "zone_identity": {
                "zone_id": zone_id, "source": "ORDER_BLOCK",
                "kind": "ORDER_BLOCK", "side": "BUY",
                "low": 99.5, "high": 100.5,
                "formation_timestamp": CROSS_TS, "retest_timestamp": LATEST,
                "event_id": "independent-event-1", "setup_type": setup,
            },
            "zone_trade_mode": "TREND",
            "zone_retest_event_id": "independent-event-1",
            "zone_formation_timestamp": CROSS_TS,
            "zone_quality_as_of_timestamp": LATEST,
            "zone_quality": {
                "zone_id": zone_id,
                "side": "BUY",
                "status": "VALID",
                "classification": "STRONG BULLISH",
                "score": 80,
                "zone_source": "ORDER_BLOCK",
                "zone_kind": "ORDER_BLOCK",
                "zone_low": 99.5, "zone_high": 100.5,
                "zone_formation_timestamp": CROSS_TS,
                "zone_exhausted": False,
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


@pytest.mark.parametrize("field,value", [
    ("entry_zone_source", "FVG"),
    ("entry_zone_kind", "FVG"),
    ("entry_zone_low", 99.6),
    ("entry_zone_high", 100.6),
    ("zone_formation_timestamp", CROSS_TS + 900_000),
])
def test_final_proof_rejects_source_bounds_or_formation_mismatch(field, value):
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    context["independent_setup_gate"][field] = value
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "independent_zone_quality_identity_or_policy_mismatch"


def test_final_proof_rejects_quality_snapshot_from_another_zone_or_future_time():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    context["independent_setup_gate"]["zone_quality"]["zone_source"] = "FVG"
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "independent_zone_quality_identity_or_policy_mismatch"

    context = _independent_context("FAILED_AUCTION_REVERSAL")
    context["independent_setup_gate"]["zone_quality_as_of_timestamp"] = LATEST + 900_000
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "independent_zone_quality_identity_or_policy_mismatch"


def test_final_proof_rejects_forged_zone_id_even_when_all_copies_match():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    gate = context["independent_setup_gate"]
    gate["zone_id"] = "forged-zone-id"
    gate["zone_identity"]["zone_id"] = "forged-zone-id"
    gate["zone_quality"]["zone_id"] = "forged-zone-id"
    ok, reason = _final_entry_proof(context, "BUY", 100.2, 1.0)
    assert not ok
    assert reason == "independent_zone_quality_identity_or_policy_mismatch"


def test_final_proof_rejects_exhausted_zone_even_if_score_is_strong():
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    quality = context["independent_setup_gate"]["zone_quality"]
    quality["status"] = "EXHAUSTED"
    quality["classification"] = "EXHAUSTED"
    quality["score"] = 95
    quality["zone_exhausted"] = True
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


def test_confirm_trade_entry_rechecks_only_existing_capability_and_current_quote(monkeypatch):
    context = _independent_context("FAILED_AUCTION_REVERSAL")
    context.update({
        "entry_authority": "UNIFIED_WATCHLIST",
        "symbol": ggpbot.roro_canonical_symbol("BTC/USDT:USDT"),
        "side": "BUY",
        "entry_type": "RORO_INSTITUTIONAL",
        "authorization": {
            "authority": "UNIFIED_WATCHLIST",
            "event_id": "independent-event-1",
            "symbol": ggpbot.roro_canonical_symbol("BTC/USDT:USDT"),
            "side": "BUY",
        },
    })
    ggpbot._ENTRY_AUTHORITY_LOCAL.context = context
    calls = []
    monkeypatch.setattr(ggpbot, "_entry_authorized_for", lambda *args: calls.append(("authority", args)) or True)
    monkeypatch.setattr(
        ggpbot, "_final_entry_proof",
        lambda ctx, side, **kwargs: calls.append(("proof", side, kwargs)) or (True, "snapshot_ok"),
    )
    ok, reason = ggpbot._confirm_trade_entry(
        "BTC/USDT:USDT", "BUY", "RORO_INSTITUTIONAL", 100.25, 1.2
    )
    assert ok is True
    assert reason == "snapshot_ok"
    assert [call[0] for call in calls] == ["authority", "proof"]
    assert calls[1][2] == {"execution_price": 100.25, "atr_value": 1.2}


def test_open_position_runs_confirm_trade_entry_immediately_before_live_submit():
    import inspect

    source = inspect.getsource(ggpbot.open_position)
    assert source.index("_confirm_trade_entry(") < source.index("service.submit_market_entry(")
    assert "entry_atr_value" in inspect.getsource(ggpbot._original_execute_entry_for_journal)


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



def test_active_smart_opportunity_selection_is_institutional_entry_owner():
    # Python keeps the last top-level definition. The active function must be
    # the institutional watchlist -> authorization -> execute_entry path.
    import inspect

    source = inspect.getsource(ggpbot.smart_opportunity_selection)
    assert "Unified Watchlist -> institutional engines" in source
    assert "execute_entry(" in source
    assert "_entry_authorized_for" not in source  # execute_entry owns this gate
