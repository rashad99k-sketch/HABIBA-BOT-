"""Canonical two-strategy institutional entry contracts.

This module is deliberately execution-free.  It normalizes the existing setup
engines, evaluates only closed candles, and produces evidence for the existing
UnifiedEntryAuthority/execution path.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from enum import Enum
import hashlib
import math
from typing import Any, Iterable, Mapping, Optional

import pandas as pd


INSTITUTIONAL_ZONE_GOLDEN_CROSS = "INSTITUTIONAL_ZONE_GOLDEN_CROSS"
INSTITUTIONAL_PRICE_ACTION = "INSTITUTIONAL_PRICE_ACTION"
PRICE_ACTION_SETUPS = frozenset({
    "LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL",
    "TREND_CONTINUATION_RETEST", "ACCEPTANCE_CONTINUATION",
    "EXHAUSTION_REVERSAL",
})
GOLDEN_CROSS_SETUP = "INSTITUTIONAL_GOLDEN_CROSS"


class OpportunityState(str, Enum):
    NEAR_SETUP = "NEAR_SETUP"
    SETUP_FORMING = "SETUP_FORMING"
    WAITING_FOR_RETEST = "WAITING_FOR_RETEST"
    RETEST_CONFIRMED = "RETEST_CONFIRMED"
    ENTRY_READY = "ENTRY_READY"
    INVALIDATED = "INVALIDATED"
    EXPIRED = "EXPIRED"


def strategy_for_setup(setup_type: Any) -> str:
    """Map legacy setup labels to exactly one canonical entry strategy."""
    setup = str(setup_type or "").strip().upper()
    if setup in PRICE_ACTION_SETUPS:
        return INSTITUTIONAL_PRICE_ACTION
    # The legacy early cross is retained as an implementation detail of the
    # canonical golden-cross family; it is not a third strategy.
    if setup in {"EARLY_CROSS_CONTINUATION", GOLDEN_CROSS_SETUP,
                 "INSTITUTIONAL_ZONE_GOLDEN_CROSS"}:
        return INSTITUTIONAL_ZONE_GOLDEN_CROSS
    return "NONE"


def setup_family(setup_type: Any) -> str:
    strategy = strategy_for_setup(setup_type)
    return "PRICE_ACTION_SETUP" if strategy == INSTITUTIONAL_PRICE_ACTION else strategy


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def canonical_cross_symbol(symbol: Any) -> str:
    """Normalize exchange/base symbols for stable cross-event identity."""
    value = str(symbol or "").strip().upper().replace(" ", "")
    if not value:
        return ""
    value = value.split(":", 1)[0].replace("-PERP", "").replace("_PERP", "")
    if "/" in value:
        value = value.split("/", 1)[0]
    elif value.endswith("USDT"):
        value = value[:-4]
    return value


def build_cross_event_key(symbol: Any, direction: Any, timeframe_ms: int, timestamp: Any) -> str:
    """Build the one canonical identity key shared by discovery and entry analysis."""
    return (
        f"{canonical_cross_symbol(symbol)}|{str(direction or '').upper()}|"
        f"{int(timeframe_ms)}|{int(timestamp)}|EMA50_100"
    )


def build_cross_event_id(symbol: Any, direction: Any, timeframe_ms: int, timestamp: Any) -> str:
    """Return the stable hash for a closed EMA50/EMA100 cross event."""
    return hashlib.sha256(build_cross_event_key(symbol, direction, timeframe_ms, timestamp).encode()).hexdigest()[:24]


def _closed_frame(frame: Any, now_ms: Optional[int] = None,
                  timeframe_ms: int = 900_000) -> pd.DataFrame:
    required = ["timestamp", "open", "high", "low", "close", "volume"]
    if not isinstance(frame, pd.DataFrame) or any(c not in frame.columns for c in required):
        return pd.DataFrame(columns=required)
    x = frame.loc[:, required].copy()
    for col in required:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    x = x.dropna().sort_values("timestamp").drop_duplicates("timestamp")
    if x.empty or (x.volume < 0).any() or (x[["open", "high", "low", "close"]] <= 0).any().any():
        return pd.DataFrame(columns=required)
    if (x.high < x[["open", "close", "low"]].max(axis=1)).any() or (x.low > x[["open", "close", "high"]].min(axis=1)).any():
        return pd.DataFrame(columns=required)
    if now_ms is not None:
        x = x[x.timestamp + int(timeframe_ms) <= int(now_ms)]
    return x.reset_index(drop=True)


def _atr(x: pd.DataFrame, period: int = 14) -> float:
    prev = x.close.shift(1)
    tr = pd.concat([x.high - x.low, (x.high - prev).abs(), (x.low - prev).abs()], axis=1).max(axis=1)
    value = tr.rolling(period, min_periods=period).mean().iloc[-1] if len(x) else float("nan")
    return float(value) if _finite(value) and float(value) > 0 else float("nan")


def _adx(x: pd.DataFrame, period: int = 14) -> float:
    if len(x) < period + 2:
        return float("nan")
    up, down = x.high.diff(), -x.low.diff()
    tr = pd.concat([x.high - x.low, (x.high - x.close.shift()).abs(), (x.low - x.close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    plus = 100 * up.where((up > down) & (up > 0), 0.0).ewm(alpha=1 / period, adjust=False).mean() / atr.replace(0, float("nan"))
    minus = 100 * down.where((down > up) & (down > 0), 0.0).ewm(alpha=1 / period, adjust=False).mean() / atr.replace(0, float("nan"))
    dx = 100 * (plus - minus).abs() / (plus + minus).replace(0, float("nan"))
    value = dx.ewm(alpha=1 / period, adjust=False, min_periods=period).mean().iloc[-1]
    return float(value) if _finite(value) else float("nan")


def _momentum(x: pd.DataFrame) -> dict[str, Any]:
    close = x.close
    fast, slow = close.ewm(span=12, adjust=False).mean(), close.ewm(span=26, adjust=False).mean()
    macd = fast - slow
    signal = macd.ewm(span=9, adjust=False).mean()
    hist = macd - signal
    change = close.diff()
    tsi_num = change.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi_den = change.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
    tsi = 100 * tsi_num / tsi_den.replace(0, float("nan"))
    return {"macd": float(macd.iloc[-1]), "macd_histogram": float(hist.iloc[-1]),
            "macd_direction": "BULLISH" if hist.iloc[-1] > hist.iloc[-2] else "BEARISH",
            "tsi": float(tsi.iloc[-1]) if _finite(tsi.iloc[-1]) else None,
            "tsi_direction": "BULLISH" if tsi.iloc[-1] > tsi.iloc[-2] else "BEARISH"}


def detect_ema50_100_cross(frame: pd.DataFrame, side: str, *, now_ms: Optional[int] = None,
                           timeframe_ms: int = 900_000, max_age_bars: int = 48,
                           symbol: str = "") -> dict[str, Any]:
    """Detect a fresh EMA50/EMA100 event using closed candles only."""
    direction = str(side or "").upper()
    x = _closed_frame(frame, now_ms, timeframe_ms)
    if direction not in {"BUY", "SELL"} or len(x) < 105:
        return {"status": "WAIT", "reason": "INSUFFICIENT_CLOSED_HISTORY", "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS}
    ema50 = x.close.ewm(span=50, adjust=False, min_periods=50).mean()
    ema100 = x.close.ewm(span=100, adjust=False, min_periods=100).mean()
    cross_idx = None
    cross_direction = None
    # The latest cross of either direction owns the regime. An older BUY cross
    # cannot remain executable after a newer SELL cross (and vice versa).
    for idx in range(len(x) - 1, max(0, len(x) - max(1, int(max_age_bars)) - 2), -1):
        prev_gap = float(ema50.iloc[idx - 1] - ema100.iloc[idx - 1])
        gap = float(ema50.iloc[idx] - ema100.iloc[idx])
        if prev_gap <= 0 < gap:
            cross_idx, cross_direction = idx, "BUY"
            break
        if prev_gap >= 0 > gap:
            cross_idx, cross_direction = idx, "SELL"
            break
    if cross_idx is None:
        return {"status": "WAIT", "reason": "NO_FRESH_EMA50_EMA100_CROSS", "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS,
            "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1])}
    if cross_direction != direction:
        return {"status": "WAIT", "reason": "LATEST_EMA50_EMA100_CROSS_OPPOSES_DIRECTION",
            "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS, "direction": cross_direction,
            "cross_timestamp": int(x.timestamp.iloc[cross_idx]),
            "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1])}
    ts = int(x.timestamp.iloc[cross_idx])
    event_key = build_cross_event_key(symbol, direction, timeframe_ms, ts)
    event_id = build_cross_event_id(symbol, direction, timeframe_ms, ts)
    return {"status": "CONFIRMED", "reason": "CLOSED_EMA50_EMA100_CROSS", "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS,
            "direction": direction, "cross_timestamp": ts, "cross_event_id": event_id,
            "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1]),
            "cross_location_timestamp": ts, "cross_age_bars": len(x) - 1 - cross_idx,
            "cross_event_key": event_key}


def evaluate_golden_cross_setup(
    frame: pd.DataFrame, side: str, zones: Iterable[Mapping[str, Any]], *,
    now_ms: Optional[int] = None, timeframe_ms: int = 900_000, symbol: str = "",
) -> dict[str, Any]:
    """Evaluate the complete EMA50/EMA100 + institutional-zone entry contract."""
    direction = str(side or "").upper()
    x = _closed_frame(frame, now_ms, timeframe_ms)
    cross = detect_ema50_100_cross(x, direction, max_age_bars=48,
                                   timeframe_ms=timeframe_ms, symbol=symbol)
    base = {"strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS, "setup_type": GOLDEN_CROSS_SETUP,
            "side": direction, "cross": cross, "state": OpportunityState.SETUP_FORMING.value}
    if cross.get("status") != "CONFIRMED":
        base.update({"state": OpportunityState.NEAR_SETUP.value, "reason": cross.get("reason")})
        return base
    cross_ts = int(cross["cross_timestamp"])
    cross_idx = next((i for i, ts in enumerate(x.timestamp) if int(ts) == cross_ts), None)
    if cross_idx is None:
        base.update({"state": OpportunityState.INVALIDATED.value, "reason": "cross_candle_not_closed"})
        return base

    from zone_quality_evaluator import evaluate_zone_quality

    expected_kind = {"BUY": {"DEMAND", "ORDER_BLOCK", "BULLISH"},
                     "SELL": {"SUPPLY", "ORDER_BLOCK", "BEARISH"}}.get(direction, set())
    candidates = []
    last_quality = None
    cross_candle = x.iloc[cross_idx]
    for raw in zones or ():
        if not isinstance(raw, Mapping):
            continue
        try:
            low, high = float(raw.get("low")), float(raw.get("high"))
        except (TypeError, ValueError):
            continue
        kind = str(raw.get("kind") or raw.get("type") or "").upper()
        # Generic SUPPORT/RESISTANCE is deliberately not accepted as institutional provenance.
        if not (0 < low < high and kind in expected_kind):
            continue
        if not (float(cross_candle.low) <= high and float(cross_candle.high) >= low):
            continue
        candidate = dict(raw)
        candidate.setdefault("zone_id", f"zone:{direction}:{int(cross_ts)}:{low:.12g}:{high:.12g}")
        candidate["kind"] = kind
        if candidate.get("formation_timestamp") is None:
            candidate["formation_timestamp"] = next(
                (candidate.get(key) for key in (
                    "zone_created_timestamp", "created_timestamp",
                    "origin_timestamp", "created_at_timestamp", "available_timestamp",
                ) if candidate.get(key) is not None),
                None,
            )
        if candidate.get("fresh") is None:
            candidate.pop("fresh", None)

        # Stage 1 is only a provisional qualification at the cross. Do not claim
        # retest quality before the actual breakout/retest candle is identified.
        provisional = evaluate_zone_quality(
            direction, candidate, x.to_dict("records"),
            crossover={"status": "ACCEPT", "timestamp": cross_ts,
                       "cross_event_id": cross["cross_event_id"]},
            as_of_timestamp=int(x.timestamp.iloc[-1]),
        )
        last_quality = provisional
        candidates.append((candidate, provisional, low, high))

    if not candidates:
        base.update({"state": OpportunityState.INVALIDATED.value,
                     "reason": "CROSS_OUTSIDE_STRONG_INSTITUTIONAL_ZONE",
                     "zone_quality": last_quality})
        return base

    # Prefer provisionally stronger zones; distance is only a tie-breaker.
    candidates.sort(
        key=lambda item: (
            int(item[1].get("score", 0) or 0),
            -max(item[2] - float(x.close.iloc[-1]), 0.0,
                 float(x.close.iloc[-1]) - item[3]),
        ),
        reverse=True,
    )

    best_waiting = None
    consumed_retests = []
    stale_retests = []
    for selected, provisional_quality, low, high in candidates:
        if provisional_quality.get("status") != "VALID" or int(provisional_quality.get("score", 0) or 0) < 70:
            continue

        breakout_idx = None
        for i in range(cross_idx + 1, len(x)):
            candle = x.iloc[i]
            breakout = (
                float(candle.close) > high and float(candle.close) > float(candle.open)
                if direction == "BUY" else
                float(candle.close) < low and float(candle.close) < float(candle.open)
            )
            if breakout:
                breakout_idx = i
                break
        if breakout_idx is None:
            if best_waiting is None:
                best_waiting = (selected, provisional_quality, None, None)
            continue

        # A failed first touch consumes this setup. Do not silently ignore the
        # failed attempt and authorize a later touch as if the zone were fresh.
        first_touch = next((
            i for i in range(breakout_idx + 1, len(x))
            if float(x.low.iloc[i]) <= high and float(x.high.iloc[i]) >= low
        ), None)
        if first_touch is None:
            if best_waiting is None:
                best_waiting = (selected, provisional_quality, breakout_idx, None)
            continue

        candle = x.iloc[first_touch]
        rejected = (
            float(candle.close) > float(candle.open) and float(candle.close) > high
            if direction == "BUY" else
            float(candle.close) < float(candle.open) and float(candle.close) < low
        )
        retest = {
            "timestamp": int(candle.timestamp),
            "cross_event_id": cross["cross_event_id"],
            "breakout_timestamp": int(x.timestamp.iloc[breakout_idx]),
            "confirmed": bool(rejected),
            "attempt_number": 1,
            "failed_attempts_before": 0,
        }
        if not rejected:
            # Consume only this zone's failed first retest. Other independently
            # qualified zones from the same cross may still provide a valid setup.
            consumed_retest = {
                "zone": selected, "zone_quality": provisional_quality,
                "breakout": {"timestamp": int(x.timestamp.iloc[breakout_idx]), "confirmed": True},
                "retest": retest,
            }
            consumed_retests.append(consumed_retest)
            continue

        # Re-evaluate the exact accepted retest on the closed candle, with the
        # crossover identity carried through the evaluator.
        final_quality = evaluate_zone_quality(
            direction, selected, x.to_dict("records"),
            crossover={"status": "ACCEPT", "timestamp": cross_ts,
                       "cross_event_id": cross["cross_event_id"]},
            retest=retest,
            as_of_timestamp=int(x.timestamp.iloc[-1]),
        )
        retest["quality_score_after_retest"] = int(final_quality.get("score", 0) or 0)
        if final_quality.get("status") != "VALID" or int(final_quality.get("score", 0) or 0) < 70:
            base.update({
                "state": OpportunityState.INVALIDATED.value,
                "reason": "ZONE_QUALITY_BELOW_THRESHOLD_AFTER_RETEST",
                "zone": selected, "zone_quality": final_quality,
                "breakout": {"timestamp": int(x.timestamp.iloc[breakout_idx]), "confirmed": True},
                "retest": retest,
            })
            return base

        if int(x.timestamp.iloc[-1]) - int(retest["timestamp"]) > int(timeframe_ms):
            # The first touch already happened; a stale confirmation must not
            # remain pending forever or be revived by a later touch of this zone.
            stale_retest = {
                "zone": selected, "zone_quality": final_quality,
                "breakout": {"timestamp": int(x.timestamp.iloc[breakout_idx]), "confirmed": True},
                "retest": retest,
            }
            stale_retests.append(stale_retest)
            continue

        momentum = _momentum(x)
        adx = _adx(x)
        volume_base = float(x.volume.iloc[max(0, len(x) - 21):-1].mean()) if len(x) >= 21 else 0.0
        volume_ratio = float(x.volume.iloc[-1]) / volume_base if volume_base > 0 else 0.0
        expected = "BULLISH" if direction == "BUY" else "BEARISH"
        momentum_ok = (
            momentum["macd_direction"] == expected
            and momentum["tsi_direction"] == expected
            and ((direction == "BUY" and momentum["macd_histogram"] > 0)
                 or (direction == "SELL" and momentum["macd_histogram"] < 0))
        )
        confirmations = {
            "macd": momentum["macd_direction"] == expected,
            "tsi": momentum["tsi_direction"] == expected,
            "adx": _finite(adx) and adx >= 18,
            "volume": volume_ratio >= 1.0,
            "momentum": momentum_ok,
        }
        if not all(confirmations.values()):
            base.update({"state": OpportunityState.RETEST_CONFIRMED.value,
                         "reason": "MOMENTUM_CONFIRMATION_PENDING", "zone": selected,
                         "zone_quality": final_quality, "retest": retest,
                         "confirmations": confirmations, "adx": adx,
                         "volume_ratio": volume_ratio})
            return base
        event_id = hashlib.sha256(
            f"{cross['cross_event_id']}|{selected['zone_id']}|{retest['timestamp']}".encode()
        ).hexdigest()[:24]
        return {
            **base, "state": OpportunityState.ENTRY_READY.value,
            "reason": "GOLDEN_CROSS_ENTRY_READY", "zone": selected,
            "zone_quality": final_quality, "retest": retest,
            "confirmations": confirmations, "adx": adx, "volume_ratio": volume_ratio,
            "event_id": event_id, "zone_event_id": str(selected["zone_id"]),
        }

    if best_waiting is not None:
        selected, quality, breakout_idx, _ = best_waiting
        base.update({
            "state": OpportunityState.WAITING_FOR_RETEST.value,
            "reason": "WAITING_FOR_DIRECTIONAL_ZONE_BREAKOUT" if breakout_idx is None
                      else "RETEST_PENDING",
            "zone": selected, "zone_quality": quality,
            "breakout": None if breakout_idx is None else {
                "timestamp": int(x.timestamp.iloc[breakout_idx]), "confirmed": True
            },
        })
        return base

    if consumed_retests:
        consumed = consumed_retests[0]
        base.update({
            "state": OpportunityState.INVALIDATED.value,
            "reason": "FIRST_RETEST_FAILED_ZONE_CONSUMED",
            "zone": consumed["zone"], "zone_quality": consumed["zone_quality"],
            "breakout": consumed["breakout"], "retest": consumed["retest"],
            "consumed_zone_count": len(consumed_retests),
        })
        return base
    if stale_retests:
        stale = stale_retests[0]
        base.update({
            "state": OpportunityState.INVALIDATED.value,
            "reason": "RETEST_CONFIRMATION_STALE_ZONE_CONSUMED",
            "zone": stale["zone"], "zone_quality": stale["zone_quality"],
            "breakout": stale["breakout"], "retest": stale["retest"],
            "stale_zone_count": len(stale_retests),
        })
        return base

    base.update({"state": OpportunityState.INVALIDATED.value,
                 "reason": "NO_QUALIFIED_INSTITUTIONAL_ZONE_AFTER_RETEST"})
    return base

def evaluate_zone_score(zone: Mapping[str, Any], *, side: str = "BUY") -> dict[str, Any]:
    """Return the documented 0-100 institutional zone score and audit fields."""
    direction = str(side or "").upper()
    weights = {"origin_strength": 15, "displacement": 15, "bos_mss": 15,
               "liquidity_context": 10, "volume": 10, "freshness": 10,
               "retest_quality": 10, "mitigation": 5, "invalidation": 5,
               "distance": 5}
    def yes(*keys: str) -> bool:
        return any(zone.get(k) is True or zone.get(k) == 1 for k in keys)
    points = {
        "origin_strength": 15 if float(zone.get("strength", 0) or 0) >= 7 else 0,
        "displacement": 15 if yes("displacement_confirmed", "displacement") else 0,
        "bos_mss": 15 if yes("bos_confirmed", "mss_confirmed", "choch_confirmed") else 0,
        "liquidity_context": 10 if yes("liquidity_sweep_confirmed", "liquidity_confirmed") else 0,
        "volume": 10 if yes("volume_confirmed") else 0,
        "freshness": 10 if (zone.get("fresh") is True and int(zone.get("touch_count", 0) or 0) <= 1) else 0,
        "retest_quality": 10 if yes("retest_confirmed", "rejection_confirmed") else 0,
        "mitigation": 5 if int(zone.get("mitigation_count", 0) or 0) == 0 else 0,
        "invalidation": 5 if not yes("invalidated") else 0,
        "distance": 5 if _finite(zone.get("distance_atr")) and float(zone.get("distance_atr")) <= 1.5 else 0,
    }
    score = int(sum(points.values()))
    if yes("invalidated"):
        classification = "INVALIDATED ZONE"
    elif score >= 85:
        classification = "STRONG INSTITUTIONAL ZONE"
    elif score >= 70:
        classification = "HIGH QUALITY ZONE"
    elif score >= 55:
        classification = "MODERATE ZONE"
    else:
        classification = "WEAK / REJECTED"
    return {"score": score, "classification": classification, "side": direction,
            "invalidated": bool(yes("invalidated")), "weights": weights, "points": points}


def classify_opportunity(row: Mapping[str, Any]) -> str:
    decision_state = str(row.get("decision_state", "")).upper()
    if decision_state == "ENTRY_READY":
        return OpportunityState.ENTRY_READY.value
    if decision_state == "WAITING_FOR_RETEST":
        return OpportunityState.WAITING_FOR_RETEST.value
    if decision_state == "WAITING_FOR_CONFIRMATION":
        return OpportunityState.SETUP_FORMING.value
    if decision_state in {"INVALIDATED", "REJECTED"}:
        return OpportunityState.INVALIDATED.value
    if row.get("invalidated"):
        return OpportunityState.INVALIDATED.value
    if row.get("retest_confirmed"):
        return OpportunityState.RETEST_CONFIRMED.value
    if row.get("cross_confirmed") or row.get("setup_type") in PRICE_ACTION_SETUPS:
        return OpportunityState.WAITING_FOR_RETEST.value if row.get("retest_pending", True) else OpportunityState.SETUP_FORMING.value
    return OpportunityState.NEAR_SETUP.value


def normalize_analysis(row: Mapping[str, Any]) -> dict[str, Any]:
    """Attach canonical strategy and transparent scanner/watchlist fields."""
    out = dict(row)
    setup = str(out.get("decision_setup_type") or out.get("setup_type") or "").upper()
    out["strategy"] = strategy_for_setup(setup)
    out["setup_family"] = setup_family(setup)
    # One executable entry strategy is enabled in this deployment.
    out["strategy_count"] = 1
    out["opportunity_state"] = classify_opportunity(out)
    out["rejection_reason"] = out.get("decision_reason") if out.get("decision_state") != "ENTRY_READY" else ""
    return out


@dataclass(frozen=True)
class UnifiedAuthorization:
    authority: str
    strategy: str
    setup_type: str
    symbol: str
    side: str
    event_id: str
    cross_event_id: str = ""
    zone_event_id: str = ""
    liquidity_event_id: str = ""
    setup_event_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def authorize_analysis(row: Mapping[str, Any]) -> tuple[bool, str, Optional[UnifiedAuthorization]]:
    """Validate strategy identity only; existing execution guards remain authoritative."""
    normalized = normalize_analysis(row)
    strategy = normalized.get("strategy")
    if strategy != INSTITUTIONAL_ZONE_GOLDEN_CROSS:
        return False, "ONLY_EMA50_EMA100_INSTITUTIONAL_ZONE_ENTRY_ENABLED", None
    if normalized.get("decision_state") != "ENTRY_READY":
        return False, str(normalized.get("decision_reason") or "setup_not_entry_ready"), None
    event_id = str(normalized.get("event_id") or normalized.get("cross_event_id") or "")
    if not event_id:
        return False, "missing_setup_event_id", None
    auth = UnifiedAuthorization("UNIFIED_ENTRY_AUTHORITY", strategy,
        str(normalized.get("decision_setup_type") or normalized.get("setup_type") or ""),
        str(normalized.get("symbol") or ""), str(normalized.get("side") or ""), event_id,
        str(normalized.get("cross_event_id") or ""), str(normalized.get("zone_event_id") or ""),
        str(normalized.get("liquidity_event_id") or ""), event_id)
    return True, "authorized_existing_execution_path", auth
