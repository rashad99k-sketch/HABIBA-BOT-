"""Closed-candle institutional momentum entry gate."""
from __future__ import annotations
import math
from typing import Any, Dict

def _finite(value: Any) -> bool:
    try: return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError): return False

def evaluate_institutional_momentum_gate(frame: Any, side: str, setup_type: str, *, adx_min: float = 18.0) -> Dict[str, Any]:
    """Require directional MACD+TSI and ADX; EMA50/100 applies to continuation only.

    Input must be a validated, completed-candle M15 frame. Reversal setups are
    not forced to inherit the continuation EMA regime.
    """
    direction, setup = str(side or "").upper(), str(setup_type or "").upper()
    out = {"valid": False, "allowed": False, "side": direction, "setup_type": setup,
           "reason": "invalid_or_insufficient_data"}
    if direction not in {"BUY", "SELL"} or frame is None or not hasattr(frame, "columns"): return out
    required = {"open", "high", "low", "close", "volume"}
    if not required.issubset(set(frame.columns)) or len(frame) < 110: return out
    try:
        import pandas as pd
        d = frame.copy()
        for c in required: d[c] = pd.to_numeric(d[c], errors="coerce")
        d = d.dropna(subset=list(required))
        if len(d) < 110: return out
        close, high, low = d.close.astype(float), d.high.astype(float), d.low.astype(float)
        ema50, ema100 = close.ewm(span=50, adjust=False).mean(), close.ewm(span=100, adjust=False).mean()
        macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
        macd_signal, hist = macd.ewm(span=9, adjust=False).mean(), macd - macd.ewm(span=9, adjust=False).mean()
        delta = close.diff()
        smooth = delta.ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
        abs_smooth = delta.abs().ewm(span=25, adjust=False).mean().ewm(span=13, adjust=False).mean()
        tsi = 100.0 * smooth / abs_smooth.replace(0, float("nan"))
        tsi_signal = tsi.ewm(span=7, adjust=False).mean()  # Image spec: TSI 25,13,7
        tr = pd.concat([high-low, (high-close.shift()).abs(), (low-close.shift()).abs()], axis=1).max(axis=1)
        up, down = high.diff(), -low.diff()
        plus = up.where((up > down) & (up > 0), 0.0).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
        minus = down.where((down > up) & (down > 0), 0.0).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
        atr = tr.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
        pdi, mdi = 100*plus/atr.replace(0, float("nan")), 100*minus/atr.replace(0, float("nan"))
        dx = 100*(pdi-mdi).abs()/(pdi+mdi).replace(0, float("nan"))
        adx = dx.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
        vals = [ema50.iloc[-1], ema100.iloc[-1], ema50.iloc[-2], ema100.iloc[-2], macd.iloc[-1],
                macd_signal.iloc[-1], hist.iloc[-1], hist.iloc[-2], tsi.iloc[-1], tsi_signal.iloc[-1],
                tsi.iloc[-2], adx.iloc[-1]]
        if not all(_finite(v) for v in vals):
            out["reason"] = "non_finite_indicator_values"; return out
        buy = direction == "BUY"
        ema_ok = (ema50.iloc[-1] > ema100.iloc[-1] and ema50.iloc[-1] > ema50.iloc[-2] and ema100.iloc[-1] >= ema100.iloc[-2]) if buy else (ema50.iloc[-1] < ema100.iloc[-1] and ema50.iloc[-1] < ema50.iloc[-2] and ema100.iloc[-1] <= ema100.iloc[-2])
        macd_ok = (macd.iloc[-1] > macd_signal.iloc[-1] and hist.iloc[-1] > 0 and hist.iloc[-1] >= hist.iloc[-2]) if buy else (macd.iloc[-1] < macd_signal.iloc[-1] and hist.iloc[-1] < 0 and hist.iloc[-1] <= hist.iloc[-2])
        tsi_ok = (tsi.iloc[-1] > tsi_signal.iloc[-1] and tsi.iloc[-1] > 0 and tsi.iloc[-1] > tsi.iloc[-2]) if buy else (tsi.iloc[-1] < tsi_signal.iloc[-1] and tsi.iloc[-1] < 0 and tsi.iloc[-1] < tsi.iloc[-2])
        adx_value, adx_ok = float(adx.iloc[-1]), float(adx.iloc[-1]) >= float(adx_min)
        ema_required = "CONTINUATION" in setup or "TREND" in setup
        failures = []
        if ema_required and not ema_ok: failures.append("M15_EMA50_EMA100_REGIME_MISALIGNED")
        if not macd_ok: failures.append("MACD_DIRECTION_NOT_CONFIRMED")
        if not tsi_ok: failures.append("TSI_DIRECTION_NOT_CONFIRMED")
        if not adx_ok: failures.append("ADX_BELOW_18")
        allowed = macd_ok and tsi_ok and adx_ok and (ema_ok or not ema_required)
        out.update({"valid": True, "allowed": bool(allowed), "reason": "DIRECTIONAL_MOMENTUM_CONFIRMED" if allowed else "|".join(failures),
                    "ema50": float(ema50.iloc[-1]), "ema100": float(ema100.iloc[-1]), "ema_aligned": bool(ema_ok),
                    "ema_required": bool(ema_required), "macd": float(macd.iloc[-1]), "macd_signal": float(macd_signal.iloc[-1]),
                    "macd_hist": float(hist.iloc[-1]), "macd_aligned": bool(macd_ok), "tsi": float(tsi.iloc[-1]),
                    "tsi_signal": float(tsi_signal.iloc[-1]), "tsi_aligned": bool(tsi_ok), "adx": adx_value,
                    "adx_min": float(adx_min), "closed_candle_only": True, "failures": failures})
        return out
    except Exception as exc:
        out["reason"], out["error_type"] = "indicator_calculation_error", type(exc).__name__
        return out
