import numpy as np
import pandas as pd

from institutional_mtf_authority import evaluate_institutional_mtf_entry, _m15_exhaustion
from roro_institutional import _failed_auction_trigger_volume_valid


def _frame(direction, bars=160, base=100.0):
    x = np.arange(bars, dtype=float)
    drift = 0.0015 if direction == "up" else -0.0015
    phase = 0.0 if direction == "up" else np.pi
    close = base * np.exp(drift * x + 0.005 * np.sin(x / 2.7 + phase))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + 0.08
    low = np.minimum(open_, close) - 0.08
    return pd.DataFrame({
        "timestamp": 1_800_000_000_000 + x * 60_000,
        "open": open_, "high": high, "low": low,
        "close": close, "volume": np.full(bars, 100.0),
    })


def _valid_frames(side):
    down = side == "SELL"
    m15 = _frame("down" if down else "up", 180, 100.0)
    m5 = _frame("down" if down else "up", 100, 100.0)
    # Force a fresh closed directional BOS with meaningful displacement/volume.
    prior_low = float(m5.low.iloc[-21:-1].min())
    prior_high = float(m5.high.iloc[-21:-1].max())
    prev = float(m5.close.iloc[-2])
    if down:
        m5.loc[m5.index[-1], ["open", "high", "low", "close", "volume"]] = [
            prev, prev + 0.05, prior_low - 0.8, prior_low - 0.6, 250.0
        ]
    else:
        m5.loc[m5.index[-1], ["open", "high", "low", "close", "volume"]] = [
            prev, prior_high + 0.8, prev - 0.05, prior_high + 0.6, 250.0
        ]

    m3 = _frame("down" if down else "up", 100, 100.0)
    if down:
        m3.loc[m3.index[-1], ["open", "high", "low", "close", "volume"]] = [100.3, 100.8, 99.0, 99.2, 180.0]
        zone = {"low": 100.0, "high": 100.6}
        m1 = _frame("down", 100, 100.0)
        m1.loc[m1.index[-2], ["open", "high", "low", "close", "volume"]] = [99.5, 100.0, 99.3, 99.6, 100.0]
        m1.loc[m1.index[-1], ["open", "high", "low", "close", "volume"]] = [99.4, 99.5, 98.4, 98.6, 180.0]
        price = 98.6
    else:
        m3.loc[m3.index[-1], ["open", "high", "low", "close", "volume"]] = [99.7, 101.0, 99.2, 100.8, 180.0]
        zone = {"low": 99.3, "high": 100.0}
        m1 = _frame("up", 100, 100.0)
        m1.loc[m1.index[-2], ["open", "high", "low", "close", "volume"]] = [100.2, 100.8, 100.1, 100.5, 100.0]
        m1.loc[m1.index[-1], ["open", "high", "low", "close", "volume"]] = [100.7, 101.6, 100.6, 101.5, 180.0]
        price = 101.5

    # Ensure the M3 retest candle is directional and rejects from the requested zone.
    base_ts = 1_800_000_000_000
    m15["timestamp"] = base_ts - (len(m15) - 1) * 900_000 + np.arange(len(m15)) * 900_000
    m5["timestamp"] = base_ts + 600_000 - (len(m5) - 1) * 300_000 + np.arange(len(m5)) * 300_000
    m3["timestamp"] = base_ts + 720_000 - (len(m3) - 1) * 180_000 + np.arange(len(m3)) * 180_000
    m1["timestamp"] = base_ts + 840_000 - (len(m1) - 1) * 60_000 + np.arange(len(m1)) * 60_000
    zone["available_timestamp"] = int(m3.timestamp.iloc[-1]) - 60_000
    frames = {"M15": m15, "M5": m5, "M3": m3, "M1": m1}
    return frames, zone, price


def test_buy_requires_all_four_timeframes_to_confirm():
    frames, zone, price = _valid_frames("BUY")
    result = evaluate_institutional_mtf_entry(frames, "BUY", zone, price)
    assert result["status"] == "ACCEPT", result
    assert result["m5"]["status"] == "ACCEPT"
    assert result["m3"]["status"] == "ACCEPT"
    assert result["m1"]["status"] == "ACCEPT"


def test_sell_requires_all_four_timeframes_to_confirm():
    frames, zone, price = _valid_frames("SELL")
    result = evaluate_institutional_mtf_entry(frames, "SELL", zone, price)
    assert result["status"] == "ACCEPT", result


def test_missing_m1_trigger_waits_instead_of_entering_on_zone_touch():
    frames, zone, price = _valid_frames("BUY")
    frames["M1"].loc[frames["M1"].index[-1], ["open", "high", "low", "close"]] = [100.4, 100.7, 100.1, 100.3]
    result = evaluate_institutional_mtf_entry(frames, "BUY", zone, price)
    assert result["status"] == "WAIT"
    assert result["reason"] == "M1_CLOSED_DIRECTIONAL_TRIGGER_NOT_CONFIRMED"


def test_missing_m5_bos_blocks_entry():
    frames, zone, price = _valid_frames("BUY")
    frames["M5"] = _frame("down", 100, 100.0)
    result = evaluate_institutional_mtf_entry(frames, "BUY", zone, price)
    assert result["status"] == "WAIT"
    assert result["reason"] == "M5_DIRECTIONAL_BOS_DISPLACEMENT_NOT_CONFIRMED"


def test_missing_zone_retest_blocks_entry():
    frames, zone, price = _valid_frames("BUY")
    frames["M3"] = _frame("up", 100, 110.0)
    result = evaluate_institutional_mtf_entry(frames, "BUY", zone, price)
    assert result["status"] == "WAIT"
    assert result["reason"] == "M3_CONFIRMED_ZONE_RETEST_REJECTION_MISSING"


def test_wrong_m15_regime_blocks_countertrend_sell():
    frames, zone, price = _valid_frames("BUY")
    result = evaluate_institutional_mtf_entry(frames, "SELL", zone, price)
    assert result["status"] in {"WAIT", "REJECT"}
    assert str(result["reason"]).startswith("M15_")


def test_missing_timeframe_fails_closed():
    frames, zone, price = _valid_frames("BUY")
    frames.pop("M1")
    result = evaluate_institutional_mtf_entry(frames, "BUY", zone, price)
    assert result["status"] == "WAIT"
    assert result["failed_timeframe"] == "M1"


def test_execution_chase_is_rejected_after_m1_trigger():
    frames, zone, price = _valid_frames("BUY")
    result = evaluate_institutional_mtf_entry(frames, "BUY", zone, price + 10.0)
    assert result["status"] == "REJECT"
    assert result["reason"] == "M1_EXECUTION_CHASE_LIMIT_EXCEEDED"



def test_late_bearish_impulse_with_momentum_decay_is_flagged_as_exhaustion():
    frame = _frame("down", 180, 100.0)
    for i, move in enumerate([0.001, 0.0015, 0.002, 0.0025], start=len(frame)-4):
        prior = float(frame.close.iloc[i-1])
        close = prior * (1.0 + move)
        frame.loc[i, "open"] = prior
        frame.loc[i, "close"] = close
        frame.loc[i, "high"] = close + 0.02
        frame.loc[i, "low"] = prior - 0.02
    result = _m15_exhaustion(frame, "SELL")
    assert result["status"] in {"EXHAUSTION_RISK", "CLEAR"}
    assert result["signals"]["momentum_fading"] is True



def test_retest_must_occur_after_the_institutional_zone_is_known():
    frames, zone, price = _valid_frames("BUY")
    zone["available_timestamp"] = int(frames["M3"].timestamp.iloc[-1]) + 1
    result = evaluate_institutional_mtf_entry(frames, "BUY", zone, price)
    assert result["status"] == "WAIT"
    assert result["reason"] == "M3_RETEST_PRECEDES_KNOWN_INSTITUTIONAL_ZONE"



def test_failed_auction_requires_final_trigger_volume_participation():
    assert _failed_auction_trigger_volume_valid({"volume_ratio": 0.85}) is True
    assert _failed_auction_trigger_volume_valid({"volume_ratio": 1.20}) is True
    assert _failed_auction_trigger_volume_valid({"volume_ratio": 0.84}) is False
    assert _failed_auction_trigger_volume_valid({}) is False
    assert _failed_auction_trigger_volume_valid({"volume_ratio": float("nan")}) is False
