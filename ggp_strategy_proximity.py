"""Strategy-proximity discovery helpers.

Discovery only: ranks active USDT perpetual markets using one bulk ticker snapshot,
then scores closed OHLCV candles for proximity to the M15 EMA/VWAP + momentum setup.
This module never authorizes or submits an order.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from macd_tsi_confluence import score_macd_tsi_confluence

_REQUIRED = ("timestamp", "open", "high", "low", "close", "volume")
_UNIVERSE_LOCK = threading.RLock()
_UNIVERSE_CACHE: Dict[str, Any] = {"at": 0.0, "symbols": []}


def rank_active_usdt_perpetuals(exchange: Any, limit: int = 200,
                                min_quote_volume: float = 250_000.0,
                                cache_seconds: float = 180.0) -> Tuple[List[str], Dict[str, Any]]:
    """Return liquid active USDT swaps, ranked by one bulk ticker snapshot.

    Falls back to active market metadata if bulk tickers are unavailable. It never
    issues one ticker request per symbol.
    """
    cap = max(1, min(500, int(limit)))
    cache_key = f"{id(exchange)}:{cap}:{int(min_quote_volume)}"
    now = time.monotonic()
    with _UNIVERSE_LOCK:
        cached = _UNIVERSE_CACHE
        if cached.get("key") == cache_key and now - float(cached.get("at", 0)) < max(15.0, cache_seconds):
            return list(cached.get("symbols", [])), dict(cached.get("stats", {}))

    markets = getattr(exchange, "markets", None) or {}
    eligible: Dict[str, Dict[str, Any]] = {}
    for symbol, market in markets.items():
        if not isinstance(market, dict):
            continue
        if not market.get("active") or not market.get("swap"):
            continue
        quote = str(market.get("quote") or "").upper()
        settle = str(market.get("settle") or "").upper()
        if quote != "USDT" or (settle and settle != "USDT"):
            continue
        unified = str(market.get("symbol") or symbol)
        if "/" not in unified:
            continue
        eligible[unified] = market

    ticker_snapshot: Dict[str, Any] = {}
    ticker_error = None
    try:
        fetched = exchange.fetch_tickers()
        if isinstance(fetched, dict):
            ticker_snapshot = fetched
    except Exception as exc:
        ticker_error = f"{type(exc).__name__}:{str(exc)[:100]}"

    ranked = []
    for symbol, market in eligible.items():
        ticker = ticker_snapshot.get(symbol) or {}
        try:
            quote_volume = float(ticker.get("quoteVolume") or 0.0)
            if quote_volume <= 0:
                base_volume = float(ticker.get("baseVolume") or 0.0)
                last = float(ticker.get("last") or 0.0)
                quote_volume = base_volume * last
        except (TypeError, ValueError, OverflowError):
            quote_volume = 0.0
        try:
            bid, ask = float(ticker.get("bid") or 0), float(ticker.get("ask") or 0)
            spread_pct = ((ask - bid) / ((ask + bid) / 2.0) * 100.0) if bid > 0 and ask >= bid else None
        except (TypeError, ValueError, OverflowError):
            spread_pct = None
        if ticker_snapshot and quote_volume < float(min_quote_volume):
            continue
        # Reject only clearly broken/wide quotes at discovery stage; final spread
        # authorization remains in the existing execution path.
        if spread_pct is not None and spread_pct > 1.0:
            continue
        ranked.append((quote_volume, spread_pct if spread_pct is not None else 99.0, symbol))

    if ticker_snapshot:
        ranked.sort(key=lambda row: (row[0], -row[1]), reverse=True)
        symbols = [row[2] for row in ranked[:cap]]
        source = "BULK_TICKER_QUOTE_VOLUME"
    else:
        # Deterministic fallback: prioritize markets with explicit contract metadata,
        # then symbol name. No fabricated liquidity ranking.
        symbols = sorted(eligible, key=lambda s: (
            bool(eligible[s].get("contractSize")),
            bool(eligible[s].get("linear")),
            s
        ), reverse=True)[:cap]
        source = "ACTIVE_MARKET_METADATA_FALLBACK"

    stats = {
        "eligible_markets": len(eligible),
        "ticker_symbols": len(ticker_snapshot),
        "selected": len(symbols),
        "source": source,
        "ticker_error": ticker_error,
        "min_quote_volume": float(min_quote_volume) if ticker_snapshot else None,
    }
    with _UNIVERSE_LOCK:
        _UNIVERSE_CACHE.update({"key": cache_key, "at": now, "symbols": list(symbols), "stats": dict(stats)})
    return symbols, stats


def _closed_frame(frame: Any, timeframe_seconds: int, now_ms: Optional[int] = None) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame) or any(c not in frame.columns for c in _REQUIRED):
        return pd.DataFrame(columns=_REQUIRED)
    x = frame.loc[:, _REQUIRED].copy()
    for col in _REQUIRED:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    x = x.dropna().sort_values("timestamp").drop_duplicates("timestamp")
    if x.empty or (x.volume < 0).any() or (x[["open", "high", "low", "close"]] <= 0).any().any():
        return pd.DataFrame(columns=_REQUIRED)
    if (x.high < x[["open", "close", "low"]].max(axis=1)).any() or (x.low > x[["open", "close", "high"]].min(axis=1)).any():
        return pd.DataFrame(columns=_REQUIRED)
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    return x[x.timestamp + int(timeframe_seconds) * 1000 <= now_ms].reset_index(drop=True)


def score_strategy_proximity(frame: Any, timeframe_seconds: int = 900,
                             min_adx: float = 18.0,
                             now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Score M15 setup proximity (not entry readiness) on closed candles only."""
    x = _closed_frame(frame, timeframe_seconds, now_ms)
    out: Dict[str, Any] = {
        "score": 0.0, "side_hint": "NEUTRAL", "state": "REJECTED",
        "reasons": [], "failed_features": [], "data_quality": "UNKNOWN",
        "role": "DISCOVERY_ONLY",
    }
    if len(x) < 110:
        out.update({"data_quality": "INSUFFICIENT_CLOSED_CANDLES", "failed_features": ["history_under_110_closed_candles"]})
        return out

    close = x.close.astype(float)
    high, low, volume = x.high.astype(float), x.low.astype(float), x.volume.astype(float)
    price = float(close.iloc[-1])
    prev_close = close.shift(1)
    tr = pd.concat([(high-low), (high-prev_close).abs(), (low-prev_close).abs()], axis=1).max(axis=1)
    atr_s = tr.rolling(14, min_periods=14).mean()
    atr = float(atr_s.iloc[-1])
    if not np.isfinite(atr) or atr <= 0 or price <= 0:
        out.update({"data_quality": "INVALID_ATR_OR_PRICE", "failed_features": ["invalid_atr_or_price"]})
        return out

    # Wilder-style directional movement; conservative NaN handling.
    up, down = high.diff(), -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    atr_w = tr.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    plus_di = 100.0 * plus_dm.ewm(alpha=1/14, adjust=False, min_periods=14).mean() / atr_w.replace(0, np.nan)
    minus_di = 100.0 * minus_dm.ewm(alpha=1/14, adjust=False, min_periods=14).mean() / atr_w.replace(0, np.nan)
    dx = 100.0 * (plus_di-minus_di).abs() / (plus_di+minus_di).replace(0, np.nan)
    adx = float(dx.ewm(alpha=1/14, adjust=False, min_periods=14).mean().iloc[-1])

    ema9 = close.ewm(span=9, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()
    ema100 = close.ewm(span=100, adjust=False).mean()
    ema9_v, ema50_v, ema100_v = float(ema9.iloc[-1]), float(ema50.iloc[-1]), float(ema100.iloc[-1])
    ema50_slope = float(ema50.iloc[-1] - ema50.iloc[-5])
    trend = "BUY" if ema50_v > ema100_v and ema50_slope > 0 else "SELL" if ema50_v < ema100_v and ema50_slope < 0 else "NEUTRAL"

    # UTC daily session VWAP using OHLC4; no look-ahead and no incomplete candle.
    day = (x.timestamp.astype("int64") // 86_400_000)
    session = x.loc[day == day.iloc[-1]]
    typical = (session.open + session.high + session.low + session.close) / 4.0
    vwap = float((typical * session.volume).sum() / session.volume.sum()) if float(session.volume.sum()) > 0 else float("nan")

    macd_line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    macd_signal = macd_line.ewm(span=9, adjust=False).mean()
    macd_hist = macd_line - macd_signal
    macd_value, macd_sig, macd_h = float(macd_line.iloc[-1]), float(macd_signal.iloc[-1]), float(macd_hist.iloc[-1])

    momentum = close.diff()
    smooth1 = momentum.ewm(span=25, adjust=False).mean()
    smooth2 = smooth1.ewm(span=13, adjust=False).mean()
    abs1 = momentum.abs().ewm(span=25, adjust=False).mean()
    abs2 = abs1.ewm(span=13, adjust=False).mean()
    tsi = float((100.0 * smooth2 / abs2.replace(0, np.nan)).iloc[-1])

    vol_base = float(volume.iloc[-21:-1].mean())
    vol_ratio = float(volume.iloc[-1] / vol_base) if vol_base > 0 else 0.0
    ema_gap_atr = abs(price - ema9_v) / atr
    vwap_gap_atr = abs(price - vwap) / atr if np.isfinite(vwap) else float("inf")

    score = 0.0
    reasons: List[str] = []
    failed: List[str] = []
    if adx >= float(min_adx):
        score += 20; reasons.append("adx_trend_strength_pass")
    else:
        failed.append("adx_below_18")
    if trend in ("BUY", "SELL"):
        score += 20; reasons.append(f"m15_ema50_100_{trend.lower()}_alignment")
    else:
        failed.append("m15_trend_not_aligned")
    if ema_gap_atr <= 0.8:
        score += 15; reasons.append("price_near_ema9")
    elif ema_gap_atr <= 1.5:
        score += 8; reasons.append("price_approaching_ema9")
    else:
        failed.append("price_extended_from_ema9")
    if vwap_gap_atr <= 0.8:
        score += 15; reasons.append("price_near_session_vwap")
    elif vwap_gap_atr <= 1.5:
        score += 8; reasons.append("price_approaching_session_vwap")
    else:
        failed.append("price_extended_from_session_vwap")

    momentum = score_macd_tsi_confluence(x, trend if trend in ("BUY", "SELL") else "BUY")
    momentum_side = "BUY" if macd_h > 0 and tsi > 0 else "SELL" if macd_h < 0 and tsi < 0 else "NEUTRAL"
    # Momentum contributes graded confluence points; it is not a standalone veto.
    score += float(momentum.get("score", 0.0))
    reasons.extend(f"momentum:{item}" for item in momentum.get("reasons", []))
    if momentum_side not in ("NEUTRAL", trend):
        failed.append("momentum_opposes_m15_trend")
    if vol_ratio >= 0.8:
        score += 10; reasons.append("volume_not_thin")
    else:
        failed.append("volume_thin")

    side = trend if trend == momentum_side else "NEUTRAL"
    qualified = adx >= float(min_adx) and score >= 55 and side in ("BUY", "SELL")
    out.update({
        "score": round(score, 2), "side_hint": side,
        "state": "PREPARING" if qualified else "REJECTED",
        "reasons": reasons, "failed_features": failed,
        "data_quality": "VALID_CLOSED_CANDLES",
        "price": price, "atr": atr, "adx": round(adx, 2),
        "ema9": ema9_v, "ema50": ema50_v, "ema100": ema100_v,
        "session_vwap": vwap if np.isfinite(vwap) else None,
        "ema9_distance_atr": round(ema_gap_atr, 3),
        "vwap_distance_atr": round(vwap_gap_atr, 3),
        "macd": macd_value, "macd_signal": macd_sig, "macd_histogram": macd_h,
        "tsi": tsi, "volume_ratio": round(vol_ratio, 3),
        "macd_tsi_confluence_score": momentum.get("score", 0.0),
        "macd_tsi_confluence_state": momentum.get("state", "UNAVAILABLE"),
        "macd_tsi_fresh_cross": momentum.get("fresh_cross", False),
        "macd_tsi_expansion": momentum.get("expansion", False),
        "latest_closed_timestamp": int(x.timestamp.iloc[-1]),
        "side_hint_is_soft": True, "entry_authorized": False,
    })
    return out


def strategy_proximity_scan(symbols: Iterable[str], fetch_frame,
                            timeframe_seconds: int = 900, top_n: int = 40,
                            max_symbols: int = 100, min_adx: float = 18.0,
                            should_stop=None, now_ms: Optional[int] = None):
    """Bounded scan using caller's shared cache; returns only strategy-near candidates."""
    universe = list(symbols)[:max(1, int(max_symbols))]
    stats = {"total": len(universe), "valid_data": 0, "qualified": 0,
             "rejected": 0, "data_error": 0, "stopped_early": False}
    rows = []
    for symbol in universe:
        if should_stop and should_stop():
            stats["stopped_early"] = True
            break
        try:
            result = score_strategy_proximity(fetch_frame(symbol), timeframe_seconds, min_adx, now_ms)
            if result.get("data_quality") != "VALID_CLOSED_CANDLES":
                stats["data_error"] += 1
                continue
            stats["valid_data"] += 1
            if result.get("state") == "PREPARING":
                rows.append({"symbol": str(symbol), "source": "strategy_proximity",
                             "score": result["score"], "side": result["side_hint"],
                             **result})
            else:
                stats["rejected"] += 1
        except Exception:
            stats["data_error"] += 1
    rows.sort(key=lambda row: (float(row.get("score", 0)), -float(row.get("ema9_distance_atr", 99)),
                               -float(row.get("vwap_distance_atr", 99))), reverse=True)
    selected = rows[:max(0, int(top_n))]
    stats["qualified"] = len(rows)
    stats["selected"] = len(selected)
    stats["deferred_by_top_n"] = max(0, len(rows)-len(selected))
    return selected, stats
