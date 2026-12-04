"""MACD Extreme event lifecycle for the existing unified institutional Watchlist.

Discovery only: this module never authorizes or submits an order. The production
entry boundary must independently validate the matching MACD event identity.
"""
from __future__ import annotations

from typing import Any, Dict, Mapping, Optional
import time

from macd_extreme_prototype import (
    Candle, MacdConfig, MacdEvent, Side, detect_extreme_cross,
)

TERMINAL_STATES = {"REJECTED", "INVALIDATED", "EXPIRED", "CONSUMED"}
ACTIVE_STATES = {
    "MACD_CROSS_DETECTED", "INSTITUTIONAL_ANALYSIS",
    "WAITING_FOR_RETEST", "WAITING_FOR_REJECTION", "ENTRY_READY",
}


def _number(value: Any) -> Optional[float]:
    try:
        result = float(value)
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError, OverflowError):
        return None


def dataframe_to_candles(frame: Any) -> list[Candle]:
    """Convert a pandas-like OHLCV frame without relying on its current row being closed."""
    if frame is None or not hasattr(frame, "columns"):
        return []
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    if not required.issubset(set(frame.columns)):
        return []
    candles: list[Candle] = []
    try:
        rows = frame.loc[:, ["timestamp", "open", "high", "low", "close", "volume"]].to_dict("records")
    except Exception:
        return []
    for row in rows:
        values = [_number(row.get(k)) for k in ("timestamp", "open", "high", "low", "close", "volume")]
        if any(value is None for value in values):
            return []
        candles.append(Candle(
            timestamp=int(values[0]), open=values[1], high=values[2],
            low=values[3], close=values[4], volume=values[5],
        ))
    return candles


class MacdExtremeWatchlist:
    """Bounded, persistent event state; candidate rows are discovery hints only."""

    def __init__(self, config: MacdConfig = MacdConfig(), max_items: int = 150):
        self.config = config
        self.max_items = max(1, min(int(max_items), 500))
        self.events: Dict[str, Dict[str, Any]] = {}
        self.consumed: Dict[str, int] = {}

    def scan(self, symbol: str, frame: Any, now_ms: int) -> Optional[Dict[str, Any]]:
        candles = dataframe_to_candles(frame)
        event = detect_extreme_cross(symbol, candles, now_ms, self.config)
        if event is None or not bool(event.extreme_confirmed):
            self.expire(now_ms)
            return None
        if event.event_id in self.consumed or event.event_id in self.events:
            return None
        # One active MACD lifecycle per symbol: a newer cross cannot overwrite
        # or compete with a still-reserved institutional analysis.
        reserved = next(
            (row for row in self.events.values()
             if str(row.get("symbol") or "") == str(event.symbol)),
            None,
        )
        if reserved is not None:
            return None
        row = {
            "event_id": event.event_id,
            "macd_event_id": event.event_id,
            "symbol": event.symbol,
            "side": event.side.value,
            "side_hints": [event.side.value],
            "cross_timestamp": int(event.cross_timestamp),
            "macd_atr": float(event.macd_atr),
            "signal_atr": float(event.signal_atr),
            "histogram_atr": float(event.histogram_atr),
            "extreme_percentile": float(event.extreme_percentile),
            "decision_state": "WAITING_FOR_CONFIRMATION",
            "watchlist_stage": "MACD_CROSS_DETECTED",
            "macd_lifecycle_state": "INSTITUTIONAL_ANALYSIS",
            "decision_reason": "MACD_EXTREME_CROSS_DETECTED_INSTITUTIONAL_ANALYSIS_PENDING",
            "icons": {
                "macd_cross": "🟢" if event.side == Side.BUY else "🔴",
                "macd_lifecycle": "🔍",
                "status": "🟡",
            },
            "macd_extreme_confirmed": bool(event.extreme_confirmed),
            "macd_label": f"MACD {event.side.value}" + (" EXTREME" if event.extreme_confirmed else "") + " CROSS",
            "source": "macd_extreme_scanner",
            "first_seen": time.time(),
            "last_update": time.time(),
            "fresh_revalidation_required": False,
        }
        self.events[event.event_id] = row
        self._bound()
        return dict(row)

    def update_state(self, event_id: str, state: str, reason: str = "") -> bool:
        row = self.events.get(str(event_id))
        if not row:
            return False
        normalized = str(state or "").upper()
        if normalized not in ACTIVE_STATES | TERMINAL_STATES:
            raise ValueError("invalid_macd_watchlist_state")
        row["macd_lifecycle_state"] = normalized
        row["decision_reason"] = str(reason or normalized)[:256]
        row["last_update"] = time.time()
        if normalized in TERMINAL_STATES:
            self.consumed[str(event_id)] = int(row.get("cross_timestamp", 0))
            self.events.pop(str(event_id), None)
        self._bound()
        return True

    def expire(self, now_ms: int) -> int:
        expired = []
        ttl = self.config.max_cross_age_bars * self.config.timeframe_ms
        for event_id, row in self.events.items():
            cross_ts = int(row.get("cross_timestamp", 0) or 0)
            if now_ms - (cross_ts + self.config.timeframe_ms) > ttl:
                expired.append(event_id)
        for event_id in expired:
            row = self.events.pop(event_id)
            self.consumed[event_id] = int(row.get("cross_timestamp", 0))
        self._bound()
        return len(expired)

    def candidates(self) -> list[Dict[str, Any]]:
        return [dict(row) for row in self.events.values()]

    def snapshot(self) -> Dict[str, Any]:
        return {
            "schema_version": 1,
            "saved_at": time.time(),
            "events": [dict(row) for row in self.events.values()],
            "consumed": dict(self.consumed),
        }

    def restore(self, snapshot: Any, now_ms: int) -> int:
        if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 1:
            return 0
        events = snapshot.get("events")
        consumed = snapshot.get("consumed")
        if not isinstance(events, list) or not isinstance(consumed, dict):
            return 0
        restored = {}
        consumed_ids = {str(key) for key in consumed.keys()}
        for row in events[: self.max_items]:
            if not isinstance(row, dict):
                continue
            event_id = str(row.get("event_id") or "")
            symbol = str(row.get("symbol") or "")
            side = str(row.get("side") or "").upper()
            cross_ts = _number(row.get("cross_timestamp"))
            if (not event_id or event_id in consumed_ids or not symbol
                    or side not in {"BUY", "SELL"} or cross_ts is None):
                continue
            if int(cross_ts) + self.config.timeframe_ms > int(now_ms):
                continue
            explicit_extreme = row.get("macd_extreme_confirmed")
            percentile = _number(row.get("extreme_percentile", row.get("macd_extreme_percentile")))
            inferred_extreme = (
                percentile is not None and (
                    (side == "BUY" and percentile <= self.config.extreme_tail)
                    or (side == "SELL" and percentile >= 1.0 - self.config.extreme_tail)
                )
            )
            if explicit_extreme is not True and not inferred_extreme:
                continue
            if now_ms - (int(cross_ts) + self.config.timeframe_ms) > self.config.max_cross_age_bars * self.config.timeframe_ms:
                continue
            clean = dict(row)
            clean["decision_state"] = "WAITING_FOR_CONFIRMATION"
            clean["watchlist_stage"] = "MACD_CROSS_RESTORED_REVALIDATION_REQUIRED"
            clean["fresh_revalidation_required"] = True
            restored[event_id] = clean
        self.events = restored
        self.consumed = {
            str(k): int(v) for k, v in list(consumed.items())[-self.max_items * 4 :]
            if str(k)
        }
        self._bound()
        return len(self.events)

    def _bound(self) -> None:
        if len(self.events) > self.max_items:
            ordered = sorted(
                self.events.items(),
                key=lambda pair: int(pair[1].get("cross_timestamp", 0)),
                reverse=True,
            )
            self.events = dict(ordered[: self.max_items])
        if len(self.consumed) > self.max_items * 4:
            ordered = sorted(self.consumed.items(), key=lambda pair: pair[1], reverse=True)
            self.consumed = dict(ordered[: self.max_items * 4])


def validate_sweep_anchored_stop(
    side: str,
    stop_price: float,
    entry_price: float,
    sweep_extreme: float,
    sweep_timestamp: int,
    atr: float,
    *,
    cross_timestamp: int,
    now_ms: int,
    timeframe_ms: int = 900_000,
    max_event_age_bars: int = 4,
    buffer_atr: float = 0.25,
    min_price_buffer_pct: float = 0.0005,
) -> Dict[str, Any]:
    """Fail closed unless the stop is beyond the verified sweep wick with volatility padding."""
    direction = str(side or "").upper()
    try:
        stop, entry, extreme, volatility = map(
            float, (stop_price, entry_price, sweep_extreme, atr)
        )
        sweep_ts, cross_ts, now = int(sweep_timestamp), int(cross_timestamp), int(now_ms)
        tf, age = int(timeframe_ms), int(max_event_age_bars)
        values = (stop, entry, extreme, volatility)
        if direction not in {"BUY", "SELL"} or not all(
            value == value and abs(value) != float("inf") for value in values
        ):
            return {"valid": False, "reason": "invalid_sweep_stop_inputs"}
        if not (stop > 0 and entry > 0 and extreme > 0 and volatility > 0):
            return {"valid": False, "reason": "invalid_sweep_stop_geometry"}
        if sweep_ts <= 0 or cross_ts <= 0 or tf <= 0 or age < 1:
            return {"valid": False, "reason": "invalid_sweep_event_timing"}
        if sweep_ts + tf > now:
            return {"valid": False, "reason": "sweep_candle_not_closed"}
        if sweep_ts < cross_ts - age * tf:
            return {"valid": False, "reason": "sweep_outside_macd_event_window"}
        buffer = max(volatility * float(buffer_atr), entry * float(min_price_buffer_pct))
        if not (buffer > 0 and buffer == buffer and abs(buffer) != float("inf")):
            return {"valid": False, "reason": "invalid_sweep_stop_buffer"}
        if direction == "BUY":
            valid = stop < entry and stop <= extreme - buffer
        else:
            valid = stop > entry and stop >= extreme + buffer
        return {
            "valid": bool(valid),
            "reason": "stop_beyond_sweep_extreme" if valid else "stop_not_beyond_sweep_extreme",
            "side": direction,
            "sweep_timestamp": sweep_ts,
            "sweep_extreme": extreme,
            "buffer": buffer,
            "stop_price": stop,
            "entry_price": entry,
            "cross_timestamp": cross_ts,
        }
    except (TypeError, ValueError, OverflowError):
        return {"valid": False, "reason": "malformed_sweep_stop_inputs"}


def validate_post_cross_retest(
    frame: Any,
    side: str,
    cross_timestamp: int,
    zones: list[Mapping[str, Any]],
    *,
    min_wick_ratio: float = 0.35,
    min_close_location: float = 0.65,
    preferred_zone_kind: Optional[str] = None,
    allow_cross_candle_entry: bool = False,
) -> Dict[str, Any]:
    """Validate a causal-zone rejection on a later candle or, when enabled, the MACD cross candle itself."""
    direction = str(side or "").upper()
    if direction not in {"BUY", "SELL"} or int(cross_timestamp or 0) <= 0:
        return {"ready": False, "state": "REJECTED", "reason": "invalid_cross_context"}
    if frame is None or not hasattr(frame, "iloc") or len(frame) == 0:
        return {"ready": False, "state": "WAITING_FOR_RETEST", "reason": "closed_frame_unavailable"}
    required = {"timestamp", "open", "high", "low", "close"}
    if not required.issubset(set(frame.columns)):
        return {"ready": False, "state": "REJECTED", "reason": "closed_frame_schema_invalid"}
    causal = []
    for zone in zones or []:
        try:
            low = float(zone.get("low"))
            high = float(zone.get("high"))
            formed = int(zone.get("available_timestamp") or 0)
            if 0 < low < high and 0 < formed <= int(cross_timestamp):
                causal.append({
                    "low": low, "high": high, "available_timestamp": formed,
                    "kind": str(zone.get("kind") or "UNKNOWN"),
                })
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
    if not causal:
        return {"ready": False, "state": "WAITING_FOR_CONFIRMATION", "reason": "no_causal_pre_cross_zone"}
    preferred = str(preferred_zone_kind or "").upper()
    if preferred:
        causal.sort(key=lambda zone: str(zone.get("kind") or "").upper() != preferred)
    try:
        candidates = []
        if allow_cross_candle_entry:
            cross_rows = frame[frame["timestamp"].astype("int64") == int(cross_timestamp)]
            if not cross_rows.empty:
                candidates.append(("CROSS_CANDLE", cross_rows.iloc[-1]))
        post = frame[frame["timestamp"].astype("int64") > int(cross_timestamp)]
        if not post.empty:
            candidates.append(("POST_CROSS_RETEST", post.iloc[-1]))
        if not candidates:
            return {
                "ready": False,
                "state": "WAITING_FOR_RETEST" if not allow_cross_candle_entry else "WAITING_FOR_CONFIRMATION",
                "reason": "no_closed_candle_after_cross" if not allow_cross_candle_entry else "closed_macd_cross_candle_unavailable",
            }

        last_waiting = {"ready": False, "state": "WAITING_FOR_RETEST", "reason": "post_cross_zone_retest_missing"}
        for trigger_type, candle in candidates:
            op, hi, lo, cl = (float(candle[k]) for k in ("open", "high", "low", "close"))
            candle_range = hi - lo
            if candle_range <= 0:
                last_waiting = {
                    "ready": False, "state": "WAITING_FOR_REJECTION",
                    "reason": "zero_range_entry_confirmation_candle",
                }
                continue
            touched = [z for z in causal if lo <= z["high"] and hi >= z["low"]]
            if not touched:
                last_waiting = {
                    "ready": False, "state": "WAITING_FOR_RETEST",
                    "reason": "cross_candle_zone_touch_missing" if trigger_type == "CROSS_CANDLE" else "post_cross_zone_retest_missing",
                }
                continue
            if direction == "BUY":
                wick_ratio = max(0.0, min(op, cl) - lo) / candle_range
                close_location = (cl - lo) / candle_range
                directional = cl > op
            else:
                wick_ratio = max(0.0, hi - max(op, cl)) / candle_range
                close_location = (hi - cl) / candle_range
                directional = cl < op
            ready = bool(
                directional and wick_ratio >= float(min_wick_ratio)
                and close_location >= float(min_close_location)
            )
            result = {
                "ready": ready,
                "state": "REJECTION_CONFIRMED" if ready else "WAITING_FOR_REJECTION",
                "reason": (
                    ("cross_candle_institutional_rejection_confirmed" if trigger_type == "CROSS_CANDLE"
                     else "post_cross_retest_rejection_confirmed")
                    if ready else
                    ("cross_candle_without_directional_rejection" if trigger_type == "CROSS_CANDLE"
                     else "post_cross_retest_without_directional_rejection")
                ),
                "trigger_type": trigger_type,
                "timestamp": int(candle["timestamp"]),
                "wick_ratio": float(wick_ratio),
                "close_location": float(close_location),
                "zone_count": len(touched),
                "selected_zone": dict(touched[0]),
            }
            if ready:
                return result
            last_waiting = result
        return last_waiting
    except (TypeError, ValueError, KeyError, OverflowError):
        return {"ready": False, "state": "REJECTED", "reason": "post_cross_retest_validation_error"}



def validate_structural_stop(
    side: str, stop_price: float, entry_price: float,
    zone: Mapping[str, Any], atr: float,
) -> Dict[str, Any]:
    """Require the structural stop beyond the retested zone with an ATR safety buffer."""
    direction = str(side or "").upper()
    try:
        stop = float(stop_price)
        entry = float(entry_price)
        volatility = float(atr)
        low = float(zone.get("low"))
        high = float(zone.get("high"))
        values = (stop, entry, volatility, low, high)
        if direction not in {"BUY", "SELL"} or not all(
            value == value and abs(value) != float("inf") for value in values
        ):
            return {"valid": False, "reason": "invalid_structural_stop_inputs"}
        if not (stop > 0 and entry > 0 and volatility > 0 and 0 < low < high):
            return {"valid": False, "reason": "invalid_structural_stop_geometry"}
        buffer = max(0.25 * volatility, entry * 0.0005)
        if direction == "BUY":
            valid = stop < entry and stop <= low - buffer
        else:
            valid = stop > entry and stop >= high + buffer
        return {
            "valid": bool(valid),
            "reason": "structural_stop_beyond_retested_zone" if valid else "structural_stop_not_beyond_retested_zone",
            "zone_low": low, "zone_high": high, "buffer": buffer,
            "stop_price": stop, "entry_price": entry,
        }
    except (AttributeError, TypeError, ValueError, OverflowError):
        return {"valid": False, "reason": "malformed_structural_stop_inputs"}
