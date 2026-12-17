import pandas as pd
import pytest

import ggpbot


SETUPS = (
    "LIQUIDITY_SWEEP_REVERSAL",
    "FAILED_AUCTION_REVERSAL",
    "EXHAUSTION_REVERSAL",
    "TREND_CONTINUATION_RETEST",
    "ACCEPTANCE_CONTINUATION",
)


def _context(setup):
    frame = pd.DataFrame({
        "timestamp": [60_000, 120_000],
        "open": [100.0, 100.1],
        "high": [100.2, 100.3],
        "low": [99.8, 99.9],
        "close": [100.1, 100.2],
        "volume": [1000.0, 1100.0],
    })
    return {
        "entry_authority": "UNIFIED_WATCHLIST",
        "setup_type": setup,
        "event_id": "evt-123",
        "symbol": "BTC",
        "side": "BUY",
        "entry_type": "RORO_INSTITUTIONAL",
        "authorization": {
            "authority": "UNIFIED_WATCHLIST",
            "event_id": "evt-123",
            "symbol": "BTC",
            "side": "BUY",
        },
        "closed_candle_frame": frame,
        "closed_candle_source": "UNIFIED_WATCHLIST_AUTHORIZED_FRAME",
        "closed_candle_timestamp": 120_000,
    }


@pytest.mark.parametrize("setup", SETUPS)
def test_every_authorized_strategy_family_passes_through_shared_momentum_gate(monkeypatch, setup):
    context = _context(setup)
    calls = []
    monkeypatch.setattr(ggpbot, "_get_institutional_entry_context", lambda: context)
    monkeypatch.setattr(ggpbot, "roro_canonical_symbol", lambda symbol: "BTC")
    monkeypatch.setattr(ggpbot, "evaluate_institutional_momentum_gate",
                        lambda frame, side, setup_type, **kwargs: (
                            calls.append((frame, side, setup_type, kwargs))
                            or {"valid": True, "allowed": True, "adx": 24.0, "ema_required": "CONTINUATION" in setup_type}
                        ))
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)

    assert ggpbot._entry_authorized_for("BTCUSDT", "BUY", "RORO_INSTITUTIONAL") is True
    assert len(calls) == 1
    assert calls[0][0] is context["closed_candle_frame"]
    assert calls[0][1] == "BUY"
    assert calls[0][2] == setup
    assert calls[0][3] == {"tsi_signal_period": 7}


@pytest.mark.parametrize("setup", SETUPS)
def test_any_strategy_family_is_blocked_when_macd_or_tsi_disagrees(monkeypatch, setup):
    context = _context(setup)
    monkeypatch.setattr(ggpbot, "_get_institutional_entry_context", lambda: context)
    monkeypatch.setattr(ggpbot, "roro_canonical_symbol", lambda symbol: "BTC")
    monkeypatch.setattr(ggpbot, "evaluate_institutional_momentum_gate",
                        lambda *args, **kwargs: {
                            "valid": True, "allowed": False,
                            "reason": "TSI_DIRECTION_NOT_CONFIRMED",
                            "macd_aligned": True, "tsi_aligned": False,
                        })
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)

    assert ggpbot._entry_authorized_for("BTCUSDT", "BUY", "RORO_INSTITUTIONAL") is False


def test_authorization_does_not_require_duplicate_timestamp_handshake(monkeypatch):
    context = _context("LIQUIDITY_SWEEP_REVERSAL")
    context.pop("closed_candle_source")
    context.pop("closed_candle_timestamp")
    monkeypatch.setattr(ggpbot, "_get_institutional_entry_context", lambda: context)
    monkeypatch.setattr(ggpbot, "roro_canonical_symbol", lambda symbol: "BTC")
    calls = []
    monkeypatch.setattr(ggpbot, "evaluate_institutional_momentum_gate",
                        lambda *args, **kwargs: calls.append(kwargs) or {"valid": True, "allowed": True})
    monkeypatch.setattr(ggpbot, "log_execution", lambda *args, **kwargs: None)

    assert ggpbot._entry_authorized_for("BTCUSDT", "BUY", "RORO_INSTITUTIONAL") is True
    assert calls == [{"tsi_signal_period": 7}]
