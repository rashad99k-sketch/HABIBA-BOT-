"""EMA9/Session-VWAP cross-first strategy primitives.

The module is analytical only. It uses completed candles, gives every cross a
stable identity, retains active identities until expiry/invalidation, and does
not place or close orders.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Dict, Iterable, List, Optional
import math
import time

import numpy as np
import pandas as pd


@dataclass
class CrossRecord:
    identity: str
    symbol: str
    direction: str
    timestamp: int
    price: float
    ema9: float
    session_vwap: float
    state: str = "ACTIVE"
    created_at: float = 0.0
    expires_at: float = 0.0
    invalidated_reason: str = ""
    pullback_type: Optional[str] = None
    score: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _valid_frame(frame: Any) -> pd.DataFrame:
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    if not isinstance(frame, pd.DataFrame) or not required.issubset(frame.columns):
        return pd.DataFrame()
    x = frame.loc[:, list(required)].copy()
    for col in required:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    x = x.dropna().sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)
    if x.empty or (x.volume < 0).any() or (x[["open", "high", "low", "close"]] <= 0).any().any():
        return pd.DataFrame()
    if (x.high < x[["open", "close", "low"]].max(axis=1)).any() or (x.low > x[["open", "close", "high"]].min(axis=1)).any():
        return pd.DataFrame()
    return x


def closed_frame(frame: Any, now_ms: Optional[int] = None, timeframe_s: int = 900) -> pd.DataFrame:
    x = _valid_frame(frame)
    if x.empty:
        return x
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    return x[x.timestamp + int(timeframe_s) * 1000 <= now].reset_index(drop=True)


def session_vwap(frame: pd.DataFrame) -> pd.Series:
    sid = frame.timestamp.astype("int64") // 86_400_000
    typical = (frame.open + frame.high + frame.low + frame.close) / 4.0
    volume = frame.volume.groupby(sid).cumsum().replace(0, np.nan)
    return (typical * frame.volume).groupby(sid).cumsum() / volume


def detect_crosses(frame: Any, symbol: str, now_ms: Optional[int] = None,
                   timeframe_s: int = 900, lookback: int = 48) -> List[Dict[str, Any]]:
    """Return all newly observable EMA9/VWAP crosses in the closed lookback."""
    x = closed_frame(frame, now_ms=now_ms, timeframe_s=timeframe_s)
    if len(x) < 12:
        return []
    ema = x.close.ewm(span=9, adjust=False, min_periods=9).mean()
    vwap = session_vwap(x)
    start = max(1, len(x) - max(1, int(lookback)))
    out: List[Dict[str, Any]] = []
    base = str(symbol or "").upper().replace("/", "").replace(":USDT", "")
    for i in range(start, len(x)):
        prev_gap = float(ema.iloc[i - 1] - vwap.iloc[i - 1])
        gap = float(ema.iloc[i] - vwap.iloc[i])
        if not all(math.isfinite(v) for v in (prev_gap, gap, float(ema.iloc[i]), float(vwap.iloc[i]))):
            continue
        direction = "BULLISH" if prev_gap <= 0 < gap else "BEARISH" if prev_gap >= 0 > gap else None
        if not direction:
            continue
        ts = int(x.timestamp.iloc[i])
        price = float(x.close.iloc[i])
        identity = f"{base}:{direction}:{ts}:{price:.10f}"
        out.append({
            "identity": identity, "symbol": symbol, "direction": direction,
            "side": "BUY" if direction == "BULLISH" else "SELL", "timestamp": ts,
            "price": price, "ema9": float(ema.iloc[i]), "session_vwap": float(vwap.iloc[i]),
            "closed_candle": True, "state": "ACTIVE",
        })
    return out


def update_cross_registry(registry: Dict[str, Dict[str, Any]], crosses: Iterable[Dict[str, Any]],
                          now: Optional[float] = None, ttl_s: int = 4 * 3600) -> Dict[str, Dict[str, Any]]:
    """Insert distinct crosses and expire old ones without deleting active history."""
    now = float(now if now is not None else time.time())
    for raw in crosses:
        identity = str(raw.get("identity") or "")
        if not identity:
            continue
        item = dict(registry.get(identity) or {})
        item.update(raw)
        item.setdefault("created_at", now)
        item["expires_at"] = float(item.get("expires_at") or now + int(ttl_s))
        item["state"] = "ACTIVE"
        registry[identity] = item
    for identity, item in list(registry.items()):
        if item.get("state") == "ACTIVE" and float(item.get("expires_at", 0) or 0) <= now:
            item["state"] = "EXPIRED"
            item["invalidated_reason"] = "cross_ttl_expired"
    return registry


def invalidate_cross(registry: Dict[str, Dict[str, Any]], identity: str, reason: str) -> None:
    item = registry.get(identity)
    if isinstance(item, dict) and item.get("state") == "ACTIVE":
        item["state"] = "INVALIDATED"
        item["invalidated_reason"] = str(reason)


def rank_cross(item: Dict[str, Any], *, zone_score: float = 0.0,
               momentum_score: float = 0.0, adx: float = 0.0, di_aligned: bool = False,
               pullback: bool = False) -> float:
    """Rank quality; institutional evidence is a positive factor, never a gate."""
    score = 35.0 + min(25.0, max(0.0, float(zone_score)))
    score += min(20.0, max(0.0, float(momentum_score)))
    score += min(12.0, max(0.0, float(adx) / 5.0))
    score += 5.0 if di_aligned else 0.0
    score += 3.0 if pullback else 0.0
    return round(min(100.0, score), 2)


def cross_is_actionable(item: Dict[str, Any]) -> bool:
    return bool(item.get("identity") and item.get("state") == "ACTIVE" and item.get("closed_candle"))
