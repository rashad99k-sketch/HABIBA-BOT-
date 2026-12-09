"""Closed-candle EMA9/session-VWAP discovery events.

This module is deliberately side-effect free: it discovers and serializes
opportunities only. It never authorizes, sizes, submits, or manages orders.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import math
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from roro_confluence import closed_candles, compute_session_vwap

EVENT_TTL_BARS = 16
M15_MS = 900_000


@dataclass(frozen=True)
class CrossEvent:
    event_id: str
    symbol: str
    direction: str
    timeframe: str
    cross_timestamp: int
    ema9: float
    session_vwap: float
    atr: float
    relative_volume: float
    market_regime: str
    event_classification: str
    discovery_timestamp: float
    expires_at: int = 0
    event_status: str = "ACTIVE"

    def as_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["discovered_at"] = self.discovery_timestamp
        data["last_seen_at"] = self.discovery_timestamp
        return data


def _atr(frame: pd.DataFrame, period: int = 14) -> float:
    prev = frame["close"].shift(1)
    tr = pd.concat((frame["high"] - frame["low"],
                    (frame["high"] - prev).abs(),
                    (frame["low"] - prev).abs()), axis=1).max(axis=1)
    value = tr.rolling(period, min_periods=period).mean().iloc[-1]
    return float(value) if pd.notna(value) and math.isfinite(float(value)) and float(value) > 0 else 0.0


def _event_classification(body_atr: float, relative_volume: float, close_location: float) -> str:
    if body_atr >= 1.25 and relative_volume >= 1.5 and close_location >= 0.70:
        return "EXPLOSIVE"
    if body_atr >= 0.75 or relative_volume >= 1.25:
        return "IMPULSE"
    return "STANDARD"


def discover_cross_events(frame: Any, symbol: str, *, now_ms: Optional[int] = None,
                           timeframe: str = "15m", discovery_timestamp: Optional[float] = None
                           ) -> Tuple[List[CrossEvent], Dict[str, Any]]:
    """Return every new closed-bar cross in the supplied frame, oldest first."""
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    stats = {"state": "INVALID", "closed_candles": 0, "crosses": 0, "reason": "invalid_data"}
    if not hasattr(frame, "columns") or not required.issubset(frame.columns):
        return [], stats
    try:
        x = frame.loc[:, sorted(required)].copy()
        for col in required:
            x[col] = pd.to_numeric(x[col], errors="coerce")
        x = x.dropna().sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
        x = closed_candles(x, 900, now_ms=int(now_ms if now_ms is not None else time.time() * 1000))
        if len(x) < 30:
            stats.update({"state": "INSUFFICIENT", "closed_candles": len(x), "reason": "insufficient_closed_candles"})
            return [], stats
        ema = x["close"].ewm(span=9, adjust=False, min_periods=9).mean()
        vwap = compute_session_vwap(x, 900, now_ms=int(now_ms if now_ms is not None else time.time() * 1000))
        if vwap is None:
            stats.update({"closed_candles": len(x), "reason": "session_vwap_unavailable"})
            return [], stats
        gap = ema - vwap
        atr_series = (pd.concat((x.high - x.low, (x.high - x.close.shift(1)).abs(),
                                 (x.low - x.close.shift(1)).abs()), axis=1)
                      .max(axis=1).rolling(14, min_periods=14).mean())
        vol_base = x.volume.shift(1).rolling(20, min_periods=5).mean()
        events: List[CrossEvent] = []
        for i in range(1, len(x)):
            direction = "BUY" if gap.iloc[i - 1] <= 0 < gap.iloc[i] else "SELL" if gap.iloc[i - 1] >= 0 > gap.iloc[i] else None
            if not direction or not np.isfinite(gap.iloc[i]):
                continue
            ts = int(x.timestamp.iloc[i])
            atr = float(atr_series.iloc[i]) if pd.notna(atr_series.iloc[i]) else _atr(x.iloc[:i + 1])
            base = float(vol_base.iloc[i]) if pd.notna(vol_base.iloc[i]) and float(vol_base.iloc[i]) > 0 else 0.0
            relvol = float(x.volume.iloc[i]) / base if base else 0.0
            span = max(float(x.high.iloc[i] - x.low.iloc[i]), 1e-12)
            close_location = ((float(x.close.iloc[i]) - float(x.low.iloc[i])) / span
                              if direction == "BUY" else (float(x.high.iloc[i]) - float(x.close.iloc[i])) / span)
            body_atr = abs(float(x.close.iloc[i] - x.open.iloc[i])) / atr if atr > 0 else 0.0
            regime = "BULLISH" if float(x.close.iloc[i]) >= float(ema.iloc[i]) else "BEARISH"
            payload = f"{symbol}|{timeframe}|{direction}|{ts}".encode()
            event_id = "CROSS-" + hashlib.sha256(payload).hexdigest()[:20]
            events.append(CrossEvent(event_id, str(symbol), direction, timeframe, ts,
                                     float(ema.iloc[i]), float(vwap.iloc[i]), float(atr),
                                     round(relvol, 6), regime,
                                     _event_classification(body_atr, relvol, close_location),
                                     float(discovery_timestamp if discovery_timestamp is not None else time.time()),
                                     ts + EVENT_TTL_BARS * M15_MS, "ACTIVE"))
        stats.update({"state": "OK", "closed_candles": len(x), "crosses": len(events), "reason": "closed_candles_scanned"})
        return events, stats
    except Exception as exc:
        stats["reason"] = f"{type(exc).__name__}"
        return [], stats


def event_is_active(event: Dict[str, Any], *, now_ms: Optional[int] = None) -> bool:
    """Return whether a retained event may still enter the active Watchlist."""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    return str(event.get("event_status", "ACTIVE")).upper() == "ACTIVE" and int(event.get("expires_at", 0) or 0) > now


def expire_events(events: Iterable[Dict[str, Any]], *, now_ms: Optional[int] = None) -> Tuple[List[Dict[str, Any]], int]:
    """Mark expired history in place while returning only active event records."""
    active: List[Dict[str, Any]] = []
    expired = 0
    for raw in events:
        event = raw if isinstance(raw, dict) else {}
        if event_is_active(event, now_ms=now_ms):
            active.append(dict(event))
        else:
            if event.get("event_status") != "EXPIRED":
                event["event_status"] = "EXPIRED"
                expired += 1
    return active, expired


def scan_market_cross_events(symbols: Iterable[str], fetch_frame: Callable[[str], Any], *,
                             now_ms: Optional[int] = None, max_symbols: int = 80
                             , should_stop: Optional[Callable[[], bool]] = None
                             ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Bounded universe scan; caller supplies a shared OHLCV cache."""
    events: List[Dict[str, Any]] = []
    stats = {"symbols_scanned": 0, "valid_frames": 0, "data_errors": 0, "crosses_detected": 0, "stopped_early": False}
    for symbol in list(symbols)[:max(1, int(max_symbols))]:
        if should_stop and should_stop():
            stats["stopped_early"] = True
            break
        stats["symbols_scanned"] += 1
        try:
            frame = fetch_frame(symbol)
            found, detail = discover_cross_events(frame, symbol, now_ms=now_ms)
            if detail.get("state") == "OK":
                stats["valid_frames"] += 1
            else:
                stats["data_errors"] += 1
            for event in found:
                events.append(event.as_dict())
        except Exception:
            stats["data_errors"] += 1
    stats["crosses_detected"] = len(events)
    return events, stats
