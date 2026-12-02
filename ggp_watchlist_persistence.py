"""Bounded, versioned persistence for institutional Watchlist candidates.

This stores candidate metadata in the existing TradeJournal runtime_state table.
It never stores open-position state, exchange credentials, DataFrames, or orders.
Restored candidates are marked stale and must be revalidated against fresh exchange
candles by the existing entry pipeline before they can authorize an order.
"""
from __future__ import annotations

import math
import numbers
import time
from typing import Any, Dict, Mapping, Optional

WATCHLIST_STATE_KEY = "institutional_watchlist_v1"
WATCHLIST_SCHEMA_VERSION = 1
DEFAULT_WATCHLIST_TTL_SEC = 6 * 60 * 60
DEFAULT_MAX_ITEMS = 150

# Keep the snapshot intentionally small. Full analysis is recomputed from fresh
# candles; this list only preserves candidate identity, lifecycle and useful ranking
# evidence between process restarts.
PERSISTED_FIELDS = (
    "symbol", "exchange_symbol", "side", "side_hints", "score", "discovery_score",
    "source", "sources", "first_seen", "first_seen_at", "last_update", "last_updated",
    "decision_state", "decision_reason", "decision_setup_type", "setup_type",
    "event_id", "origin_timestamp", "event_timestamp", "trading_mode",
    "entry_behavior", "entry_behavior_confidence", "entry_behavior_reasons",
    "entry_zone_low", "entry_zone_high", "structural_stop", "price", "adx",
    "market_regime", "regime_direction", "market_intelligence", "liquidity", "order_block",
    "order_block_state", "fvg", "golden_zone", "support_resistance",
    "evidence", "rejection_reasons", "icons", "data_quality",
    "watchlist_stage", "event_lifecycle_state", "retest_status", "retest_type",
    "retest_timestamp", "cross_status", "cross_direction", "cross_age_bars",
    "macd", "indicator_snapshot",
)


def _json_safe(value: Any, *, depth: int = 0) -> Any:
    """Convert supported scalar/container values to bounded JSON-safe data."""
    if depth > 6:
        return None
    if value is None or isinstance(value, (bool, str)):
        return value[:512] if isinstance(value, str) else value
    if isinstance(value, numbers.Integral):
        return int(value)
    if isinstance(value, numbers.Real):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, Mapping):
        clean: Dict[str, Any] = {}
        for key, item in list(value.items())[:64]:
            key_text = str(key)[:96]
            safe_item = _json_safe(item, depth=depth + 1)
            if safe_item is not None or item is None:
                clean[key_text] = safe_item
        return clean
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, depth=depth + 1) for item in value[:64]]
    # In particular, pandas DataFrames/Series and exchange objects are not stored.
    return None


def build_watchlist_snapshot(
    watchlist: Mapping[str, Any],
    *,
    now: Optional[float] = None,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> Dict[str, Any]:
    timestamp = float(time.time() if now is None else now)
    bounded_items = []
    for key, row in (watchlist or {}).items():
        if isinstance(row, dict):
            last_update = row.get("last_update", row.get("last_updated", 0))
            try:
                freshness = float(last_update or 0)
            except (TypeError, ValueError, OverflowError):
                freshness = 0.0
            bounded_items.append((freshness, str(key), row))
    bounded_items.sort(key=lambda item: item[0], reverse=True)

    items: Dict[str, Dict[str, Any]] = {}
    limit = max(1, min(int(max_items), DEFAULT_MAX_ITEMS))
    for _freshness, key, row in bounded_items[:limit]:
        clean = {}
        for field in PERSISTED_FIELDS:
            if field in row:
                safe_value = _json_safe(row[field])
                if safe_value is not None or row[field] is None:
                    clean[field] = safe_value
        symbol = clean.get("symbol") or key
        if not symbol:
            continue
        clean["symbol"] = str(symbol)[:128]
        items[key[:128]] = clean

    return {
        "schema_version": WATCHLIST_SCHEMA_VERSION,
        "saved_at": timestamp,
        "items": items,
    }


def restore_watchlist_snapshot(
    snapshot: Any,
    *,
    now: Optional[float] = None,
    ttl_sec: int = DEFAULT_WATCHLIST_TTL_SEC,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> Dict[str, Dict[str, Any]]:
    if not isinstance(snapshot, dict):
        return {}
    if snapshot.get("schema_version") != WATCHLIST_SCHEMA_VERSION:
        return {}
    try:
        saved_at = float(snapshot.get("saved_at"))
        current = float(time.time() if now is None else now)
    except (TypeError, ValueError, OverflowError):
        return {}
    if not math.isfinite(saved_at) or not math.isfinite(current):
        return {}
    age = current - saved_at
    if age < -300 or age > max(0, int(ttl_sec)):
        return {}

    raw_items = snapshot.get("items")
    if not isinstance(raw_items, dict):
        return {}
    restored: Dict[str, Dict[str, Any]] = {}
    limit = max(1, min(int(max_items), DEFAULT_MAX_ITEMS))
    for key, row in list(raw_items.items())[:limit]:
        if not isinstance(row, dict):
            continue
        clean = _json_safe(row)
        if not isinstance(clean, dict):
            continue
        symbol = str(clean.get("symbol") or key or "").strip()
        if not symbol:
            continue
        clean["symbol"] = symbol[:128]
        clean["restored_from_persistence"] = True
        clean["restored_at"] = current
        clean["fresh_revalidation_required"] = True
        clean["data_quality"] = "PERSISTED_REQUIRES_FRESH_REVALIDATION"
        restored[str(key)[:128]] = clean
    return restored


def save_watchlist_snapshot(
    journal: Any,
    watchlist: Mapping[str, Any],
    *,
    now: Optional[float] = None,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> bool:
    if journal is None:
        return False
    snapshot = build_watchlist_snapshot(watchlist, now=now, max_items=max_items)
    journal.set_runtime_state(WATCHLIST_STATE_KEY, snapshot)
    return True


def load_watchlist_snapshot(
    journal: Any,
    *,
    now: Optional[float] = None,
    ttl_sec: int = DEFAULT_WATCHLIST_TTL_SEC,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> Dict[str, Dict[str, Any]]:
    if journal is None:
        return {}
    snapshot = journal.get_runtime_state(WATCHLIST_STATE_KEY, {})
    return restore_watchlist_snapshot(
        snapshot, now=now, ttl_sec=ttl_sec, max_items=max_items
    )
