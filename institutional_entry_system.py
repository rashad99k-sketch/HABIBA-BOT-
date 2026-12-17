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
GOLDEN_CROSS_MAX_RETEST_TRIGGER_BARS = 3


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
    tsi_signal = tsi.ewm(span=7, adjust=False).mean()
    return {"macd": float(macd.iloc[-1]), "macd_signal": float(signal.iloc[-1]),
            "macd_histogram": float(hist.iloc[-1]),
            "macd_direction": "BULLISH" if macd.iloc[-1] > signal.iloc[-1] else "BEARISH",
            "tsi": float(tsi.iloc[-1]) if _finite(tsi.iloc[-1]) else None,
            "tsi_signal": float(tsi_signal.iloc[-1]) if _finite(tsi_signal.iloc[-1]) else None,
            "tsi_direction": "BULLISH" if tsi.iloc[-1] > tsi_signal.iloc[-1] else "BEARISH"}


def detect_ema50_100_cross(frame: pd.DataFrame, side: str, *, now_ms: Optional[int] = None,
                           timeframe_ms: int = 900_000, max_age_bars: int = 48) -> dict[str, Any]:
    """Detect a fresh EMA50/EMA100 event using closed candles only."""
    direction = str(side or "").upper()
    x = _closed_frame(frame, now_ms, timeframe_ms)
    if direction not in {"BUY", "SELL"} or len(x) < 105:
        return {"status": "WAIT", "reason": "INSUFFICIENT_CLOSED_HISTORY", "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS}
    ema50 = x.close.ewm(span=50, adjust=False, min_periods=50).mean()
    ema100 = x.close.ewm(span=100, adjust=False, min_periods=100).mean()
    scan_start = max(1, len(x) - max(1, int(max_age_bars)) - 1)
    events = []
    for idx in range(scan_start, len(x)):
        prev_gap = float(ema50.iloc[idx - 1] - ema100.iloc[idx - 1])
        gap = float(ema50.iloc[idx] - ema100.iloc[idx])
        if prev_gap <= 0 < gap:
            events.append((idx, "BUY"))
        elif prev_gap >= 0 > gap:
            events.append((idx, "SELL"))
    if not events:
        return {"status": "WAIT", "reason": "NO_FRESH_EMA50_EMA100_CROSS", "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS,
            "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1])}
    cross_idx, latest_direction = events[-1]
    if latest_direction != direction:
        return {"status": "WAIT", "reason": "LATEST_EMA50_EMA100_EVENT_IS_OPPOSITE",
                "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS, "direction": direction,
                "latest_event_direction": latest_direction,
                "latest_event_timestamp": int(x.timestamp.iloc[cross_idx]),
                "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1])}
    ts = int(x.timestamp.iloc[cross_idx])
    event_id = hashlib.sha256(f"{ts}|{direction}|EMA50_100".encode()).hexdigest()[:24]
    return {"status": "CONFIRMED", "reason": "CLOSED_EMA50_EMA100_CROSS", "strategy": INSTITUTIONAL_ZONE_GOLDEN_CROSS,
            "direction": direction, "cross_timestamp": ts, "cross_event_id": event_id,
            "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1]),
            "cross_location_timestamp": ts, "cross_age_bars": len(x) - 1 - cross_idx}


def evaluate_golden_cross_setup(
    frame: pd.DataFrame, side: str, zones: Iterable[Mapping[str, Any]], *,
    now_ms: Optional[int] = None, timeframe_ms: int = 900_000,
) -> dict[str, Any]:
    """Evaluate the complete executable Golden Cross contract.

    The zone score is intentionally delegated to the repository's existing
    ``zone_quality_evaluator``. This function only assembles the cross event,
    exact zone location, closed-candle retest, and momentum evidence.
    """
    direction = str(side or "").upper()
    x = _closed_frame(frame, now_ms, timeframe_ms)
    cross = detect_ema50_100_cross(x, direction, max_age_bars=48)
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
    cross_candle = x.iloc[cross_idx]
    from zone_quality_evaluator import evaluate_zone_quality
    expected_kind = {"BUY": {"DEMAND", "ORDER_BLOCK", "SUPPORT", "BULLISH"},
                     "SELL": {"SUPPLY", "ORDER_BLOCK", "RESISTANCE", "BEARISH"}}.get(direction, set())
    selected = None
    quality = None
    valid_candidates = []
    for raw in zones or ():
        if not isinstance(raw, Mapping):
            continue
        try:
            low, high = float(raw.get("low")), float(raw.get("high"))
        except (TypeError, ValueError):
            continue
        kind = str(raw.get("kind") or raw.get("type") or raw.get("direction") or "").upper()
        if not (0 < low < high and kind in expected_kind):
            continue
        if not (float(cross_candle.low) <= high and float(cross_candle.high) >= low):
            continue
        candidate = dict(raw)
        candidate.setdefault("zone_id", f"zone:{direction}:{int(cross_ts)}:{low:.12g}:{high:.12g}")
        candidate.setdefault("formation_timestamp", candidate.get("available_timestamp", cross_ts))
        candidate.setdefault("fresh", True)
        candidate_quality = evaluate_zone_quality(
            direction, candidate, x.to_dict("records"),
            crossover={"status": "ACCEPT", "timestamp": cross_ts,
                       "cross_event_id": cross["cross_event_id"]},
            as_of_timestamp=int(x.timestamp.iloc[-1]),
        )
        if candidate_quality.get("status") == "VALID" and int(candidate_quality.get("score", 0) or 0) >= 70:
            distance = abs((float(candidate["low"]) + float(candidate["high"])) / 2.0 - float(cross_candle.close))
            valid_candidates.append((int(candidate_quality.get("score", 0) or 0),
                                     bool(candidate.get("fresh", False)), -distance,
                                     candidate, candidate_quality))
    if valid_candidates:
        _, _, _, selected, quality = max(valid_candidates, key=lambda item: item[:3])
    if selected is None:
        base.update({"state": OpportunityState.INVALIDATED.value,
                     "reason": "CROSS_OUTSIDE_STRONG_INSTITUTIONAL_ZONE",
                     "zone_quality": quality})
        return base

    retest = None
    invalidated = False
    for i in range(cross_idx + 1, len(x)):
        candle = x.iloc[i]
        if ((direction == "BUY" and float(candle.close) < float(selected["low"])) or
                (direction == "SELL" and float(candle.close) > float(selected["high"]))):
            invalidated = True
            break
        touched = float(candle.low) <= float(selected["high"]) and float(candle.high) >= float(selected["low"])
        rejected = ((direction == "BUY" and candle.close > candle.open and candle.close > selected["high"]) or
                    (direction == "SELL" and candle.close < candle.open and candle.close < selected["low"]))
        if touched:
            if rejected:
                retest = {"timestamp": int(candle.timestamp), "cross_event_id": cross["cross_event_id"],
                          "zone_id": str(selected["zone_id"]), "confirmed": True}
                break
    if invalidated:
        base.update({"state": OpportunityState.INVALIDATED.value,
                     "reason": "SELECTED_ZONE_INVALIDATED_BEFORE_RETEST",
                     "zone": selected, "zone_quality": quality})
        return base
    if not retest or not retest.get("confirmed"):
        base.update({"state": OpportunityState.WAITING_FOR_RETEST.value,
                     "reason": "RETEST_FAILED_OR_PENDING", "zone": selected,
                     "zone_quality": quality, "retest": retest})
        return base
    quality = evaluate_zone_quality(
        direction, selected, x.to_dict("records"),
        crossover={"status": "ACCEPT", "timestamp": cross_ts,
                   "cross_event_id": cross["cross_event_id"]},
        retest=retest,
        as_of_timestamp=int(x.timestamp.iloc[-1]),
    )
    if quality.get("status") != "VALID" or int(quality.get("score", 0) or 0) < 70:
        base.update({"state": OpportunityState.INVALIDATED.value,
                     "reason": "RETEST_ZONE_QUALITY_INVALIDATED",
                     "zone": selected, "zone_quality": quality, "retest": retest})
        return base
    trigger = retest
    retest_idx = next(i for i, ts in enumerate(x.timestamp) if int(ts) == int(retest["timestamp"]))
    for i in range(retest_idx + 1, min(len(x), retest_idx + 1 + GOLDEN_CROSS_MAX_RETEST_TRIGGER_BARS)):
        candle = x.iloc[i]
        if ((direction == "BUY" and float(candle.close) < float(selected["low"])) or
                (direction == "SELL" and float(candle.close) > float(selected["high"]))):
            base.update({"state": OpportunityState.INVALIDATED.value,
                         "reason": "SELECTED_ZONE_INVALIDATED_BEFORE_TRIGGER",
                         "zone": selected, "zone_quality": quality, "retest": retest})
            return base
        triggered = ((direction == "BUY" and candle.close > selected["high"] and candle.close > candle.open) or
                     (direction == "SELL" and candle.close < selected["low"] and candle.close < candle.open))
        if triggered:
            trigger = {"timestamp": int(candle.timestamp), "cross_event_id": cross["cross_event_id"],
                       "zone_id": str(selected["zone_id"]), "retest_timestamp": int(retest["timestamp"]),
                       "confirmed": True}
            break
    if int(trigger["timestamp"]) != int(retest["timestamp"]) and int(trigger["timestamp"]) - int(retest["timestamp"]) > GOLDEN_CROSS_MAX_RETEST_TRIGGER_BARS * timeframe_ms:
        trigger = None
    if trigger is None:
        base.update({"state": OpportunityState.WAITING_FOR_CONFIRMATION.value,
                     "reason": "RETEST_TRIGGER_WINDOW_EXPIRED", "zone": selected,
                     "zone_quality": quality, "retest": retest})
        return base
    momentum = _momentum(x)
    adx = _adx(x)
    volume_base = float(x.volume.iloc[max(0, len(x) - 21):-1].mean()) if len(x) >= 21 else 0.0
    volume_ratio = float(x.volume.iloc[-1]) / volume_base if volume_base > 0 else 0.0
    expected = "BULLISH" if direction == "BUY" else "BEARISH"
    momentum_ok = ((momentum["macd_direction"] == expected and momentum["tsi_direction"] == expected)
                   and ((direction == "BUY" and momentum["macd_histogram"] > 0 and momentum["macd"] > momentum["macd_signal"] and momentum["tsi"] > momentum["tsi_signal"]) or
                        (direction == "SELL" and momentum["macd_histogram"] < 0 and momentum["macd"] < momentum["macd_signal"] and momentum["tsi"] < momentum["tsi_signal"])))
    confirmations = {"macd": momentum["macd_direction"] == expected and ((direction == "BUY" and momentum["macd"] > momentum["macd_signal"]) or (direction == "SELL" and momentum["macd"] < momentum["macd_signal"])),
                     "tsi": momentum["tsi_direction"] == expected and ((direction == "BUY" and momentum["tsi"] > momentum["tsi_signal"]) or (direction == "SELL" and momentum["tsi"] < momentum["tsi_signal"])),
                     "adx": _finite(adx) and adx >= 18,
                     "volume": volume_ratio >= 1.0,
                     "momentum": momentum_ok}
    if not all(confirmations.values()):
        base.update({"state": OpportunityState.RETEST_CONFIRMED.value,
                     "reason": "MOMENTUM_CONFIRMATION_PENDING", "zone": selected,
                     "zone_quality": quality, "retest": retest,
                     "confirmations": confirmations, "adx": adx, "volume_ratio": volume_ratio})
        return base
    event_id = hashlib.sha256(f"{cross['cross_event_id']}|{selected['zone_id']}|{retest['timestamp']}|{trigger['timestamp']}".encode()).hexdigest()[:24]
    return {**base, "state": OpportunityState.ENTRY_READY.value, "reason": "GOLDEN_CROSS_ENTRY_READY",
            "zone": selected, "zone_quality": quality, "retest": retest,
            "trigger": trigger, "trigger_timestamp": int(trigger["timestamp"]),
            "confirmations": confirmations, "adx": adx, "volume_ratio": volume_ratio,
            "event_id": event_id, "zone_event_id": str(selected["zone_id"])}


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
    out["strategy_count"] = 2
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
    if strategy not in {INSTITUTIONAL_ZONE_GOLDEN_CROSS, INSTITUTIONAL_PRICE_ACTION}:
        return False, "unsupported_entry_strategy", None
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
