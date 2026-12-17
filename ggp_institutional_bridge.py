"""GGP integration bridge for RORO institutional market analysis.

This layer is deliberately execution-free. It consumes GGP discovery sources,
performs closed-candle institutional analysis, and returns evidence to GGP's
existing single order-entry function.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, List, Tuple
import math
import time

import numpy as np
import pandas as pd

from roro_institutional import (
    ReversalEngine, ContinuationEngine, UnifiedEntryAuthority, DecisionState,
    StructuralStopLossEngine, InstitutionalDecision,
)
from early_cross_authority import evaluate_early_institutional_cross
from institutional_zone_retest_gate import evaluate_institutional_zone_retest
from opposing_zone_entry_guard import evaluate_opposing_zone_guard, apply_opposing_zone_wait, build_location_context
import hashlib
from roro_opportunity_pipeline import validate_closed_frame, classify_regime, confirmed_swings
from roro_confluence import classify_liquidity, find_causal_order_block, LiquidityEvent
from ggp_market_intelligence import (build_intelligence_decision, classify_price_pattern,
                                     build_support_resistance_zones, validate_order_block_zone)
from zone_quality_evaluator import (apply_crossover_quality_gate, evaluate_zone_quality,
                                     evaluate_watchlist_zone_quality)
from institutional_entry_system import (normalize_analysis, evaluate_golden_cross_setup,
                                        evaluate_momentum_quality)
from entry_readiness_diagnostics import evaluate_entry_readiness


REVERSAL = ReversalEngine()
CONTINUATION = ContinuationEngine()
AUTHORITY = UnifiedEntryAuthority()

TIMEFRAME_SECONDS = 900


def canonical_symbol(symbol: Any) -> str:
    """Return a stable base-quote key; keep the exchange symbol separately."""
    s = str(symbol or "").strip().upper().replace(" ", "")
    if not s:
        return ""
    s = s.split(":", 1)[0].replace("-PERP", "").replace("_PERP", "")
    s = s.replace("/", "").replace("-", "")
    if s.endswith("USDT"):
        s = s[:-4]
    return s


def exchange_symbol(symbol: Any) -> str:
    """Normalize a USDT perpetual to CCXT's unified `BASE/USDT:USDT` format."""
    raw = str(symbol or "").strip().upper().replace(" ", "")
    if not raw:
        return ""
    if "/" in raw:
        base, quote_part = raw.split("/", 1)
        quote = quote_part.split(":", 1)[0]
        suffix = quote_part.split(":", 1)[1] if ":" in quote_part else None
        if suffix:
            return f"{base}/{quote}:{suffix}"
        return f"{base}/{quote}:USDT" if quote == "USDT" else f"{base}/{quote}"
    raw = raw.replace("-PERP", "").replace("_PERP", "")
    if raw.endswith(":USDT"):
        raw = raw[:-5]
    if raw.endswith("USDT"):
        base = raw[:-4]
    else:
        base = raw
    return f"{base}/USDT:USDT" if base else ""



def _select_best_waiting_decision(decisions):
    """Select the most advanced live strategy state without coupling strategy gates.

    ENTRY_READY decisions are selected only after UnifiedEntryAuthority has
    validated the candidate set. This helper is for the no-ready case only:
    it prevents a pending Golden Cross from masking a more informative
    Reversal or Continuation state in the Watchlist.
    """
    rows = [item for item in decisions if item is not None]
    ready = [item for item in rows if item.state == DecisionState.ENTRY_READY.value]
    if ready:
        return max(ready, key=lambda item: float(item.score or 0))
    waiting = [
        item for item in rows
        if item.state in {
            DecisionState.WAITING_FOR_CONFIRMATION.value,
            DecisionState.WAITING_FOR_RETEST.value,
            DecisionState.NO_CHASE.value,
        }
    ]
    if not waiting:
        return max(rows, key=lambda item: float(item.score or 0)) if rows else None
    state_priority = {
        DecisionState.WAITING_FOR_CONFIRMATION.value: 3,
        DecisionState.WAITING_FOR_RETEST.value: 2,
        DecisionState.NO_CHASE.value: 1,
    }
    return max(
        waiting,
        key=lambda item: (
            state_priority.get(item.state, 0),
            float(item.score or 0),
            bool(item.event_id),
        ),
    )


def _frame(df: Any) -> pd.DataFrame:
    if not isinstance(df, pd.DataFrame):
        return pd.DataFrame()
    x = df.copy()
    if "timestamp" not in x.columns:
        return pd.DataFrame()
    required = ["timestamp", "open", "high", "low", "close", "volume"]
    if not all(c in x.columns for c in required):
        return pd.DataFrame()
    for col in required:
        x[col] = pd.to_numeric(x[col], errors="coerce")
    return x[required].dropna().sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)


def _atr(df: pd.DataFrame, period: int = 14) -> float:
    if len(df) < period + 1:
        return float("nan")
    prev = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - prev).abs(), (df.low - prev).abs()], axis=1).max(axis=1)
    value = tr.rolling(period, min_periods=period).mean().iloc[-1]
    return float(value) if pd.notna(value) and np.isfinite(value) and value > 0 else float("nan")


def _adx(df: pd.DataFrame, period: int = 14) -> float:
    """Standard Wilder ADX with SMA-seeded Wilder smoothing; NaN means insufficient evidence."""
    if (
        not isinstance(df, pd.DataFrame)
        or not isinstance(period, int) or period < 2
        or len(df) < period * 2 + 1
        or not {"high", "low", "close"}.issubset(df.columns)
    ):
        return float("nan")
    high = pd.to_numeric(df["high"], errors="coerce").to_numpy(dtype=float)
    low = pd.to_numeric(df["low"], errors="coerce").to_numpy(dtype=float)
    close = pd.to_numeric(df["close"], errors="coerce").to_numpy(dtype=float)
    if not (np.isfinite(high).all() and np.isfinite(low).all() and np.isfinite(close).all()):
        return float("nan")
    if np.any(high < low) or np.any(close > high) or np.any(close < low):
        return float("nan")

    up = np.diff(high, prepend=np.nan)
    down = -np.diff(low, prepend=np.nan)
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    previous_close = np.roll(close, 1)
    previous_close[0] = np.nan
    tr = np.nanmax(np.column_stack((
        high - low,
        np.abs(high - previous_close),
        np.abs(low - previous_close),
    )), axis=1)

    def _wilder_rma(values: np.ndarray) -> np.ndarray:
        out = np.full(len(values), np.nan, dtype=float)
        finite = np.isfinite(values)
        starts = np.flatnonzero(finite)
        if len(starts) < period:
            return out
        seed_start = None
        for candidate in starts:
            if candidate + period <= len(values) and finite[candidate:candidate + period].all():
                seed_start = int(candidate)
                break
        if seed_start is None:
            return out
        seed_index = seed_start + period - 1
        out[seed_index] = float(np.mean(values[seed_start:seed_index + 1]))
        for idx in range(seed_index + 1, len(values)):
            if not np.isfinite(values[idx]):
                return out
            out[idx] = (out[idx - 1] * (period - 1) + values[idx]) / period
        return out

    atr = _wilder_rma(tr)
    plus_smoothed = _wilder_rma(plus_dm)
    minus_smoothed = _wilder_rma(minus_dm)
    plus_di = np.divide(100.0 * plus_smoothed, atr, out=np.full(len(atr), np.nan), where=atr > 0)
    minus_di = np.divide(100.0 * minus_smoothed, atr, out=np.full(len(atr), np.nan), where=atr > 0)
    denominator = plus_di + minus_di
    dx = np.divide(
        100.0 * np.abs(plus_di - minus_di),
        denominator,
        out=np.full(len(denominator), np.nan),
        where=denominator > 0,
    )
    adx = _wilder_rma(dx)
    value = adx[-1] if len(adx) else np.nan
    return float(value) if np.isfinite(value) else float("nan")


def build_liquidity_pools(df: pd.DataFrame) -> Dict[str, List[float]]:
    """Build prior-known swing and clustered equal-high/low liquidity pools."""
    if not isinstance(df, pd.DataFrame) or len(df) < 12:
        return {"high_pools": [], "low_pools": []}
    highs, lows = confirmed_swings(df, left_right=2)
    atr = _atr(df)
    tolerance = max(atr * 0.12, float(df.close.iloc[-1]) * 0.00015) if np.isfinite(atr) else float(df.close.iloc[-1]) * 0.0003

    def cluster(values: List[float]) -> List[float]:
        if not values:
            return []
        groups: List[List[float]] = []
        for value in sorted(float(v) for _, v in values):
            placed = False
            for group in groups:
                if abs(value - float(np.mean(group))) <= tolerance:
                    group.append(value); placed = True; break
            if not placed:
                groups.append([value])
        # Keep both equal-level pools (2+ touches) and the most recent confirmed swings.
        clustered = [float(np.mean(g)) for g in groups if len(g) >= 2]
        recent = [float(v) for _, v in values[-4:]]
        out = []
        for v in clustered + recent:
            if not any(abs(v - old) <= tolerance * 0.5 for old in out):
                out.append(v)
        return out[-8:]

    return {"high_pools": cluster(highs), "low_pools": cluster(lows)}


def detect_fvg(df: pd.DataFrame, side: Optional[str] = None, atr: Optional[float] = None) -> Optional[Dict[str, Any]]:
    # Classic three-candle FVG; calculate deepest cumulative fill after formation.
    if not isinstance(df, pd.DataFrame) or len(df) < 3:
        return None
    a = float(atr) if atr is not None and np.isfinite(atr) and float(atr) > 0 else _atr(df)
    requested = str(side).upper() if side else None
    found = []
    for i in range(2, len(df)):
        first, middle, third = df.iloc[i-2], df.iloc[i-1], df.iloc[i]
        mid_body = abs(float(middle.close) - float(middle.open))
        if float(first.high) < float(third.low) and float(middle.close) > float(middle.open):
            lower, upper, direction = float(first.high), float(third.low), "BULLISH"
        elif float(first.low) > float(third.high) and float(middle.close) < float(middle.open):
            lower, upper, direction = float(third.high), float(first.low), "BEARISH"
        else:
            continue
        if requested in ("BUY", "SELL") and direction != ("BULLISH" if requested == "BUY" else "BEARISH"):
            continue
        size = upper - lower
        size_atr = size / a if np.isfinite(a) and a > 0 else None
        if size <= 0 or (size_atr is not None and size_atr < 0.08):
            continue
        after = df.iloc[i+1:]
        if direction == "BULLISH":
            deepest = float(after.low.min()) if not after.empty else upper
            penetration = max(0.0, min(size, upper - deepest))
            invalid = bool(not after.empty and (after.close < lower).any())
            touched_mask = after.low < upper if not after.empty else pd.Series(dtype=bool)
        else:
            deepest = float(after.high.max()) if not after.empty else lower
            penetration = max(0.0, min(size, deepest - lower))
            invalid = bool(not after.empty and (after.close > upper).any())
            touched_mask = after.high > lower if not after.empty else pd.Series(dtype=bool)
        fill_pct = max(0.0, min(100.0, penetration / size * 100.0))
        status = "INVALIDATED" if invalid else "FULLY_FILLED" if fill_pct >= 99.9 else "PARTIALLY_FILLED" if fill_pct > 0 else "UNFILLED"
        last_touch_ts = None
        if not after.empty and bool(touched_mask.any()):
            last_touch_ts = int(after.loc[touched_mask].timestamp.iloc[-1])
        quality = min(100.0, max(0.0, (float(size_atr or 0) * 35.0) + (mid_body / a * 20.0 if np.isfinite(a) and a > 0 else 0.0)))
        found.append({
            "direction": direction, "lower": lower, "upper": upper,
            "midpoint": (lower + upper) / 2.0, "size": size,
            "size_atr": round(float(size_atr), 3) if size_atr is not None else None,
            "timestamp": int(third.timestamp), "fill_pct": round(fill_pct, 1),
            "status": status, "mid_body": mid_body,
            "last_touch_timestamp": last_touch_ts,
            "quality_score": round(quality, 1),
            "bars_since_formation": int(len(df) - 1 - i),
        })
    valid = [z for z in found if z["status"] != "INVALIDATED"]
    return valid[-1] if valid else (found[-1] if found else None)


def detect_structure(df: pd.DataFrame) -> Dict[str, Any]:
    highs, lows = confirmed_swings(df, left_right=2)
    result = {
        "direction": "UNKNOWN", "pattern": "UNKNOWN", "bos": None,
        "choch": None, "mss": None, "swing_high": None, "swing_low": None,
        "confirmed": False,
    }
    if len(highs) < 2 or len(lows) < 2:
        return result
    h1, h2 = highs[-2][1], highs[-1][1]
    l1, l2 = lows[-2][1], lows[-1][1]
    bull = h2 > h1 and l2 > l1
    bear = h2 < h1 and l2 < l1
    pattern = "HH_HL" if bull else "LH_LL" if bear else "MIXED_SWINGS"
    close = float(df.close.iloc[-1])
    prior_high = float(highs[-1][1])
    prior_low = float(lows[-1][1])
    bos = "BULLISH_BOS" if close > prior_high else "BEARISH_BOS" if close < prior_low else None
    direction = "BULLISH" if bull else "BEARISH" if bear else "TRANSITION"
    # CHoCH is the close through the protected opposite swing against the prior swing sequence.
    choch = "BULLISH_CHOCH" if bear and close > prior_high else "BEARISH_CHOCH" if bull and close < prior_low else None
    result.update({"direction": direction, "pattern": pattern, "bos": bos, "choch": choch,
                   "mss": choch, "swing_high": prior_high, "swing_low": prior_low,
                   "confirmed": True})
    return result


def _decision_priority(result: Dict[str, Any]) -> Tuple[int, float, float]:
    state = str(result.get("decision_state", "UNKNOWN"))
    priority = {
        DecisionState.ENTRY_READY.value: 7,
        DecisionState.WAITING_FOR_CONFIRMATION.value: 6,
        DecisionState.WAITING_FOR_RETEST.value: 5,
        DecisionState.NO_CHASE.value: 4,
        DecisionState.SHADOW_ONLY.value: 3,
        DecisionState.REJECTED.value: 2,
        DecisionState.INVALIDATED.value: 1,
        DecisionState.EXPIRED.value: 0,
    }.get(state, 0)
    try:
        score = float(result.get("score", 0) or 0)
    except (TypeError, ValueError):
        score = 0.0
    try:
        zone_score = float((result.get("golden_zone") or {}).get("score", 0) or 0)
    except (TypeError, ValueError):
        zone_score = 0.0
    return priority, score, zone_score

def _normalize_text_items(value: Any) -> List[str]:
    """Flatten tuple/list evidence and coerce every leaf to text at the API boundary."""
    normalized: List[str] = []
    pending = list(value) if isinstance(value, (list, tuple, set)) else ([] if value is None else [value])
    while pending:
        item = pending.pop(0)
        if isinstance(item, (list, tuple, set)):
            pending[0:0] = list(item)
        elif item is not None:
            text = str(item).strip()
            if text:
                normalized.append(text)
    return normalized


def _decision_result(decision) -> Dict[str, Any]:
    data = decision.to_dict()
    # Evidence originates as immutable tuples in the strategy engines. Flatten nested
    # containers so downstream dashboard/log/entry consumers only receive strings.
    data["evidence"] = _normalize_text_items(data.get("evidence"))
    data["rejection_reasons"] = _normalize_text_items(data.get("rejection_reasons"))
    return data


def merge_candidates(memory: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Merge all candidate feeds without losing valid CCXT symbols or direction."""
    merged: Dict[str, Dict[str, Any]] = {}
    sources = (
        ("professional_scan_candidates", memory.get("professional_scan_candidates", []), None),
        ("strategy_proximity_candidates", memory.get("strategy_proximity_candidates", []), None),
        ("rf_watchlist", memory.get("rf_watchlist", []), None),
        ("scanner_v2_buy", memory.get("scanner_v2_buy", []), "BUY"),
        ("scanner_v2_sell", memory.get("scanner_v2_sell", []), "SELL"),
        ("radar_watchlist", memory.get("radar_watchlist", []), None),
        ("radar_top5", memory.get("radar_top5", []), None),
        ("top_candidates", memory.get("top_candidates", []), None),
        ("candidates", memory.get("candidates", []), None),
        ("roro_watchlist", memory.get("roro_watchlist", {}), None),
        ("unified_watchlist_active", [
            item for item in memory.get("watchlist", {}).values()
            if isinstance(item, dict) and item.get("decision_state") in {
                DecisionState.ENTRY_READY.value,
                DecisionState.WAITING_FOR_RETEST.value,
                DecisionState.WAITING_FOR_CONFIRMATION.value,
                "NO_CHASE",
            }
        ], None),
    )
    for source, values, implied_side in sources:
        values = list(values.values()) if isinstance(values, dict) else list(values or [])
        for item in values:
            if not isinstance(item, dict) or not item.get("symbol"):
                continue
            original = str(item["symbol"]).strip()
            key = canonical_symbol(original)
            exchange = exchange_symbol(original)
            if not key or not exchange:
                continue
            entry = merged.setdefault(key, {
                "symbol": key, "exchange_symbol": exchange,
                "sources": [], "sides": set(), "score": 0.0,
            })
            if source not in entry["sources"]:
                entry["sources"].append(source)
            side = str(item.get("side") or item.get("rf_signal") or "").upper()
            if side not in {"BUY", "SELL"}:
                side = str(item.get("side_hint") or implied_side or "").upper()
            if side in {"BUY", "SELL"}:
                entry["sides"].add(side)
            try:
                entry["score"] = max(float(entry["score"]), float(item.get("score", 0) or 0))
            except (TypeError, ValueError):
                pass
            # Prefer a slash-qualified exchange symbol over a stripped or ambiguous form.
            if "/" in original:
                entry["exchange_symbol"] = exchange
            for k, v in item.items():
                if k in {"symbol", "side", "rf_signal", "score"}:
                    continue
                if k not in entry or entry[k] in (None, "", "UNKNOWN"):
                    entry[k] = v
    for entry in merged.values():
        entry["sides"] = sorted(entry["sides"])
        entry["source"] = ",".join(entry["sources"])
    return merged


def _sniper_evidence_matches_side(side: str, liquidity_event: str,
                                    liquidity_direction: str, market_structure_shift: Any,
                                    causal_zone_valid: bool) -> bool:
    """Require the sweep and reversal MSS to agree with the proposed trade side."""
    direction = str(side or "").upper()
    expected = "BULLISH" if direction == "BUY" else "BEARISH" if direction == "SELL" else ""
    expected_mss = f"{expected}_CHOCH" if expected else ""
    return bool(
        expected
        and str(liquidity_event or "").upper() in {"SWEEP", "GRAB"}
        and str(liquidity_direction or "").upper() == expected
        and str(market_structure_shift or "").upper() == expected_mss
        and causal_zone_valid
    )


def _build_context(df: pd.DataFrame, side: str) -> Dict[str, Any]:
    atr = _atr(df)
    price = float(df.close.iloc[-1])
    regime = classify_regime(df, atr=atr if np.isfinite(atr) else None)
    structure = detect_structure(df)
    try:
        liquidity = classify_liquidity(df, atr, build_liquidity_pools) if np.isfinite(atr) else LiquidityEvent()
    except Exception as exc:
        liquidity = LiquidityEvent(reasons=[f"liquidity_analysis_error:{type(exc).__name__}"])
    try:
        ob = find_causal_order_block(df, side, price, atr) if np.isfinite(atr) else None
    except Exception:
        ob = None
    if isinstance(ob, dict):
        ob_validation = validate_order_block_zone(
            side=side, zone=ob, candles=df.to_dict("records"), atr=atr,
            min_strength=5.0, max_distance_atr=1.5,
        )
        ob["validation"] = ob_validation
        ob["status"] = ob_validation.get("status", "UNKNOWN")
        ob["fill_pct"] = ob_validation.get("fill_pct", 0.0)
        ob["valid"] = bool(ob_validation.get("valid"))
        if not ob["valid"]:
            ob = None
    try:
        support_resistance = build_support_resistance_zones(
            df.to_dict("records"), price=price, atr=atr, lookback=120,
            pivot_span=2, cluster_atr=0.22, min_touches=2, max_zones=6,
        ) if np.isfinite(atr) else {"status": "UNKNOWN", "supports": [], "resistances": []}
    except Exception as exc:
        support_resistance = {"status": "UNKNOWN", "supports": [], "resistances": [],
                              "reason": f"zone_analysis_error:{type(exc).__name__}"}
    fvg = detect_fvg(df, side=side, atr=atr if np.isfinite(atr) else None)
    volume_base = float(df.volume.iloc[-21:-1].mean()) if len(df) >= 21 else 0.0
    volume_ratio = float(df.volume.iloc[-1]) / volume_base if volume_base > 0 else None
    value_zone = "UNKNOWN"
    try:
        from roro_opportunity_pipeline import classify_golden_zone as _classify_value_zone
        value_zone = _classify_value_zone(df, atr).name
    except Exception:
        pass
    expected = "BULLISH" if side == "BUY" else "BEARISH"
    ob_valid = False
    if isinstance(ob, dict):
        try:
            ob_strength = float(ob.get("strength", 0) if ob.get("strength") is not None else 0)
            ob_distance = float(ob.get("distance_atr", 999) if ob.get("distance_atr") is not None else 999)
            ob_valid = (np.isfinite(ob_strength) and np.isfinite(ob_distance)
                        and ob_strength >= 5 and ob_distance <= 1.5)
        except (TypeError, ValueError):
            ob_valid = False
    fvg_valid = bool(isinstance(fvg, dict) and fvg.get("direction") == expected
                     and fvg.get("status") in ("UNFILLED", "PARTIALLY_FILLED"))
    ob_fvg_overlap = False
    if ob_valid and fvg_valid:
        ob_fvg_overlap = max(float(ob["low"]), float(fvg["lower"])) <= min(float(ob["high"]), float(fvg["upper"])) + 0.15 * atr
    sr = support_resistance if isinstance(support_resistance, dict) else {}
    sr_candidates = sr.get("supports" if side == "BUY" else "resistances", [])
    sr_aligned_zone = next((z for z in sr_candidates
                            if isinstance(z, dict) and z.get("status") in {"CONFIRMED", "FLIPPED_CONFIRMED", "FAILED_BREAKOUT_CONFIRMED"}
                            and float(z.get("distance_atr", 999) if z.get("distance_atr") is not None else 999) <= 1.5
                            and float(z.get("strength", 0) or 0) >= 5.0), None)
    sr_aligned = sr_aligned_zone is not None
    liq_event, liq_direction, liq_level = getattr(liquidity, "event", "UNKNOWN"), getattr(liquidity, "direction", "UNKNOWN"), getattr(liquidity, "level", None)
    liq_near = bool(liq_direction == expected and liq_event in ("SWEEP", "GRAB", "RUN") and liq_level is not None
                     and np.isfinite(atr) and atr > 0 and abs(price - float(liq_level)) <= 1.5 * atr)
    value_aligned = (side == "BUY" and value_zone == "DISCOUNT") or (side == "SELL" and value_zone == "PREMIUM")
    ref_count = int(ob_valid) + int(fvg_valid) + int(liq_near) + int(value_aligned) + int(sr_aligned)
    golden_score = min(100, int(ob_valid) * 25 + int(fvg_valid) * 20 + int(ob_fvg_overlap) * 15 + int(liq_near) * 15 + int(value_aligned) * 10 + int(sr_aligned) * 15)
    if ob_fvg_overlap or (ref_count >= 3 and (ob_valid or fvg_valid)):
        golden_state = "GOLDEN_CONFLUENCE"
    elif (ob_valid or fvg_valid) and value_aligned:
        golden_state = "VALUE_ZONE_CONFLUENCE"
    elif ob_valid or fvg_valid:
        golden_state = "SINGLE_INSTITUTIONAL_ZONE"
    elif value_aligned:
        golden_state = "DISCOUNT" if side == "BUY" else "PREMIUM"
    else:
        golden_state = "NO_GOLDEN_ZONE"
    golden = {
        "state": golden_state, "direction": expected, "value_zone": value_zone,
        "ob_valid": ob_valid, "fvg_valid": fvg_valid, "ob_fvg_overlap": ob_fvg_overlap,
        "support_resistance_aligned": sr_aligned, "aligned_sr_zone": sr_aligned_zone,
        "liquidity_aligned_near": liq_near, "aligned_reference_count": ref_count,
        "score": golden_score,
        "source_definition": "OB/FVG/value/liquidity confluence; not a Fibonacci 61.8% claim",
    }
    return {
        "atr": atr, "price": price, "regime": regime, "structure": structure,
        "liquidity": liquidity, "order_block": ob, "fvg": fvg,
        "support_resistance": support_resistance, "support_resistance_aligned": sr_aligned,
        "volume_ratio": volume_ratio,
        "volume_confirmed": bool(volume_ratio is not None and volume_ratio >= 1.1),
        "golden_zone": golden,
        # Strict entry policy: engines must retest a fresh, nearby institutional zone.
        # This metadata stays internal and does not alter Telegram/dashboard/API schemas.
        "location_first_required": True,
        "reference_price": price,
        "latest_timestamp": int(df.timestamp.iloc[-1]),
        "timeframe_ms": int(TIMEFRAME_SECONDS * 1000),
        "max_location_distance_atr": 1.5,
    }


def _fvg_matches_side(fvg: Any, side: str) -> bool:
    """Fail-closed FVG direction gate used by the institutional analyzer."""
    direction = str(side or "").upper()
    expected_direction = "BULLISH" if direction == "BUY" else "BEARISH" if direction == "SELL" else ""
    return bool(
        expected_direction
        and isinstance(fvg, dict)
        and str(fvg.get("direction") or "").upper() == expected_direction
        and str(fvg.get("status") or "").upper() in {"UNFILLED", "PARTIALLY_FILLED"}
    )


def _golden_cross_zone_candidates(context: Dict[str, Any], side: str) -> List[Dict[str, Any]]:
    """Collect every existing directional institutional zone for cross comparison.

    The canonical order-block detector may expose one primary block, while
    upstream scanners/enrichers can provide candidate lists. Preserve all
    candidates, normalize their bounds and deduplicate by identity/bounds.
    """
    direction = str(side or "").upper()
    candidates: List[Dict[str, Any]] = []
    ob_keys = ("order_block", "order_blocks", "institutional_zones",
               "institutional_zone_candidates", "zone_candidates",
               "demand_zones" if direction == "BUY" else "supply_zones")
    for key in ob_keys:
        value = context.get(key)
        values = value if isinstance(value, list) else [value]
        for raw in values:
            if not isinstance(raw, dict):
                continue
            zone = dict(raw)
            kind = str(zone.get("kind") or zone.get("type") or "").upper()
            if key in {"order_block", "order_blocks"}:
                kind = "ORDER_BLOCK"
            elif key in {"demand_zones", "supply_zones"}:
                kind = "DEMAND" if direction == "BUY" else "SUPPLY"
            elif not kind and key.startswith("institutional"):
                kind = "ORDER_BLOCK"
            zone["kind"] = kind
            zone["available_timestamp"] = zone.get(
                "available_timestamp", zone.get("impulse_timestamp", zone.get("confirmed_at_timestamp", zone.get("timestamp")))
            )
            candidates.append(zone)
    # Generic support/resistance levels are contextual guards, not institutional zones.
    # Only feed zones whose source already identifies them as OB / demand / supply.
    unique: Dict[tuple, Dict[str, Any]] = {}
    for zone in candidates:
        try:
            low, high = float(zone.get("low")), float(zone.get("high"))
        except (TypeError, ValueError):
            continue
        if not (0 < low < high):
            continue
        kind = str(zone.get("kind") or "").upper()
        if kind not in {"ORDER_BLOCK", "DEMAND", "SUPPLY", "BULLISH", "BEARISH"}:
            continue
        key = (str(zone.get("zone_id") or zone.get("id") or ""), round(low, 12), round(high, 12), kind)
        unique[key] = zone
    return list(unique.values())



def _safe_float(value: Any) -> Optional[float]:
    try:
        number = float(value)
        return number if np.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def classify_watchlist_opportunity(
    zone: Dict[str, Any],
    entry_state: Any = None,
    entry_side: Any = None,
) -> str:
    """Label an assessed zone for monitoring; never authorizes an entry."""
    if not isinstance(zone, dict):
        return "NO TRADE"
    lifecycle = str(zone.get("invalidation_status") or zone.get("status") or "").upper()
    if lifecycle in {"INVALIDATED", "EXPIRED", "CONSUMED", "CONSUMED_OR_DAMAGED"} or zone.get("invalidated") is True:
        return "INVALIDATED"
    side = str(zone.get("side") or "").upper()
    if (
        str(entry_state or "").upper() == DecisionState.ENTRY_READY.value
        and zone.get("entry_authorized") is True
        and side in {"BUY", "SELL"}
        and str(entry_side or "").upper() == side
    ):
        return "ENTRY READY"
    score = _safe_float(zone.get("quality_score"))
    retest = str(zone.get("retest_status") or "").upper()
    if score is not None and score >= 70 and retest == "STRONG":
        return "STRONG WATCH"
    if score is not None and score >= 55:
        return "WAIT FOR RETEST"
    return "NO TRADE"


def _watchlist_zone_assessments(context: Dict[str, Any], side: str,
                                closed: pd.DataFrame) -> List[Dict[str, Any]]:
    """Score visible directional OB/structure zones for Watchlist only."""
    direction = str(side or "").upper()
    if direction not in {"BUY", "SELL"} or not isinstance(closed, pd.DataFrame) or closed.empty:
        return []
    expected = "BULLISH" if direction == "BUY" else "BEARISH"
    rows = closed.to_dict("records")
    price = float(context.get("price") or 0.0)
    try:
        atr = float(context.get("atr"))
    except (TypeError, ValueError):
        atr = float("nan")
    if not np.isfinite(atr) or atr <= 0 or price <= 0:
        return []

    # Evidence is credited only when its source is tied to this zone's
    # formation/impulse event. Market-wide labels are context, not zone proof.
    expected_structure = "BULLISH" if direction == "BUY" else "BEARISH"
    liquidity = context.get("liquidity")
    liq_event = str(getattr(liquidity, "event", "UNKNOWN") or "UNKNOWN").upper()
    liq_direction = str(getattr(liquidity, "direction", "UNKNOWN") or "UNKNOWN").upper()
    liq_level = _safe_float(getattr(liquidity, "level", None))
    liq_timestamp = _safe_float(getattr(liquidity, "candle_timestamp", None))
    fvg = context.get("fvg") if isinstance(context.get("fvg"), dict) else {}
    candidates: List[tuple] = []
    ob = context.get("order_block")
    if isinstance(ob, dict):
        ob_direction = str(
            ob.get("side") or ob.get("direction") or ob.get("zone_definition") or ""
        ).upper()
        direction_conflict = (
            ("BULLISH" in ob_direction and direction != "BUY")
            or ("BEARISH" in ob_direction and direction != "SELL")
        )
        if not direction_conflict:
            candidates.append(("ORDER_BLOCK", dict(ob), 10.0))
    sr = context.get("support_resistance") if isinstance(context.get("support_resistance"), dict) else {}
    sr_key = "supports" if direction == "BUY" else "resistances"
    sr_kind = "SUPPORT" if direction == "BUY" else "RESISTANCE"
    for zone in sr.get(sr_key, []) or []:
        if isinstance(zone, dict):
            candidates.append((sr_kind, dict(zone), 100.0))

    output: List[Dict[str, Any]] = []
    seen = set()
    for source_type, raw, strength_scale in candidates:
        try:
            low, high = float(raw.get("low")), float(raw.get("high"))
        except (TypeError, ValueError):
            continue
        if not (0 < low < high):
            continue
        zone_id = str(raw.get("zone_id") or raw.get("id") or
                      f"{source_type}:{direction}:{low:.12g}:{high:.12g}")
        identity = (zone_id, round(low, 12), round(high, 12), direction)
        if identity in seen:
            continue
        seen.add(identity)

        formation = next((raw.get(k) for k in (
            "formation_timestamp", "timestamp", "confirmed_at_timestamp",
            "last_pivot_timestamp", "available_timestamp"
        ) if raw.get(k) is not None), None)
        try:
            formation = float(formation) if formation is not None else None
        except (TypeError, ValueError):
            formation = None
        # Count distinct touch episodes, not every adjacent candle that remains
        # inside the zone. For OBs, the impulse candle establishes the block;
        # only subsequent interactions consume its freshness.
        touch_start = raw.get("impulse_timestamp") if source_type == "ORDER_BLOCK" else formation
        try:
            touch_start = float(touch_start) if touch_start is not None else formation
        except (TypeError, ValueError):
            touch_start = formation
        post_rows = [r for r in rows if touch_start is not None and float(r["timestamp"]) > touch_start]
        test_count = None
        if touch_start is not None:
            test_count = 0
            was_intersecting = False
            for candle in post_rows:
                intersects = float(candle["low"]) <= high and float(candle["high"]) >= low
                if intersects and not was_intersecting:
                    test_count += 1
                was_intersecting = intersects
        raw["zone_id"] = zone_id
        raw["formation_timestamp"] = formation
        raw["test_count"] = test_count
        raw["fresh"] = bool(test_count <= 1) if test_count is not None else None
        # Event anchor: the impulse confirms an OB; structural zones use their
        # own confirmation timestamp. Never borrow the latest market-wide event.
        anchor_ts = _safe_float(
            raw.get("impulse_timestamp") if source_type == "ORDER_BLOCK"
            else formation
        )
        event_window_ms = 3 * TIMEFRAME_SECONDS * 1000

        structure_ts = _safe_float(
            raw.get("bos_timestamp") or raw.get("choch_timestamp")
            or raw.get("structure_event_timestamp")
        )
        structure_direction = str(
            raw.get("bos_direction") or raw.get("choch_direction")
            or raw.get("structure_direction") or ""
        ).upper()
        explicit_structure_known = any(raw.get(key) is not None for key in (
            "bos_confirmed", "choch_confirmed", "bos_timestamp",
            "choch_timestamp", "structure_event_timestamp",
        ))
        structure_ok = bool(
            raw.get("bos_confirmed") is True or raw.get("choch_confirmed") is True
        ) and structure_direction == expected and anchor_ts is not None \
          and structure_ts is not None and abs(structure_ts - anchor_ts) <= event_window_ms

        # If the source does not carry an event ID, independently confirm a
        # directional structure break from closed candles immediately around
        # this zone's own formation/impulse. Never borrow the market-wide label.
        computed_structure_known = False
        computed_structure_ok = False
        computed_structure_ts = None
        if anchor_ts is not None:
            anchor_index = next(
                (index for index, candle in enumerate(rows)
                 if float(candle["timestamp"]) >= anchor_ts),
                None,
            )
            if anchor_index is not None:
                for index in range(anchor_index, min(len(rows), anchor_index + 4)):
                    prior = rows[max(0, index - 20):index]
                    if len(prior) < 5:
                        continue
                    computed_structure_known = True
                    candle = rows[index]
                    body = float(candle["close"]) - float(candle["open"])
                    prior_high = max(float(item["high"]) for item in prior)
                    prior_low = min(float(item["low"]) for item in prior)
                    if (
                        direction == "BUY" and body >= 0.25 * atr
                        and float(candle["close"]) > prior_high
                    ) or (
                        direction == "SELL" and body <= -0.25 * atr
                        and float(candle["close"]) < prior_low
                    ):
                        computed_structure_ok = True
                        computed_structure_ts = float(candle["timestamp"])
                        break
        if not structure_ok and computed_structure_ok:
            structure_ok = True
            structure_ts = computed_structure_ts
            structure_direction = expected
        structure_known = explicit_structure_known or computed_structure_known

        sweep_ok = bool(
            liq_event in {"SWEEP", "GRAB"} and liq_direction == expected
            and anchor_ts is not None and liq_timestamp is not None
            and abs(liq_timestamp - anchor_ts) <= event_window_ms
            and liq_level is not None
            and max(low - liq_level, 0.0, liq_level - high) <= 1.5 * atr
        )

        fvg_direction = str(fvg.get("direction") or "").upper()
        fvg_status = str(fvg.get("status") or "").upper()
        fvg_ts = _safe_float(fvg.get("timestamp"))
        try:
            fvg_low, fvg_high = float(fvg.get("lower")), float(fvg.get("upper"))
        except (TypeError, ValueError):
            fvg_low = fvg_high = float("nan")
        fvg_gap = (
            max(low - fvg_high, 0.0, fvg_low - high)
            if np.isfinite(fvg_low) and np.isfinite(fvg_high) and fvg_low < fvg_high
            else float("inf")
        )
        fvg_ok = bool(
            fvg_direction == expected and fvg_status in {"UNFILLED", "PARTIALLY_FILLED"}
            and anchor_ts is not None and fvg_ts is not None
            and 0 <= fvg_ts - anchor_ts <= event_window_ms
            and fvg_gap <= 0.5 * atr
        )

        # Volume must describe the zone's impulse/reaction, not the latest
        # unrelated candle in the market snapshot.
        try:
            zone_volume_ratio = float(raw.get("volume_ratio")) if raw.get("volume_ratio") is not None else None
        except (TypeError, ValueError):
            zone_volume_ratio = None
        zone_volume_direction = str(raw.get("volume_direction") or "").upper()
        volume_timestamp = _safe_float(raw.get("volume_timestamp") or raw.get("impulse_timestamp"))
        # The causal OB detector measures volume on its validated directional
        # impulse candle; its source type and impulse timestamp provide direction.
        if source_type == "ORDER_BLOCK" and volume_timestamp is not None:
            zone_volume_direction = expected
        volume_ok = bool(
            zone_volume_ratio is not None and np.isfinite(zone_volume_ratio)
            and zone_volume_ratio >= 1.1
            and zone_volume_direction == expected
            and anchor_ts is not None and volume_timestamp is not None
            and abs(volume_timestamp - anchor_ts) <= event_window_ms
        )

        # Preserve UNKNOWN separately from a verified negative observation.
        liquidity_known = liq_event in {"SWEEP", "GRAB", "RUN"}
        fvg_known = any(fvg.get(key) is not None for key in (
            "direction", "status", "timestamp", "lower", "upper",
        ))
        volume_known = zone_volume_ratio is not None or raw.get("volume_confirmed") is not None
        raw["structure_direction"] = structure_direction or None
        raw["bos_confirmed"] = structure_ok if structure_known else None
        raw["liquidity_sweep_confirmed"] = sweep_ok if liquidity_known else None
        raw["fvg_confirmed"] = fvg_ok if fvg_known else None
        raw["volume_confirmed"] = volume_ok if volume_known else None
        raw["volume_direction"] = zone_volume_direction or None

        validation = raw.get("validation") if isinstance(raw.get("validation"), dict) else {}
        displacement_known = (
            source_type == "ORDER_BLOCK" and validation.get("valid") is not None
        ) or (
            source_type != "ORDER_BLOCK" and raw.get("reaction_atr") is not None
        ) or formation is not None
        displacement = (
            source_type == "ORDER_BLOCK" and bool(validation.get("valid"))
        ) or (source_type != "ORDER_BLOCK" and float(raw.get("reaction_atr", 0) or 0) >= 0.6)
        if not displacement and formation is not None:
            for candle in post_rows:
                body = float(candle["close"]) - float(candle["open"])
                if abs(body) >= 0.6 * atr and (
                    (direction == "BUY" and body > 0 and float(candle["close"]) > high)
                    or (direction == "SELL" and body < 0 and float(candle["close"]) < low)
                ):
                    displacement = True
                    break
        raw["displacement_confirmed"] = bool(displacement) if displacement_known else None

        # Preserve measured penetration, but bound the normalized zone fill.
        # Penetration above 100% is not itself a close-confirmed invalidation.
        fill_raw = _safe_float(raw.get("fill_pct"))
        if fill_raw is None:
            fill_raw = _safe_float(raw.get("mitigation_pct"))
        if fill_raw is None:
            penetration = _safe_float(raw.get("deepest_penetration_atr"))
            zone_depth_atr = (high - low) / atr
            fill_raw = penetration / max(zone_depth_atr, 1e-9) * 100.0 if penetration is not None else None
        fill = max(0.0, min(100.0, fill_raw)) if fill_raw is not None else None
        raw["penetration_pct_raw"] = fill_raw
        raw["fill_pct"] = fill
        raw["mitigation_overflow"] = bool(fill_raw is not None and fill_raw > 100.0)
        lifecycle = str(raw.get("status") or "").upper()
        # Unconfirmed breaks and full fills are penetration states, not proof
        # of invalidation. The evaluator separately checks closed-candle closes.
        raw["invalidated"] = bool(raw.get("invalidated") is True or lifecycle in {
            "INVALIDATED", "EXPIRED", "CONSUMED", "CONSUMED_OR_DAMAGED",
        })

        retest = {}
        recent_retest_cutoff = int(rows[-1]["timestamp"]) - 3 * TIMEFRAME_SECONDS * 1000
        for candle in post_rows:
            if float(candle["timestamp"]) < recent_retest_cutoff:
                continue
            intersects = float(candle["low"]) <= high and float(candle["high"]) >= low
            rejected = (
                float(candle["close"]) > float(candle["open"]) and float(candle["close"]) > high
                if direction == "BUY" else
                float(candle["close"]) < float(candle["open"]) and float(candle["close"]) < low
            )
            if intersects and rejected:
                retest = {"timestamp": int(candle["timestamp"])}
        assessment = evaluate_watchlist_zone_quality(
            direction, raw, rows, strength_scale=strength_scale,
            retest=retest, as_of_timestamp=int(rows[-1]["timestamp"]),
        )
        raw_score = assessment.get("score")
        score = int(raw_score) if raw_score is not None else None
        invalid = assessment.get("status") == "INVALIDATED"
        classification = str(assessment.get("classification") or "UNRATED")
        color = (
            "#475569" if invalid else
            "#14532d" if direction == "BUY" and classification in {"STRONG", "VERY STRONG"} else
            "#7f1d1d" if direction == "SELL" and classification in {"STRONG", "VERY STRONG"} else
            "#854d0e" if classification == "MODERATE" else "#475569"
        )
        output.append({
            "zone_id": zone_id, "side": direction, "kind": source_type,
            "label": (
                f"{'BUY' if direction == 'BUY' else 'SELL'} ORDER BLOCK"
                if source_type == "ORDER_BLOCK" else
                f"{'BUY SUPPORT' if direction == 'BUY' else 'SELL RESISTANCE'} ZONE"
            ),
            "low": low, "high": high, "quality_score": score,
            "classification": classification, "status": assessment.get("status"),
            "trade_quality": assessment.get("trade_quality"),
            "retest_status": assessment.get("retest_quality", "NOT_CONFIRMED"),
            "retest_was_historical": assessment.get("retest_was_historical", False),
            "invalidation_status": "INVALIDATED" if invalid else "VALID",
            "invalidation_reason": "confirmed close-through or terminal lifecycle state" if invalid else "",
            "strength": assessment.get("source_strength_100"),
            "strength_scale": 100.0,
            "source_strength_raw": assessment.get("source_strength_raw"),
            "source_strength_raw_scale": assessment.get("source_strength_raw_scale"),
            "distance_atr": raw.get("distance_atr"), "touch_count": test_count,
            "fill_pct": fill, "penetration_pct_raw": assessment.get("penetration_pct_raw"),
            "mitigation_overflow": assessment.get("mitigation_overflow", False),
            "tradeability": raw.get("tradeability", "UNRATED"),
            "color": color, "evidence": assessment.get("evidence", {}),
            "points": assessment.get("points", {}),
            "warnings": assessment.get("warnings", []),
            "formation_timestamp": formation,
        })
    output.sort(key=lambda z: (
        z.get("invalidation_status") == "INVALIDATED",
        -int(z.get("quality_score", 0) or 0),
        float(z.get("distance_atr") if z.get("distance_atr") is not None else 999.0),
    ))
    return output[:6]


def analyze_symbol(symbol: str, side: str, df: pd.DataFrame,
                   now_ms: Optional[int] = None) -> Dict[str, Any]:
    x = _frame(df)
    closed = validate_closed_frame(x, now_ms=now_ms, timeframe_s=TIMEFRAME_SECONDS)
    if len(closed) < 55:
        return {
            "symbol": canonical_symbol(symbol), "exchange_symbol": exchange_symbol(symbol), "side": side,
            "decision_state": DecisionState.REJECTED.value,
            "decision_reason": "insufficient_closed_data", "rejection_reason": "insufficient_closed_data",
            "rejection_reasons": ["insufficient_closed_data"], "last_updated": time.time(),
            "data_quality": "INSUFFICIENT_CLOSED_CANDLES", "icons": {"status": "⚪"},
        }
    side = str(side or "").upper()
    if side not in {"BUY", "SELL"}:
        return {"symbol": canonical_symbol(symbol), "decision_state": "REJECTED", "rejection_reason": "invalid_side"}
    context = _build_context(closed, side)
    # Keep Price Action reversal and trend continuation as independent strategies.
    # EMA50/EMA100 is evaluated separately and competes through the same authority;
    # neither path may impose its crossover requirement on the other.
    rev = REVERSAL.analyze(symbol, side, closed, context=context)
    cont = CONTINUATION.analyze(symbol, side, closed, context=context)
    decision = AUTHORITY.decide(rev, cont, risk_ok=True)

    # Compare all existing directional OB/zone candidates for this symbol;
    # never let the first returned zone win merely because it appears first.
    golden_zones = _golden_cross_zone_candidates(context, side)
    golden_cross = evaluate_golden_cross_setup(
        closed, side, golden_zones, now_ms=None,
        timeframe_ms=TIMEFRAME_SECONDS * 1000,
        symbol=canonical_symbol(symbol),
    )
    momentum_assessment = golden_cross.get("momentum_assessment")
    if not isinstance(momentum_assessment, dict):
        momentum_assessment = evaluate_momentum_quality(
            closed, side, timeframe_ms=TIMEFRAME_SECONDS * 1000,
        )
    _gc_state = str(golden_cross.get("state") or "NEAR_SETUP").upper()
    _gc_reason = str(golden_cross.get("reason") or "")
    _gc_quality = golden_cross.get("zone_quality") if isinstance(golden_cross.get("zone_quality"), dict) else {}
    _gc_score = float(_gc_quality.get("score", 0) or 0)
    independent_decision = decision
    # Keep cross lifecycle visible in Watchlist; ENTRY_READY remains the only
    # state that can reach the existing execution path.
    if _gc_state == "WAITING_FOR_RETEST":
        _gc_decision = InstitutionalDecision(
            state=DecisionState.WAITING_FOR_RETEST.value,
            setup_type="INSTITUTIONAL_GOLDEN_CROSS", side=side,
            reason=_gc_reason or "WAITING_FOR_INSTITUTIONAL_ZONE_RETEST",
            rejection_reasons=(), score=_gc_score,
        )
    elif _gc_state == "RETEST_CONFIRMED":
        _gc_decision = InstitutionalDecision(
            state=DecisionState.WAITING_FOR_CONFIRMATION.value,
            setup_type="INSTITUTIONAL_GOLDEN_CROSS", side=side,
            reason=_gc_reason or "WAITING_FOR_MOMENTUM_CONFIRMATION",
            rejection_reasons=(), score=_gc_score,
        )
    elif _gc_state in {"INVALIDATED", "EXPIRED"}:
        _gc_decision = InstitutionalDecision(
            state=DecisionState.INVALIDATED.value,
            setup_type="INSTITUTIONAL_GOLDEN_CROSS", side=side,
            reason=_gc_reason or "GOLDEN_CROSS_SETUP_INVALIDATED",
            rejection_reasons=(_gc_reason or "GOLDEN_CROSS_SETUP_INVALIDATED",),
            score=_gc_score,
        )
    else:
        _gc_decision = InstitutionalDecision(
            state=DecisionState.WAITING_FOR_CONFIRMATION.value,
            setup_type="INSTITUTIONAL_GOLDEN_CROSS", side=side,
            reason=_gc_reason or "WAITING_FOR_EMA50_EMA100_CROSS",
            rejection_reasons=(), score=_gc_score,
        )
    if golden_cross.get("state") == "ENTRY_READY":
        _gc_zone = golden_cross.get("zone") or {}
        _gc_low, _gc_high = float(_gc_zone["low"]), float(_gc_zone["high"])
        _gc_stop, _gc_stop_reason = StructuralStopLossEngine.calculate(
            side, "INSTITUTIONAL_GOLDEN_CROSS", float(context["price"]),
            _gc_low if side == "BUY" else _gc_high, float(context["atr"]),
            zone_bounds=(_gc_low, _gc_high),
        )
        if _gc_stop is not None:
            _gc_decision = InstitutionalDecision(
                state=DecisionState.ENTRY_READY.value,
                setup_type="INSTITUTIONAL_GOLDEN_CROSS", side=side,
                reason="GOLDEN_CROSS_ENTRY_READY",
                evidence=("closed_ema50_ema100_cross",
                          f"cross_event_id:{golden_cross['cross']['cross_event_id']}",
                          f"zone_event_id:{golden_cross['zone_event_id']}",
                          f"retest_confirmed:{golden_cross['retest']['timestamp']}",
                          "macd_tsi_adx_volume_confirmed"),
                event_id=str(golden_cross["event_id"]),
                origin_timestamp=int(golden_cross["cross"]["cross_timestamp"]),
                invalidation_level=_gc_low if side == "BUY" else _gc_high,
                structural_stop=float(_gc_stop),
                score=float(golden_cross.get("zone_quality", {}).get("score", 0) or 0),
                retest_timestamp=int(golden_cross["retest"]["timestamp"]),
            )
            # Preserve the validated EMA50/EMA100 candidate for unified arbitration.
            # Do not let the pending/watchlist state shadow the independent engine decision.
            pass

    # UnifiedEntryAuthority remains the only arbiter for executable
    # candidates. Its no-ready fallback is intentionally NOT used for display:
    # that fallback returns the first waiting strategy and used to let a
    # pending Golden Cross hide independent Reversal/Continuation diagnostics.
    _authority_decision = AUTHORITY.decide(
        _gc_decision, independent_decision, risk_ok=True,
    )
    if (
        _authority_decision.state == DecisionState.ENTRY_READY.value
        or str(_authority_decision.reason or "") == "duplicate_event"
        or str(_authority_decision.reason or "") == "risk_gate_failed"
    ):
        decision = _authority_decision
    else:
        decision = _select_best_waiting_decision((rev, cont, _gc_decision))
        if decision is None:
            decision = _authority_decision

    # Legacy EMA9/Session-VWAP authorization is deliberately disabled.
    early_cross = {"status": "NOT_USED", "reason": "EMA50_EMA100_ZONE_ONLY"}

    # Cross identity and zone/retest proof come only from the EMA50/EMA100 evaluator.

    # Directional location veto: do not short into a confirmed floor or buy into a confirmed ceiling.
    # This only changes ENTRY_READY to a retained WAIT state; it never creates the opposite trade.
    location_guard = evaluate_opposing_zone_guard(
        side, context.get("price"), context.get("atr"), context.get("support_resistance")
    )
    location_context = build_location_context(
        context.get("price"), context.get("atr"), context.get("support_resistance"), side=side
    )
    decision_state, decision_reason = apply_opposing_zone_wait(
        decision.state, decision.reason, location_guard
    )

    setup_name = str(decision.setup_type or "").strip().upper()
    if setup_name == "INSTITUTIONAL_GOLDEN_CROSS":
        _gc = golden_cross
        _gc_quality = _gc.get("zone_quality") if isinstance(_gc.get("zone_quality"), dict) else {}
        zone_retest_gate = {
            "allowed": bool(decision_state == DecisionState.ENTRY_READY.value),
            "status": "ACCEPT" if decision_state == DecisionState.ENTRY_READY.value else "WAIT",
            "mode": "GOLDEN_CROSS",
            "reason": str(_gc.get("reason") or "GOLDEN_CROSS_GATE"),
            "setup_type": setup_name,
            "event_id": str(decision.event_id or ""),
            "cross_event_id": str((_gc.get("cross") or {}).get("cross_event_id") or ""),
            "zone_event_id": str(_gc.get("zone_event_id") or ""),
            "origin_timestamp": int((_gc.get("cross") or {}).get("cross_timestamp") or 0),
            "retest_timestamp": int((_gc.get("retest") or {}).get("timestamp") or 0),
            "entry_zone_low": float((_gc.get("zone") or {}).get("low") or 0),
            "entry_zone_high": float((_gc.get("zone") or {}).get("high") or 0),
            "zone_quality": _gc_quality,
            "confirmations": dict(_gc.get("confirmations") or {}),
        }
        _cross_zone_quality = _gc_quality
        early_cross = {"status": "NOT_USED", "reason": "CANONICAL_EMA50_EMA100_PATH"}
    elif setup_name == "EARLY_CROSS_CONTINUATION":
        # EMA9/Session-VWAP is its own strategy path: a fresh cross, retest and
        # event-bound location are mandatory only for this setup.
        zone_retest_gate = evaluate_institutional_zone_retest(
            side, closed, context.get("price"), context.get("atr"),
            cross_proof=early_cross, timeframe_ms=TIMEFRAME_SECONDS * 1000,
        )
        # Crossover-zone quality is a strict secondary gate for this path only.
        # It never changes independent reversal/continuation authorization.
        _cross_zone = early_cross.get("zone") if isinstance(early_cross, dict) else {}
        _cross_zone = _cross_zone if isinstance(_cross_zone, dict) else {}
        _structure = context.get("structure") if isinstance(context.get("structure"), dict) else {}
        _structure_labels = " ".join(
            str(_structure.get(key) or "").upper() for key in ("bos", "choch", "mss")
        )
        _expected_structure_direction = "BULLISH" if side == "BUY" else "BEARISH"
        _structure_direction = (
            "BULLISH" if "BULLISH" in _structure_labels
            else "BEARISH" if "BEARISH" in _structure_labels else ""
        )
        _volume_direction = str(
            context.get("volume_direction") or early_cross.get("volume_direction") or ""
        ).upper()
        _cross_displacement = False
        _cross_ts = early_cross.get("cross_timestamp")
        _cross_candle = next(
            (row for row in closed.to_dict("records") if row.get("timestamp") == _cross_ts), None
        )
        try:
            _body = float(_cross_candle["close"]) - float(_cross_candle["open"])
            _cross_atr = float(context.get("atr"))
            _cross_displacement = (
                _cross_atr > 0 and abs(_body) / _cross_atr >= 0.50
                and ((_body > 0) if side == "BUY" else (_body < 0))
            )
        except (TypeError, ValueError, KeyError, OverflowError):
            pass
        _cross_quality_zone = {
            **_cross_zone,
            "formation_timestamp": (
                _cross_zone.get("formation_timestamp")
                or _cross_zone.get("zone_created_timestamp")
                or _cross_zone.get("created_timestamp")
                or _cross_zone.get("origin_timestamp")
                or _cross_zone.get("available_timestamp")
            ),
            "displacement_confirmed": _cross_displacement,
            "structure_direction": _structure_direction,
            "bos_confirmed": bool(
                _structure_direction == _expected_structure_direction
                and (_structure.get("bos") or _structure.get("choch") or _structure.get("mss"))
            ),
            "liquidity_sweep_confirmed": bool(
                _cross_zone.get("liquidity_sweep_confirmed")
                or _cross_zone.get("sweep_confirmed")
            ),
            "fvg_confirmed": bool(
                context.get("fvg") and _fvg_matches_side(context.get("fvg"), side)
            ),
            # Volume ratio is magnitude-only; do not infer directional confirmation.
            "volume_confirmed": bool(
                _volume_direction in {_expected_structure_direction, side}
                and early_cross.get("volume_ratio", 0) >= 0.90
                and context.get("volume_ratio") is not None
                and context.get("volume_ratio") >= 0.70
            ),
            "volume_direction": _volume_direction,
            "higher_timeframe_aligned": str(
                getattr(context.get("regime"), "direction", "")
            ).upper() == _expected_structure_direction,
            "opposing_room_confirmed": bool(
                location_guard.get("status") not in {"OPPOSING_ZONE_TOO_CLOSE", "BLOCKED"}
            ),
            "test_count": _cross_zone.get(
                "touch_count", _cross_zone.get("interaction_tests")
            ),
        }
        _cross_zone_quality = evaluate_zone_quality(
            side, _cross_quality_zone, closed.to_dict("records"),
            crossover=early_cross,
            retest={
                "timestamp": early_cross.get("retest_timestamp"),
                "cross_event_id": early_cross.get("cross_event_id") or early_cross.get("event_id"),
            },
            higher_timeframe={"aligned": _cross_quality_zone["higher_timeframe_aligned"]},
            opposing_structure={"sufficient_room": _cross_quality_zone["opposing_room_confirmed"]},
            as_of_timestamp=int(closed["timestamp"].iloc[-1]),
        )
        zone_retest_gate = apply_crossover_quality_gate(zone_retest_gate, _cross_zone_quality)
    else:
        # Independent institutional setups keep the Reversal/Continuation
        # engines' own pattern-specific authorization. Do not make their entry
        # contingent on an unrelated EMA9/VWAP cross.
        _closed_ts = {int(value) for value in closed["timestamp"].tolist()}
        try:
            _origin_ts = int(decision.origin_timestamp)
            _retest_ts = int(decision.retest_timestamp or 0)
            _latest_ts = int(closed["timestamp"].iloc[-1])
        except (TypeError, ValueError, OverflowError):
            _origin_ts = _retest_ts = _latest_ts = 0
        _engine_evidence = [str(value).strip() for value in (decision.evidence or ())]
        _retest_required = setup_name in {
            "LIQUIDITY_SWEEP_REVERSAL", "FAILED_AUCTION_REVERSAL",
            "EXHAUSTION_REVERSAL", "TREND_CONTINUATION_RETEST",
        }
        _retest_valid = (
            (_retest_ts > _origin_ts and _retest_ts in _closed_ts and _latest_ts >= _retest_ts)
            if _retest_ts > 0 else not _retest_required
        )
        _fresh_event = bool(
            decision.event_id and _origin_ts > 0 and _origin_ts in _closed_ts
            and _retest_valid
            and _latest_ts >= _origin_ts
            and _latest_ts - _origin_ts <= 48 * TIMEFRAME_SECONDS * 1000
            and _engine_evidence
        )
        _independent_gate = {
            "allowed": bool(decision_state == DecisionState.ENTRY_READY.value and _fresh_event),
            "status": "ACCEPT" if decision_state == DecisionState.ENTRY_READY.value and _fresh_event else "WAIT",
            "mode": "INDEPENDENT_SETUP",
            "reason": "ENGINE_AUTHORIZED_FRESH_EVENT" if _fresh_event else "INDEPENDENT_SETUP_EVENT_STALE_OR_INCOMPLETE",
            "setup_type": setup_name,
            "event_id": str(decision.event_id or ""),
            "origin_timestamp": _origin_ts,
            "retest_timestamp": _retest_ts,
            "max_event_age_bars": 48,
        }
        if setup_name == "TREND_CONTINUATION_RETEST":
            _structure_event = next(
                (value.upper() for value in _engine_evidence if "BOS" in value.upper() or "CHOCH" in value.upper()), ""
            )
            _expected_direction = "BULLISH" if side == "BUY" else "BEARISH"
            _retest_evidence = any(
                "retest" in value.lower() or "pullback" in value.lower()
                for value in _engine_evidence
            )
            _structure_ok = bool(
                _structure_event and _expected_direction in _structure_event
                and _retest_evidence and _origin_ts < _retest_ts <= _latest_ts
                and _retest_ts in _closed_ts
            )
            _independent_gate.update({
                "allowed": bool(_independent_gate["allowed"] and _structure_ok),
                "status": "ACCEPT" if _independent_gate["allowed"] and _structure_ok else "WAIT",
                "reason": "INDEPENDENT_CONTINUATION_STRUCTURE_CONFIRMED" if _structure_ok else "CONTINUATION_BOS_CHOCH_RETEST_REQUIRED",
                "structure_timestamp": _origin_ts,
                "structure_retest_timestamp": _retest_ts,
                "structure_event": _structure_event,
            })
        zone_retest_gate = _independent_gate

    if decision_state == DecisionState.ENTRY_READY.value and not zone_retest_gate.get("allowed"):
        decision_state = (
            DecisionState.REJECTED.value
            if setup_name == "EARLY_CROSS_CONTINUATION"
            and zone_retest_gate.get("status") == "REJECT"
            else DecisionState.WAITING_FOR_RETEST.value
        )
        decision_reason = str(zone_retest_gate.get("reason") or "WAITING_FOR_VALID_SETUP_LOCATION")

    reg, liq, ob, fvg = context["regime"], context["liquidity"], context["order_block"], context["fvg"]
    ob_state = "UNKNOWN"
    if isinstance(ob, dict):
        validation = ob.get("validation") if isinstance(ob.get("validation"), dict) else {}
        # The validator in _build_context is the single source of OB lifecycle state.
        # Do not recompute the same mitigation metric here with a second label set.
        if validation.get("valid") is True:
            ob_state = str(validation.get("status") or ob.get("status") or "UNKNOWN").upper()
            ob["status"] = ob_state
            ob["fill_pct"] = float(validation.get("fill_pct", ob.get("fill_pct", 0.0)) or 0.0)
        else:
            ob = None

    liq_name, liq_direction = getattr(liq, "event", "UNKNOWN"), getattr(liq, "direction", "UNKNOWN")
    if decision.setup_type == "FAILED_AUCTION_REVERSAL":
        liq_name, liq_direction = "FAILED_AUCTION", "BULLISH" if side == "BUY" else "BEARISH"
    ob_ok = False
    if isinstance(ob, dict):
        try:
            ob_strength = float(ob.get("strength", 0) if ob.get("strength") is not None else 0)
            ob_distance = float(ob.get("distance_atr", 999) if ob.get("distance_atr") is not None else 999)
            ob_ok = (np.isfinite(ob_strength) and np.isfinite(ob_distance)
                     and ob_strength >= 5 and ob_distance <= 1.5
                     and ob_state not in ("MITIGATED", "INVALIDATED"))
        except (TypeError, ValueError):
            ob_ok = False
    fvg_ok = _fvg_matches_side(fvg, side)
    d, golden = _decision_result(decision), context["golden_zone"]
    if early_cross.get("status") == "ACCEPT":
        _cross_id = str(early_cross.get("cross_event_id") or "")
        _retest_ts = int(early_cross.get("retest_timestamp") or 0)
        d["evidence"] = list(d.get("evidence") or []) + [
            "fresh_closed_ema9_session_vwap_cross",
            f"cross_event_id:{_cross_id}",
            f"retest_confirmed:{_retest_ts}",
        ]
    # Explainable mode/entry-behavior classification. This is analytical metadata only;
    # UnifiedEntryAuthority and execute_entry remain the sole entry authorization path.
    _liq_conf = getattr(liq, "confidence", 0.0)
    _disp_atr = None
    try:
        _last = closed.iloc[-1]
        _disp_atr = abs(float(_last.close) - float(_last.open)) / max(_atr(closed), 1e-12)
    except Exception:
        pass
    _adx_value = _adx(closed)
    # Prefer the causal order block as the primary zone; use a directionally
    # valid, unfilled FVG only when no qualified OB exists.
    _zone_low = _zone_high = None
    _selected_zone_source = {}
    if ob_ok and isinstance(ob, dict):
        _selected_zone_source = dict(ob)
        _zone_low = float(ob.get("low", 0) or 0)
        _zone_high = float(ob.get("high", 0) or 0)
    elif fvg_ok and isinstance(fvg, dict):
        _selected_zone_source = dict(fvg)
        _zone_low = float(fvg.get("lower", 0) or 0)
        _zone_high = float(fvg.get("upper", 0) or 0)
    # Prefer the exact zone named by the engine's accepted retest evidence.
    # This prevents a different nearby OB/FVG from replacing the zone that
    # actually authorized the setup.
    _retest_zone_kind = ""
    for _ev in (decision.evidence or ()):
        _ev_text = str(_ev).strip()
        for _prefix in ("post_mss_retest:", "pullback:", "retest:"):
            if _ev_text.lower().startswith(_prefix):
                _retest_zone_kind = _ev_text.split(":", 1)[1].strip().upper()
                break
        if _retest_zone_kind:
            break
    if _retest_zone_kind in {"ORDER_BLOCK", "FVG", "SUPPORT", "RESISTANCE"}:
        _zone_low = _zone_high = None
        _selected_zone_source = {}
    if _retest_zone_kind == "ORDER_BLOCK" and ob_ok and isinstance(ob, dict):
        _selected_zone_source = dict(ob)
        _zone_low, _zone_high = float(ob.get("low", 0) or 0), float(ob.get("high", 0) or 0)
    elif _retest_zone_kind == "FVG" and fvg_ok and isinstance(fvg, dict):
        _selected_zone_source = dict(fvg)
        _zone_low, _zone_high = float(fvg.get("lower", 0) or 0), float(fvg.get("upper", 0) or 0)
    elif _retest_zone_kind in {"SUPPORT", "RESISTANCE"}:
        _sr = context.get("support_resistance") if isinstance(context.get("support_resistance"), dict) else {}
        _sr_key = "supports" if _retest_zone_kind == "SUPPORT" else "resistances"
        _sr_rows = _sr.get(_sr_key, []) if isinstance(_sr.get(_sr_key, []), list) else []
        _retest_candle = closed.loc[
            pd.to_numeric(closed["timestamp"], errors="coerce") == _retest_ts
        ] if _retest_ts > 0 else closed.iloc[0:0]
        _retest_row = _retest_candle.iloc[-1] if not _retest_candle.empty else None
        _matched_sr = []
        # An explicit retest capability is valid only when its exact closed
        # candle is present. Missing candle/invalid market references fail closed.
        try:
            _match_price = float(context.get("price"))
            _match_atr = float(context.get("atr"))
            _retest_low = float(_retest_row["low"]) if _retest_row is not None else float("nan")
            _retest_high = float(_retest_row["high"]) if _retest_row is not None else float("nan")
        except (TypeError, ValueError, OverflowError, KeyError):
            _match_price = _match_atr = _retest_low = _retest_high = float("nan")
        _match_inputs_valid = bool(
            np.isfinite(_match_price) and _match_price > 0
            and np.isfinite(_match_atr) and _match_atr > 0
            and np.isfinite(_retest_low) and np.isfinite(_retest_high)
            and _retest_low <= _retest_high
        )
        if _match_inputs_valid:
            for _sr_row in _sr_rows:
                if not isinstance(_sr_row, dict):
                    continue
                if str(_sr_row.get("type") or _retest_zone_kind).upper() != _retest_zone_kind:
                    continue
                try:
                    _lo, _hi = float(_sr_row.get("low")), float(_sr_row.get("high"))
                except (TypeError, ValueError, OverflowError):
                    continue
                if not (np.isfinite(_lo) and np.isfinite(_hi) and 0 < _lo < _hi):
                    continue
                # Bind the evidence to a zone actually touched by the engine's exact
                # closed retest candle; never select the first unrelated S/R row.
                if _retest_low > _hi or _retest_high < _lo:
                    continue
                _dist = max(_lo - _match_price, 0.0, _match_price - _hi) / _match_atr
                if np.isfinite(_dist):
                    _matched_sr.append((_dist, _lo, _hi, dict(_sr_row)))
        if _matched_sr:
            _, _zone_low, _zone_high, _selected_zone_source = min(_matched_sr, key=lambda row: row[0])
    if not (_zone_low is not None and _zone_high is not None
            and np.isfinite(_zone_low) and np.isfinite(_zone_high)
            and 0 < _zone_low < _zone_high):
        _zone_low = _zone_high = None
    if _zone_low is None and not _retest_zone_kind:
        _sr = context.get("support_resistance") if isinstance(context.get("support_resistance"), dict) else {}
        _sr_key = "supports" if side == "BUY" else "resistances"
        _sr_rows = _sr.get(_sr_key, []) if isinstance(_sr.get(_sr_key, []), list) else []
        _sr_valid = []
        for _sr_row in _sr_rows:
            if not isinstance(_sr_row, dict) or str(_sr_row.get("status") or "").upper() not in {
                "CONFIRMED", "FLIPPED_CONFIRMED", "FAILED_BREAKOUT_CONFIRMED"
            }:
                continue
            try:
                _lo, _hi = float(_sr_row.get("low")), float(_sr_row.get("high"))
                _strength = float(_sr_row.get("strength", 0))
                _touches = int(_sr_row.get("touches", 0))
                _reaction = float(_sr_row.get("reaction_atr", 0))
                _age = int(_sr_row.get("age_bars", 999))
                _dist = max(_lo - float(context["price"]), 0.0, float(context["price"]) - _hi) / float(context["atr"])
            except (TypeError, ValueError, OverflowError, ZeroDivisionError):
                continue
            if (np.isfinite(_lo) and np.isfinite(_hi) and np.isfinite(_dist)
                    and 0 < _lo < _hi and _strength >= 5 and _touches >= 2
                    and _reaction >= 0.35 and 0 <= _age <= 48 and _dist <= 1.5):
                _sr_valid.append((_dist, _lo, _hi, dict(_sr_row)))
        if _sr_valid:
            _, _zone_low, _zone_high, _selected_zone_source = min(_sr_valid, key=lambda row: row[0])
            _zone_low, _zone_high = float(_zone_low), float(_zone_high)
    if zone_retest_gate.get("mode") == "INDEPENDENT_SETUP":
        _zone_kind = _retest_zone_kind or ("ORDER_BLOCK" if ob_ok else "FVG" if fvg_ok else "SUPPORT" if side == "BUY" else "RESISTANCE")
        _zone_source = dict(_selected_zone_source) if isinstance(_selected_zone_source, dict) else {}
        try:
            _zone_low_num, _zone_high_num = float(_zone_low), float(_zone_high)
        except (TypeError, ValueError, OverflowError):
            _zone_low_num = _zone_high_num = float("nan")
        _zone_bounds_valid = bool(np.isfinite(_zone_low_num) and np.isfinite(_zone_high_num)
                                  and 0 < _zone_low_num < _zone_high_num)
        _zone_formation_ts = None
        for _key in ("formation_timestamp", "zone_created_timestamp", "created_timestamp",
                     "origin_timestamp", "available_timestamp"):
            try:
                _candidate_ts = int(_zone_source.get(_key)) if isinstance(_zone_source, dict) and _zone_source.get(_key) is not None else 0
            except (TypeError, ValueError, OverflowError):
                _candidate_ts = 0
            if _candidate_ts > 0:
                _zone_formation_ts = _candidate_ts
                break
        # Zone identity describes the persistent market zone, not one retest
        # attempt. Event/retest timestamps are bound separately in the contract.
        _zone_source_name = str(
            _zone_source.get("source") or _zone_source.get("provider") or _zone_kind
        ).strip().upper()
        _zone_identity_seed = (
            f"{canonical_symbol(symbol)}|{_zone_source_name}|{_zone_kind}|{side}|"
            f"{_zone_low_num:.12g}|{_zone_high_num:.12g}|{_zone_formation_ts or _origin_ts}"
        )
        _zone_id = hashlib.sha256(_zone_identity_seed.encode()).hexdigest()[:24] if _zone_bounds_valid else ""
        _source_tests = next((
            _zone_source.get(key) for key in ("test_count", "interaction_tests", "touch_count", "touches")
            if _zone_source.get(key) is not None
        ), None)
        _source_fresh = _zone_source.get("fresh")
        if _source_fresh is None and _source_tests is not None:
            try:
                _source_fresh = int(_source_tests) <= 1
            except (TypeError, ValueError, OverflowError):
                _source_fresh = None
        _quality_zone = {
            **_zone_source,
            "zone_id": _zone_id, "low": _zone_low_num, "high": _zone_high_num,
            "formation_timestamp": _zone_formation_ts or _origin_ts,
            "kind": _zone_kind,
            "source": _zone_source_name,
            "strength": _zone_source.get("strength"),
            # The evaluator consumes test_count/interaction_tests; source engines
            # also emit touch_count/touches. Normalize without inventing evidence.
            "test_count": _source_tests,
            "fresh": _source_fresh,
            "invalidated": bool(_zone_source.get("invalidated", False)),
            "exhausted": bool(_zone_source.get("exhausted", False)),
        }
        _quality_retest = {
            "timestamp": _retest_ts, "event_id": str(decision.event_id or ""),
            "confirmed": bool(_retest_ts > _origin_ts and _retest_ts in _closed_ts),
        }
        _independent_quality = (
            evaluate_zone_quality(side, _quality_zone, closed, retest=_quality_retest,
                                  as_of_timestamp=_latest_ts)
            if _zone_bounds_valid and _retest_ts > 0 else
            {"status": "INSUFFICIENT_DATA", "classification": "UNKNOWN", "score": 0,
             "trade_quality": "LOW_QUALITY", "zone_id": _zone_id}
        )
        _quality_class = str(_independent_quality.get("classification") or "UNKNOWN").upper()
        _quality_score = float(_independent_quality.get("score") or 0)
        _quality_status = str(_independent_quality.get("status") or "UNKNOWN").upper()
        _strong_zone = _quality_status == "VALID" and _quality_score >= 70 and _quality_class.startswith("STRONG")
        _moderate_zone = _quality_status == "VALID" and 50 <= _quality_score < 70 and _quality_class.startswith("MODERATE")
        _trigger_confirmed = any(
            ("directional_trigger" in value.lower() or "post_retest_trigger" in value.lower())
            for value in _engine_evidence
        )
        _zone_policy_ok = bool(_strong_zone or (_moderate_zone and _trigger_confirmed))
        _zone_trade_mode = "TREND" if _strong_zone and setup_name == "TREND_CONTINUATION_RETEST" else "SCALP" if _moderate_zone and _trigger_confirmed else "TREND"
        _zone_formation_timestamp = int(_zone_formation_ts or _origin_ts)
        _zone_identity = {
            "zone_id": _zone_id,
            "source": _zone_source_name,
            "kind": _zone_kind,
            "side": side,
            "low": _zone_low_num if _zone_bounds_valid else None,
            "high": _zone_high_num if _zone_bounds_valid else None,
            "formation_timestamp": _zone_formation_timestamp,
            "retest_timestamp": int(_retest_ts),
            "event_id": str(decision.event_id or ""),
            "setup_type": setup_name,
        }
        zone_retest_gate.update({
            "entry_zone_low": _zone_low_num if _zone_bounds_valid else None,
            "entry_zone_high": _zone_high_num if _zone_bounds_valid else None,
            "entry_zone_kind": _zone_kind,
            "entry_zone_source": _zone_source_name,
            "zone_identity": _zone_identity,
            "zone_id": _zone_id,
            "zone_quality": _independent_quality,
            "zone_quality_class": _quality_class,
            "zone_quality_score": _quality_score,
            "zone_trade_mode": _zone_trade_mode,
            "zone_quality_policy": "STRONG_TREND_OR_MODERATE_SCALP",
            "zone_retest_event_id": str(decision.event_id or ""),
            "zone_formation_timestamp": _zone_formation_ts or _origin_ts,
            "zone_quality_as_of_timestamp": _latest_ts,
        })
        if not _zone_policy_ok:
            _quality_hard_reject = (
                _quality_status in {"INVALIDATED", "EXHAUSTED"}
                or (_quality_status == "VALID" and _quality_score < 50)
            )
            zone_retest_gate.update({
                "allowed": False, "status": "REJECT" if _quality_hard_reject else "WAIT",
                "reason": "INDEPENDENT_ZONE_QUALITY_REJECTED" if _quality_hard_reject else "INDEPENDENT_ZONE_QUALITY_UNAVAILABLE",
            })
            if decision_state == DecisionState.ENTRY_READY.value:
                decision_state = DecisionState.REJECTED.value if _quality_hard_reject else DecisionState.WAITING_FOR_RETEST.value
                decision_reason = zone_retest_gate["reason"]
        try:
            _zone_distance = (
                max(_zone_low_num - float(context["price"]), 0.0,
                    float(context["price"]) - _zone_high_num) / float(context["atr"])
                if _zone_bounds_valid else float("inf")
            )
        except (TypeError, ValueError, OverflowError, ZeroDivisionError):
            _zone_distance = float("inf")
        zone_retest_gate["distance_to_entry_zone_atr"] = (
            round(_zone_distance, 5) if np.isfinite(_zone_distance) else None
        )
        zone_retest_gate["max_entry_zone_distance_atr"] = 1.5
        if not np.isfinite(_zone_distance) or _zone_distance > 1.5:
            zone_retest_gate.update({
                "allowed": False, "status": "WAIT",
                "reason": "INDEPENDENT_SETUP_ENTRY_TOO_FAR_FROM_ORIGINAL_ZONE",
            })
            if decision_state == DecisionState.ENTRY_READY.value:
                decision_state = DecisionState.NO_CHASE.value
                decision_reason = zone_retest_gate["reason"]
    _intelligence = build_intelligence_decision(
        regime=reg.state, adx=_adx_value,
        continuation_probability=(float(cont.score) / 100.0 if getattr(cont, "score", None) is not None else None),
        liquidity_quality=("GOOD" if float(_liq_conf or 0) >= 65.0 else "ADEQUATE" if float(_liq_conf or 0) >= 50.0 else "UNKNOWN"),
        displacement_atr=_disp_atr,
        setup_type=decision.setup_type,
        sweep_confirmed=_sniper_evidence_matches_side(
            side, liq_name, liq_direction, context["structure"].get("mss"), bool(ob_ok or fvg_ok)
        ),
        mss_confirmed=(
            str(context["structure"].get("mss") or "").upper()
            == ("BULLISH_CHOCH" if side == "BUY" else "BEARISH_CHOCH")
        ),
        causal_zone_valid=bool(ob_ok or fvg_ok),
        bos_level=(context["structure"].get("swing_high") if side == "BUY" else context["structure"].get("swing_low")),
        reference_low=_zone_low, reference_high=_zone_high,
        volatility_atr=(_atr(closed) / float(context["price"]) * 100.0 if float(context["price"] or 0) > 0 else None),
        data_quality="VALID_CLOSED_CANDLES",
    ).to_dict()
    # Chart-pattern recognition is observational metadata based exclusively on
    # the validated closed-candle frame; it cannot authorize or submit orders.
    _intelligence["price_pattern"] = classify_price_pattern(
        closed.to_dict("records"), atr=_atr(closed)
    )
    watchlist_zones = _watchlist_zone_assessments(context, side, closed)
    # A zone may display ENTRY READY only when its identity matches the exact
    # zone already selected by the existing entry authority. Otherwise readiness
    # remains a symbol-level state and the zone stays observational.
    _golden_cross_selected = setup_name == "INSTITUTIONAL_GOLDEN_CROSS"
    if _golden_cross_selected:
        _authorized_zone_quality = (
            golden_cross.get("zone_quality")
            if isinstance(golden_cross.get("zone_quality"), dict) else {}
        )
        _authorized_zone = (
            golden_cross.get("zone")
            if isinstance(golden_cross.get("zone"), dict) else {}
        )
        _authorized_zone_id = str(
            _authorized_zone_quality.get("zone_id")
            or _authorized_zone.get("zone_id")
            or zone_retest_gate.get("zone_id")
            or ""
        )
        _readiness_zone = dict(_authorized_zone or {})
        _readiness_retest_data = (
            golden_cross.get("retest")
            if isinstance(golden_cross.get("retest"), dict) else {}
        )
        _readiness_cross_data = (
            golden_cross.get("cross")
            if isinstance(golden_cross.get("cross"), dict) else {}
        )
        _readiness_confirmations = (
            golden_cross.get("confirmations")
            if isinstance(golden_cross.get("confirmations"), dict) else {}
        )
        _authorized_zone_side = str(
            _authorized_zone.get("side") or golden_cross.get("side") or side
        ).upper()
    else:
        # Reversal and Continuation readiness must consume their own exact
        # zone/retest capability, never the unrelated EMA50/EMA100 snapshot.
        _authorized_zone_quality = (
            zone_retest_gate.get("zone_quality")
            if isinstance(zone_retest_gate.get("zone_quality"), dict) else {}
        )
        _authorized_zone = (
            zone_retest_gate.get("zone_identity")
            if isinstance(zone_retest_gate.get("zone_identity"), dict) else {}
        )
        _authorized_zone_id = str(
            zone_retest_gate.get("zone_id")
            or _authorized_zone_quality.get("zone_id")
            or _authorized_zone.get("zone_id")
            or ""
        )
        _readiness_zone = {
            **_authorized_zone,
            "zone_id": _authorized_zone_id,
            "low": zone_retest_gate.get("entry_zone_low", _authorized_zone.get("low")),
            "high": zone_retest_gate.get("entry_zone_high", _authorized_zone.get("high")),
            "side": _authorized_zone.get("side") or side,
            "status": _authorized_zone_quality.get("status", "UNKNOWN"),
            "quality_score": _authorized_zone_quality.get("score"),
        }
        _readiness_retest_data = {}
        _readiness_cross_data = {}
        _readiness_confirmations = {}
        _authorized_zone_side = str(_authorized_zone.get("side") or side).upper()

    _readiness_zone_id = str(_readiness_zone.get("zone_id") or _readiness_zone.get("id") or "")
    _readiness_distance = None
    try:
        if _readiness_zone.get("low") is not None and _readiness_zone.get("high") is not None:
            _readiness_distance = max(float(_readiness_zone["low"]) - float(context["price"]), 0.0,
                float(context["price"]) - float(_readiness_zone["high"])) / float(context["atr"])
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        _readiness_distance = None
    _decision_evidence = [str(item).lower() for item in (decision.evidence or ())]
    _retest_confirmed = _readiness_retest_data.get("confirmed")
    if _retest_confirmed is None:
        if _golden_cross_selected:
            _retest_confirmed = any(
                "retest" in item and ("confirmed" in item or "accepted" in item)
                for item in _decision_evidence
            )
        else:
            _retest_confirmed = bool(
                decision.retest_timestamp
                and int(decision.retest_timestamp) in {
                    int(value) for value in closed["timestamp"].tolist()
                }
            ) or any(
                "retest_confirmed:" in item
                or item.startswith(("post_mss_retest:", "pullback:"))
                for item in _decision_evidence
            )
    _rejection_confirmed = _readiness_retest_data.get("rejection_confirmed")
    if _rejection_confirmed is None:
        _rejection_confirmed = any(
            token in item
            for item in _decision_evidence
            for token in (
                "rejection_confirmed", "directional_trigger",
                "post_retest_trigger",
            )
        )
    _existing_authority = bool(
        decision_state == DecisionState.ENTRY_READY.value
        and _authorized_zone_id
        and _authorized_zone_id == _readiness_zone_id
        and _authorized_zone_side == str(side).upper()
    )
    _readiness_volume_confirmed = None
    if setup_name == "TREND_CONTINUATION_RETEST":
        _has_bos_evidence = any("BOS" in item.upper() for item in (decision.evidence or ()))
        if _has_bos_evidence:
            # The ContinuationEngine only advances beyond its BOS stage after
            # validating its own >=0.85 BOS-volume threshold.
            _readiness_volume_confirmed = decision.reason != "bos_volume_not_confirmed"
        elif decision.reason == "bos_volume_not_confirmed":
            _readiness_volume_confirmed = False
    _readiness_event_age_bars = (
        _readiness_cross_data.get("cross_age_bars")
        if _golden_cross_selected else None
    )
    if not _golden_cross_selected:
        try:
            _readiness_latest_ts = int(closed["timestamp"].iloc[-1])
            _readiness_origin_ts = int(decision.origin_timestamp)
            _readiness_event_age_bars = (
                (_readiness_latest_ts - _readiness_origin_ts)
                // int(TIMEFRAME_SECONDS * 1000)
                if _readiness_origin_ts > 0 and _readiness_latest_ts >= _readiness_origin_ts
                else 999
            )
        except (TypeError, ValueError, OverflowError, ZeroDivisionError):
            _readiness_event_age_bars = 999
    _readiness = evaluate_entry_readiness(
        setup_type=decision.setup_type,
        event_id=decision.event_id,
        cross=_readiness_cross_data if _golden_cross_selected else {},
        early_cross=early_cross if _golden_cross_selected else {},
        zone=_readiness_zone,
        retest_confirmed=_retest_confirmed if isinstance(_retest_confirmed, bool) else None,
        rejection_confirmed=_rejection_confirmed if isinstance(_rejection_confirmed, bool) else None,
        confirmations=_readiness_confirmations,
        adx=_adx_value, volume_ratio=context.get("volume_ratio"),
        volume_confirmed=_readiness_volume_confirmed,
        distance_atr=_readiness_distance,
        cross_age_bars=_readiness_event_age_bars,
        data_quality="VALID_CLOSED_CANDLES" if not closed.empty else "UNKNOWN",
        decision_state=decision_state, entry_authorized=_existing_authority,
    )
    for assessed_zone in watchlist_zones:
        assessed_zone["entry_authorized"] = bool(
            decision_state == DecisionState.ENTRY_READY.value
            and _authorized_zone_id
            and str(assessed_zone.get("zone_id") or "") == _authorized_zone_id
        )
        assessed_zone["opportunity_status"] = classify_watchlist_opportunity(
            assessed_zone, entry_state=decision_state, entry_side=side
        )
    result = {
        "symbol": canonical_symbol(symbol), "exchange_symbol": exchange_symbol(symbol),
        "side": side, "price": context["price"], "market_regime": reg.state,
        "regime_direction": reg.direction, "market_structure": context["structure"],
        "setup_type": (
            "EMA50_100_GOLDEN_CROSS"
            if setup_name == "INSTITUTIONAL_GOLDEN_CROSS"
            else "REVERSAL_ENGINE"
            if "REVERSAL" in setup_name
            else "TREND_CONTINUATION_ENGINE"
            if "CONTINUATION" in setup_name
            else "NONE"
        ),
        "decision_setup_type": decision.setup_type, "decision_state": decision_state,
        "decision_reason": decision_reason, "evidence": d.get("evidence", []),
        "rejection_reasons": d.get("rejection_reasons", []), "event_id": decision.event_id,
        "entry_readiness": decision_state,
        "entry_readiness_score": _readiness.get("score"),
        "entry_readiness_status": _readiness.get("status"),
        "entry_readiness_evidence": _readiness.get("evidence"),
        "entry_readiness_points": _readiness.get("points"),
        "entry_readiness_blockers": _readiness.get("blockers"),
        "entry_authorization": {
            "authorized": _existing_authority,
            "state": decision_state,
            "zone_id": _authorized_zone_id or None,
            "side": side,
            "source": "EXISTING_ENTRY_AUTHORITY",
        },
        "retest_timestamp": decision.retest_timestamp,
        "origin_timestamp": decision.origin_timestamp, "structural_stop": decision.structural_stop,
        "invalidation_level": decision.invalidation_level, "score": float(decision.score),
        "last_updated": time.time(), "last_update": time.time(), "data_quality": "VALID_CLOSED_CANDLES",
        "liquidity": {"event": liq_name, "direction": liq_direction, "level": getattr(liq, "level", None),
                      "confidence": getattr(liq, "confidence", 0), "reasons": list(getattr(liq, "reasons", []))},
        "order_block": ob, "order_block_state": ob_state, "fvg": fvg, "golden_zone": golden,
        "support_resistance": context.get("support_resistance", {"status": "UNKNOWN", "supports": [], "resistances": []}),
        "support_resistance_aligned": bool(context.get("support_resistance_aligned", False)),
        "volume_ratio": context["volume_ratio"], "volume_confirmed": context["volume_confirmed"],
        "market_intelligence": _intelligence,
        "trading_mode": _intelligence.get("mode", "UNCLASSIFIED"),
        "entry_behavior": _intelligence.get("entry_behavior", "WAIT_FOR_STRUCTURE"),
        "entry_behavior_confidence": float(_intelligence.get("confidence", 0.0) or 0.0),
        "entry_behavior_reasons": list(_intelligence.get("reason_codes") or []),
        "entry_zone_low": _intelligence.get("reference_low"),
        "entry_zone_high": _intelligence.get("reference_high"),
        "adx": float(_adx_value) if np.isfinite(_adx_value) else None,
        "early_cross": early_cross, "cross_event_id": early_cross.get("cross_event_id"),
        "golden_cross": golden_cross,
        "momentum_assessment": momentum_assessment,
        "momentum_score": momentum_assessment.get("score"),
        "momentum_grade": momentum_assessment.get("grade"),
        "golden_cross_event_id": (golden_cross.get("cross") or {}).get("cross_event_id"),
        "golden_cross_zone_quality": golden_cross.get("zone_quality"),
        "watchlist_zones": watchlist_zones,
        "watchlist_zone_assessment": {"status": "SCORED" if watchlist_zones else "NO_QUALIFIED_ZONE", "count": len(watchlist_zones)},
        "zone_retest_gate": zone_retest_gate,
        "zone_quality": _cross_zone_quality if setup_name == "EARLY_CROSS_CONTINUATION" else None,
        "trend_classification": (
            "🟢 STRONG BULLISH" if reg.direction == "BULLISH" and np.isfinite(_adx_value) and _adx_value >= 25
            else "🔴 STRONG BEARISH" if reg.direction == "BEARISH" and np.isfinite(_adx_value) and _adx_value >= 25
            else "🔵 HEALTHY PULLBACK" if any("retest" in str(ev).lower() or "pullback" in str(ev).lower() for ev in d.get("evidence", []))
            else "🟡 WEAK / EXHAUSTED" if np.isfinite(_adx_value) and _adx_value < 18
            else "⚪ RANGE / NO TRADE"
        ),
        "location_guard": location_guard, "location_context": location_context,
        "reversal": _decision_result(rev), "continuation": _decision_result(cont),
        "golden_cross_decision": _decision_result(_gc_decision),
        "strategy_decisions": {
            "reversal": _decision_result(rev),
            "trend_continuation": _decision_result(cont),
            "ema50_ema100_golden_cross": {
                **_decision_result(_gc_decision),
                "cross_state": _gc_state,
                "cross_reason": _gc_reason,
                "cross_event_id": str((golden_cross.get("cross") or {}).get("cross_event_id") or ""),
                "zone_quality": _gc_quality,
                "zone_id": str(
                    _gc_quality.get("zone_id")
                    or (golden_cross.get("zone") or {}).get("zone_id")
                    or ""
                ),
                "zone_event_id": str(golden_cross.get("zone_event_id") or ""),
            },
        },
        "selected_strategy": setup_name,
        "entry_status": decision_state,
        "icons": {
            "regime": "📈" if reg.direction == "BULLISH" else "📉" if reg.direction == "BEARISH" else "⚪",
            "structure": "🧭" if context["structure"].get("confirmed") else "⚪",
            "liquidity": "💧" if liq_name not in ("UNKNOWN", "NONE") else "⚪",
            "sweep": "🧲" if liq_name in ("SWEEP", "GRAB") else "⚪",
            "failed_auction": "🪤" if liq_name == "FAILED_AUCTION" else "⚪",
            "ob": "🧱" if ob_ok else "⚪", "fvg": "🟪" if fvg_ok else "⚪",
            "golden_zone": "🌟" if golden.get("state") == "GOLDEN_CONFLUENCE" else "🟨" if golden.get("score", 0) >= 35 else "⚪",
            "volume": "📊" if context["volume_confirmed"] else "⚪",
            "golden_cross": (
                "⛔" if str(golden_cross.get("state") or "").upper() in {"INVALIDATED", "EXPIRED"} else
                "🎯" if golden_cross.get("state") == "ENTRY_READY" else
                "⚡" if (golden_cross.get("cross") or {}).get("status") == "CONFIRMED" else "⚪"
            ),
            "momentum": (
                "🚀" if momentum_assessment.get("recommendation") == "EARLY_OPPORTUNITY" else
                "🟢" if momentum_assessment.get("grade") == "STRONG" else
                "🔵" if momentum_assessment.get("grade") == "MODERATE" else
                "🟡" if momentum_assessment.get("grade") == "NEUTRAL" else
                "🔴" if momentum_assessment.get("grade") == "WEAK" else "⚪"
            ),
            "early_cross": "⚡" if early_cross.get("status") == "ACCEPT" else "⚪",
            "setup": "🎯" if decision_state == DecisionState.ENTRY_READY.value else "👁",
            "pullback": "🔄" if any(any(token in str(ev).lower() for token in ("retest", "pullback", "micro_pullback")) for ev in decision.evidence) else "⚪",
            "stop": "🛑" if decision.structural_stop else "⚪",
            "status": "✅" if decision_state == DecisionState.ENTRY_READY.value else "🟡" if decision_state.startswith("WAITING") or decision_state == "NO_CHASE" else "⚪",
        },
    }
    # Canonical strategy identity is analytical metadata only. The existing
    # UnifiedEntryAuthority and execute_entry path remain the sole execution
    # path and keep their native setup identities for compatibility.
    result = normalize_analysis(result)
    result["strategy_candidate"] = result.get("strategy")
    result["entry_readiness"] = result.get("opportunity_state")
    _gc_zone = golden_cross.get("zone") if isinstance(golden_cross.get("zone"), dict) else {}
    _gc_quality = golden_cross.get("zone_quality") if isinstance(golden_cross.get("zone_quality"), dict) else {}
    _gc_state = str(golden_cross.get("state") or "NEAR_SETUP")
    _gc_reason = str(golden_cross.get("reason") or "")
    result["institutional_zone"] = {
        "label": "BUY DEMAND ZONE" if side == "BUY" else "SELL SUPPLY ZONE",
        "side": side, "low": _gc_zone.get("low"), "high": _gc_zone.get("high"),
        "quality_score": _gc_quality.get("score"),
        "classification": _gc_quality.get("classification"),
        "retest_status": "CONFIRMED" if (golden_cross.get("retest") or {}).get("confirmed") else _gc_state,
        "invalidation_status": "INVALIDATED" if _gc_state in {"INVALIDATED", "EXPIRED"} else "VALID",
        "invalidation_reason": _gc_reason if _gc_state in {"INVALIDATED", "EXPIRED"} else "",
        "color": (
            "#475569" if _gc_state in {"INVALIDATED", "EXPIRED"} else
            "#14532d" if side == "BUY" and _gc_quality.get("status") == "VALID"
                and int(_gc_quality.get("score", 0) or 0) >= 70
                and "STRONG" in str(_gc_quality.get("classification") or "").upper() else
            "#7f1d1d" if side == "SELL" and _gc_quality.get("status") == "VALID"
                and int(_gc_quality.get("score", 0) or 0) >= 70
                and "STRONG" in str(_gc_quality.get("classification") or "").upper() else
            "#854d0e" if _gc_quality.get("status") == "VALID"
                and int(_gc_quality.get("score", 0) or 0) >= 50 else "#475569"
        ),
        "zone_event_id": golden_cross.get("zone_event_id"),
    }
    return result



def _best_watchlist_zone(row: Dict[str, Any], side: str) -> Dict[str, Any]:
    """Return the highest-ranked assessed zone; never fabricate a numeric score."""
    candidates = [
        item for item in (row.get("watchlist_zones") or [])
        if isinstance(item, dict) and str(item.get("side") or "").upper() == side
    ]
    if candidates:
        selected = max(candidates, key=lambda item: (
            str(item.get("invalidation_status") or "").upper() != "INVALIDATED",
            int(item.get("quality_score", 0) or 0),
            -float(item.get("distance_atr") if item.get("distance_atr") is not None else 999.0),
        ))
        selected = dict(selected)
        try:
            score = float(selected.get("quality_score"))
        except (TypeError, ValueError, OverflowError):
            score = float("nan")
        classification = str(selected.get("classification") or "").upper()
        invalid = str(selected.get("invalidation_status") or "").upper() in {"INVALIDATED", "EXPIRED"}
        strong = not invalid and np.isfinite(score) and score >= 70 and "STRONG" in classification
        moderate = not invalid and np.isfinite(score) and score >= 50
        selected["color"] = (
            "#475569" if invalid else
            "#14532d" if strong and side == "BUY" else
            "#7f1d1d" if strong and side == "SELL" else
            "#854d0e" if moderate else "#475569"
        )
        return selected
    legacy = row.get("institutional_zone") if isinstance(row.get("institutional_zone"), dict) else {}
    if legacy and legacy.get("quality_score") is not None:
        return dict(legacy)
    return {
        "label": "BUY DEMAND / ORDER BLOCK" if side == "BUY" else "SELL SUPPLY / ORDER BLOCK",
        "side": side, "low": None, "high": None, "quality_score": None,
        "classification": "UNRATED", "retest_status": "UNKNOWN",
        "invalidation_status": "UNKNOWN", "invalidation_reason": "no_assessable_zone",
        "color": "#475569", "warnings": ["No valid directional zone data available"],
    }


def analyze_symbol_both(symbol: str, frame: pd.DataFrame, now_ms: Optional[int] = None,
                        side_hints: Optional[List[str]] = None) -> Dict[str, Any]:
    # Always test both hypotheses. RF/Scanner direction is a ranking hint only.
    hints = {str(v).upper() for v in (side_hints or []) if str(v).upper() in {"BUY", "SELL"}}
    results = [analyze_symbol(symbol, side, frame, now_ms=now_ms) for side in ("BUY", "SELL")]
    ready = [row for row in results if row.get("decision_state") == DecisionState.ENTRY_READY.value]
    if len(ready) > 1:
        selected = dict(max(ready, key=lambda row: (float(row.get("score", 0) or 0), float((row.get("golden_zone") or {}).get("score", 0) or 0))))
        selected.update({"decision_state": DecisionState.REJECTED.value, "entry_status": DecisionState.REJECTED.value,
                         "decision_reason": "conflicting_opposing_setups_require_resolution",
                         "rejection_reason": "conflicting_opposing_setups_require_resolution",
                         "rejection_reasons": ["both_buy_and_sell_hypotheses_entry_ready"],
                         "conflicting_directions": [row.get("side") for row in ready],
                         "structural_stop": None, "event_id": None,
                         "icons": {**(selected.get("icons") or {}), "status": "⛔", "setup": "⚠️", "stop": "⚪"}})
    else:
        selected = dict(max(results, key=lambda row: (_decision_priority(row), row.get("side") in hints)))
    buy_row = next((r for r in results if r.get("side") == "BUY"), {})
    sell_row = next((r for r in results if r.get("side") == "SELL"), {})
    selected["watchlist_zones"] = (
        list(buy_row.get("watchlist_zones") or [])
        + list(sell_row.get("watchlist_zones") or [])
    )
    def _zone(row, side):
        return _best_watchlist_zone(row if isinstance(row, dict) else {}, side)
    selected["strongest_buy_zone"] = _zone(next((r for r in results if r.get("side") == "BUY"), {}), "BUY")
    selected["strongest_sell_zone"] = _zone(next((r for r in results if r.get("side") == "SELL"), {}), "SELL")
    selected["watchlist_zone_labels"] = {
        "buy": selected["strongest_buy_zone"]["label"],
        "sell": selected["strongest_sell_zone"]["label"],
        "colors": {"buy": "#14532d", "sell": "#7f1d1d"},
    }
    selected["side_hints"] = sorted(hints)
    selected["side_hint_used_as_gate"] = False
    selected["side_analyses"] = {
        row.get("side"): {
            "state": row.get("decision_state"),
            "setup": row.get("decision_setup_type"),
            "score": row.get("score"),
            "reason": row.get("decision_reason"),
            "event_id": row.get("event_id"),
            "structural_stop": row.get("structural_stop"),
            "strategy_decisions": row.get("strategy_decisions") or {},
        }
        for row in results
    }
    return selected

def update_unified_watchlist(memory: Dict[str, Any], fetch_frame,
                             max_items: int = 150, batch_size: int = 24, enrich=None) -> Dict[str, Dict[str, Any]]:
    """Rotate all discovery sources in bounded batches and analyze both BUY/SELL."""
    out = memory.setdefault("watchlist", {})
    items = merge_candidates(memory)
    # Quarantine a rejected setup for its analyzed closed-candle identity. A fresh
    # candle creates a new identity and can be evaluated; stale repeats cannot churn.
    rejected_setups = memory.setdefault("watchlist_rejections", {})
    now = time.time()
    for rejected_key, rejected_value in list(rejected_setups.items()):
        if not isinstance(rejected_value, dict) or float(rejected_value.get("until", 0) or 0) <= now:
            rejected_setups.pop(rejected_key, None)

    def _setup_identity(symbol_key, candidate):
        event = candidate.get("latest_closed_timestamp") or candidate.get("cross_event_id") or candidate.get("event_id")
        return f"{symbol_key}:{event}" if event is not None else symbol_key

    items = {
        key: item for key, item in items.items()
        if _setup_identity(key, item) not in rejected_setups
    }
    memory["unified_watchlist_suppressed_count"] = max(0, len(merge_candidates(memory)) - len(items))

    def candidate_rank(pair):
        key, item = pair
        prior = out.get(key, {}) if isinstance(out.get(key), dict) else {}
        def rank_number(value, default=0.0):
            try:
                number = float(value)
                return number if np.isfinite(number) else default
            except (TypeError, ValueError, OverflowError):
                return default
        state_bonus = {"ENTRY_READY": 3.0, "WAITING_FOR_RETEST": 2.4,
                       "WAITING_FOR_CONFIRMATION": 1.8, "NO_CHASE": 1.0,
                       "SHADOW_ONLY": 0.25}.get(str(prior.get("decision_state", "")), 0.0)
        golden = prior.get("golden_zone") if isinstance(prior.get("golden_zone"), dict) else {}
        golden_score = max(0.0, min(100.0, rank_number(golden.get("score")))) / 100.0
        ob = prior.get("order_block") if isinstance(prior.get("order_block"), dict) else {}
        ob_distance = rank_number(ob.get("distance_atr"), 999.0)
        ob_near = max(0.0, 1.0 - min(1.5, max(0.0, ob_distance)) / 1.5)
        liq = prior.get("liquidity") if isinstance(prior.get("liquidity"), dict) else {}
        liquidity_quality = max(0.0, min(1.0, rank_number(liq.get("confidence")) / 100.0))
        analysis_priority = max(0.0, min(100.0, rank_number(prior.get("analysis_priority_score")))) / 100.0
        discovery_score = max(0.0, min(100.0, rank_number(item.get("score")))) / 100.0
        updated = rank_number(prior.get("last_update", prior.get("last_updated", 0)))
        freshness = max(0.0, 1.0 - max(0.0, time.time() - updated) / 1800.0) if updated else 0.0
        # Re-rank using actual structural confluence/proximity from the previous analysis,
        # while rotating all symbols to prevent low-ranked candidates starving forever.
        priority = (state_bonus + 0.9 * golden_score + 0.55 * ob_near
                    + 0.35 * liquidity_quality + 0.45 * analysis_priority
                    + 0.30 * discovery_score + 0.20 * freshness)
        return (priority, state_bonus, golden_score, float(item.get("score", 0) or 0), key)
    ordered = sorted(items.items(), key=candidate_rank, reverse=True)
    if not ordered:
        memory["unified_watchlist_last_update"] = time.time()
        return out
    limit = min(max(1, int(max_items)), len(ordered))
    candidates = ordered[:limit]
    cursor = int(memory.get("unified_watchlist_cursor", 0)) % len(candidates)
    count = min(max(1, int(batch_size)), len(candidates))
    selected = [candidates[(cursor + i) % len(candidates)] for i in range(count)]
    memory["unified_watchlist_cursor"] = (cursor + count) % len(candidates)
    for key, candidate in selected:
        try:
            frame = fetch_frame(candidate["exchange_symbol"])
        except Exception as exc:
            frame = None
            fetch_error = f"data_fetch_error:{type(exc).__name__}"
        else:
            fetch_error = "missing_or_invalid_market_data" if frame is None else None
        if frame is None:
            previous = out.get(key, {}) if isinstance(out.get(key), dict) else {}
            unavailable_since = float(previous.get("data_unavailable_since", 0) or time.time())
            best = {
                **previous,
                "symbol": key,
                "exchange_symbol": candidate["exchange_symbol"],
                "side": previous.get("side", "UNKNOWN"),
                "decision_state": DecisionState.WAITING_FOR_CONFIRMATION.value,
                "entry_status": "WAITING_FOR_CONFIRMATION",
                "event_id": None,
                "structural_stop": None,
                "decision_reason": fetch_error or "market_data_unavailable",
                "rejection_reasons": [fetch_error or "market_data_unavailable"],
                "data_quality": "DATA_UNAVAILABLE",
                "data_unavailable_since": unavailable_since,
                "last_update": time.time(),
                "icons": {**(previous.get("icons") or {}), "status": "🟡"},
            }
        else:
            results = [analyze_symbol(candidate["exchange_symbol"], side, frame) for side in ("BUY", "SELL")]
            for result in results:
                if enrich is not None:
                    try:
                        enriched = enrich(frame, result.get("side"), result)
                        if isinstance(enriched, dict): result.update(enriched)
                    except Exception as exc:
                        result["gpp_engine_diagnostics"] = {"status": "PARTIAL", "reason": f"{type(exc).__name__}:{str(exc)[:100]}"}
                result["source"] = candidate.get("source", "discovery")
                result["sources"] = list(candidate.get("sources", []))
                result["discovery_score"] = candidate.get("score", 0)
                result["side_hints"] = list(candidate.get("sides", []))
            ready = [row for row in results if row.get("decision_state") == DecisionState.ENTRY_READY.value]
            if len(ready) > 1:
                best = dict(max(ready, key=lambda row: (float(row.get("score", 0) or 0), float((row.get("golden_zone") or {}).get("score", 0) or 0))))
                best.update({"decision_state": DecisionState.REJECTED.value, "entry_status": DecisionState.REJECTED.value,
                             "decision_reason": "conflicting_opposing_setups_require_resolution",
                             "rejection_reasons": ["both_buy_and_sell_hypotheses_entry_ready"],
                             "conflicting_directions": [row.get("side") for row in ready],
                             "structural_stop": None, "event_id": None,
                             "icons": {**(best.get("icons") or {}), "status": "⛔", "setup": "⚠️", "stop": "⚪"}})
            else:
                hints = set(candidate.get("sides", []))
                best = dict(max(results, key=lambda row: (_decision_priority(row), row.get("side") in hints)))
                best["side_hint_used_as_gate"] = False
                best["side_selection_reason"] = "both_directions_analyzed; discovery_side_is_soft_hint"
            buy_row = next((r for r in results if r.get("side") == "BUY"), {})
            sell_row = next((r for r in results if r.get("side") == "SELL"), {})
            best["watchlist_zones"] = (
                list(buy_row.get("watchlist_zones") or [])
                + list(sell_row.get("watchlist_zones") or [])
            )
            def _zone(row, side):
                return _best_watchlist_zone(row if isinstance(row, dict) else {}, side)
            best["strongest_buy_zone"] = _zone(next((r for r in results if r.get("side") == "BUY"), {}), "BUY")
            best["strongest_sell_zone"] = _zone(next((r for r in results if r.get("side") == "SELL"), {}), "SELL")
            best["watchlist_zone_labels"] = {
                "buy": best["strongest_buy_zone"]["label"], "sell": best["strongest_sell_zone"]["label"],
                "colors": {"buy": "#14532d", "sell": "#7f1d1d"},
            }
            best["side_analyses"] = {
                row.get("side"): {"state": row.get("decision_state"), "setup": row.get("decision_setup_type"),
                                  "score": row.get("score"), "reason": row.get("decision_reason"),
                                  "event_id": row.get("event_id"), "structural_stop": row.get("structural_stop"),
                                  "trend_support": (row.get("institutional_trend") or {}).get("supporting_check")}
                for row in results
            }
        previous = out.get(key, {})
        if frame is not None:
            best.pop("data_unavailable_since", None)
            best["last_successful_analysis_at"] = time.time()
        else:
            best["data_unavailable_since"] = float(
                previous.get("data_unavailable_since", best.get("data_unavailable_since", time.time())) or time.time()
            )
            best["last_successful_analysis_at"] = previous.get("last_successful_analysis_at")
        best["first_seen"] = previous.get("first_seen", time.time())
        best["discovery_sources"] = list(candidate.get("sources", []))
        best["discovery_score"] = float(candidate.get("score", 0) or 0)
        best["analysis_priority_score"] = round(_decision_priority(best)[0] * 10
            + float(best.get("score", 0) or 0) * 0.25
            + float((best.get("golden_zone") or {}).get("score", 0) or 0) * 0.15, 2)
        identity = _setup_identity(key, candidate)
        if best.get("decision_state") in {
            DecisionState.REJECTED.value, DecisionState.INVALIDATED.value, DecisionState.EXPIRED.value,
        }:
            rejected_setups[identity] = {
                "until": time.time() + 1800.0,
                "state": best.get("decision_state"),
                "reason": best.get("decision_reason"),
                "rejected_at": time.time(),
            }
        else:
            rejected_setups.pop(identity, None)
        out[key] = {**previous, **best}
    now = time.time()
    protected = {"ENTRY_READY", "WAITING_FOR_RETEST", "WAITING_FOR_CONFIRMATION", "NO_CHASE"}
    for key, value in list(out.items()):
        unavailable_since = float(value.get("data_unavailable_since", 0) or 0)
        age = now - float(value.get("last_update", value.get("last_updated", now)) or now)
        unavailable_age = now - unavailable_since if unavailable_since > 0 else 0.0
        terminal = value.get("decision_state") in {
            DecisionState.REJECTED.value, DecisionState.INVALIDATED.value, DecisionState.EXPIRED.value,
        }
        if terminal or (unavailable_age > 1800) or (age > 1800 and value.get("decision_state") not in protected):
            out.pop(key, None)
    memory["unified_watchlist_last_update"] = now
    memory["unified_watchlist_last_batch_count"] = len(selected)
    memory["unified_watchlist_source_count"] = len(items)

    # Global comparison across the existing 20-40 discovery universe. Only
    # fully analyzed Golden Cross candidates enter the ranked shortlist; discovery
    # score alone can never make a row executable.
    def _cross_rank(row):
        golden = row.get("golden_cross") if isinstance(row.get("golden_cross"), dict) else {}
        quality = golden.get("zone_quality") if isinstance(golden.get("zone_quality"), dict) else {}
        cross = golden.get("cross") if isinstance(golden.get("cross"), dict) else {}
        confirmations = golden.get("confirmations") if isinstance(golden.get("confirmations"), dict) else {}
        liquidity = row.get("liquidity") if isinstance(row.get("liquidity"), dict) else {}
        def number(value, default=0.0):
            try:
                result = float(value)
                return result if np.isfinite(result) else default
            except (TypeError, ValueError, OverflowError):
                return default
        quality_score = max(0.0, min(100.0, number(quality.get("score"))))
        discovery = max(0.0, min(100.0, number(row.get("discovery_score"))))
        volume = max(0.0, min(3.0, number(golden.get("volume_ratio"))))
        adx = max(0.0, min(50.0, number(golden.get("adx"))))
        liquidity_score = max(0.0, min(100.0, number(liquidity.get("confidence"))))
        ready = row.get("decision_state") == DecisionState.ENTRY_READY.value
        confirmation_ratio = (
            sum(bool(confirmations.get(key)) for key in ("macd", "tsi", "adx", "volume", "momentum")) / 5.0
            if confirmations else 0.0
        )
        # Institutional zone quality and actual confirmations dominate;
        # discovery score is only a small tie-breaker.
        score = (quality_score * 0.50 + confirmation_ratio * 100.0 * 0.15
                 + min(100.0, volume * 50.0) * 0.10
                 + min(100.0, adx * 2.0) * 0.10 + liquidity_score * 0.10
                 + discovery * 0.05 + (10.0 if ready else 0.0))
        return round(score, 4)

    eligible = []
    for symbol_key, row in out.items():
        if not isinstance(row, dict) or str(row.get("decision_setup_type") or row.get("setup_type") or "").upper() != "INSTITUTIONAL_GOLDEN_CROSS":
            continue
        golden = row.get("golden_cross") if isinstance(row.get("golden_cross"), dict) else {}
        if golden.get("state") not in {"ENTRY_READY", "RETEST_CONFIRMED", "WAITING_FOR_RETEST"}:
            continue
        rank_score = _cross_rank(row)
        row["watchlist_cross_rank_score"] = rank_score
        eligible.append((rank_score, symbol_key, row))
    eligible.sort(key=lambda item: (item[0], item[1]), reverse=True)
    shortlist_size = min(10, len(eligible))
    shortlist = []
    for rank, (rank_score, symbol_key, row) in enumerate(eligible[:shortlist_size], start=1):
        row["watchlist_cross_rank"] = rank
        row["watchlist_cross_shortlisted"] = True
        shortlist.append({"symbol": symbol_key, "side": row.get("side"),
                          "rank": rank, "score": rank_score,
                          "state": row.get("decision_state"),
                          "event_id": row.get("event_id")})
    shortlist_symbols = {item["symbol"] for item in shortlist}
    for symbol_key, row in out.items():
        if isinstance(row, dict) and str(row.get("decision_setup_type") or row.get("setup_type") or "").upper() == "INSTITUTIONAL_GOLDEN_CROSS":
            row["watchlist_cross_shortlisted"] = symbol_key in shortlist_symbols
            if symbol_key not in shortlist_symbols:
                row.pop("watchlist_cross_rank", None)
                row.pop("watchlist_cross_rank_score", None)
    memory["watchlist_golden_cross_shortlist"] = shortlist
    memory["watchlist_golden_cross_shortlist_updated_at"] = now
    memory["watchlist_golden_cross_candidate_count"] = len(eligible)
    return out
