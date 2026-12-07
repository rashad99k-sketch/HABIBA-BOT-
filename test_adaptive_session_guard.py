from datetime import datetime, timezone

import numpy as np
import pandas as pd

from adaptive_session_guard import (
    evaluate_off_session_entry,
    resolve_session_state,
)


def test_london_pre_session_30_minutes_uses_normal_mode():
    # 07:30 London winter time = 07:30 UTC.
    state = resolve_session_state(datetime(2026, 1, 12, 7, 30, tzinfo=timezone.utc))
    assert state["phase"] == "PRE_SESSION"
    assert state["mode"] == "NORMAL"
    assert "LONDON" in state["preparing_sessions"]


def test_london_main_session_uses_normal_mode():
    state = resolve_session_state(datetime(2026, 1, 12, 8, 0, tzinfo=timezone.utc))
    assert state["phase"] == "MAIN_SESSION"
    assert state["mode"] == "NORMAL"
    assert "LONDON" in state["active_sessions"]


def test_dst_is_respected_for_new_york_open():
    # In January New York 07:30 is 12:30 UTC; in July it is 11:30 UTC.
    winter = resolve_session_state(datetime(2026, 1, 12, 12, 30, tzinfo=timezone.utc))
    summer = resolve_session_state(datetime(2026, 7, 13, 11, 30, tzinfo=timezone.utc))
    assert "NEW_YORK" in winter["preparing_sessions"]
    assert "NEW_YORK" in summer["preparing_sessions"]


def test_weekend_uses_strict_off_session_mode():
    state = resolve_session_state(datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc))
    assert state["phase"] == "OFF_SESSION"
    assert state["mode"] == "OFF_SESSION_STRICT"


def _trend_frame(side="BUY", volume_multiplier=1.6):
    n = 100
    step = np.linspace(0, 3, n)
    close = 100 + step if side == "BUY" else 200 - step
    frame = pd.DataFrame({
        "open": close - (0.03 if side == "BUY" else -0.03),
        "high": close + 0.08,
        "low": close - 0.08,
        "close": close,
        "volume": np.full(n, 1000.0),
    })
    frame.loc[n - 1, "volume"] *= volume_multiplier
    return frame


def _evaluate(frame, side="BUY", adx=27.0, prev_adx=25.0, pdi=32.0, mdi=12.0, spread=0.04):
    adx_values = pd.Series(np.linspace(15.0, prev_adx, len(frame)))
    adx_values.iloc[-1] = adx
    return evaluate_off_session_entry(
        frame=frame, side=side, adx_values=adx_values,
        plus_di=pdi, minus_di=mdi, spread_pct=spread,
    )


def test_off_session_buy_passes_only_with_volume_trend_adx_di_and_spread():
    result = _evaluate(_trend_frame("BUY"))
    assert result["allowed"] is True
    assert result["failed"] == []


def test_off_session_sell_passes_directionally():
    result = _evaluate(_trend_frame("SELL"), side="SELL", pdi=10.0, mdi=35.0)
    assert result["allowed"] is True


def test_off_session_rejects_weak_volume():
    result = _evaluate(_trend_frame("BUY", volume_multiplier=1.05))
    assert result["allowed"] is False
    assert "VOLUME_NOT_EXPANDED" in result["failed"]


def test_off_session_rejects_adx_not_rising():
    result = _evaluate(_trend_frame("BUY"), adx=23.0, prev_adx=24.0)
    assert result["allowed"] is False
    assert "ADX_NOT_STRONG_AND_RISING" in result["failed"]


def test_off_session_rejects_wrong_di_direction():
    result = _evaluate(_trend_frame("BUY"), pdi=10.0, mdi=35.0)
    assert result["allowed"] is False
    assert "DI_DIRECTION_MISMATCH" in result["failed"]


def test_off_session_rejects_wide_or_unknown_spread():
    wide = _evaluate(_trend_frame("BUY"), spread=0.12)
    unknown = _evaluate(_trend_frame("BUY"), spread=None)
    assert "SPREAD_TOO_WIDE_OR_UNKNOWN" in wide["failed"]
    assert "SPREAD_UNAVAILABLE" in unknown["failed"]


def test_off_session_rejects_missing_or_short_closed_data():
    short = _evaluate(_trend_frame("BUY").iloc[:30])
    assert "INSUFFICIENT_CLOSED_CANDLES" in short["failed"]
    missing = evaluate_off_session_entry(
        frame=None, side="BUY", adx_values=None,
        plus_di=None, minus_di=None, spread_pct=None,
    )
    assert missing["allowed"] is False


def test_off_session_rejects_countertrend_ema_structure():
    frame = _trend_frame("BUY")
    frame.loc[90:, "close"] = frame.loc[90:, "close"].iloc[::-1].to_numpy()
    result = _evaluate(frame)
    assert result["allowed"] is False
    assert "EMA_TREND_NOT_ALIGNED" in result["failed"]
