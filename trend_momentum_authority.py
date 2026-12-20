"""Fail-closed M15 trend/momentum authority for entries and loss protection."""
from __future__ import annotations
import math
from typing import Any, Dict
import pandas as pd

MIN_CLOSED_BARS = 110
EMA_FAST, EMA_SLOW = 50, 100
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
TSI_LONG, TSI_SHORT, TSI_SIGNAL = 25, 13, 7

def _result(status: str, reason: str, **fields: Any) -> Dict[str, Any]:
    return {"status": status, "reason": reason, **fields}

def _finite(value: Any) -> bool:
    try: return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError): return False

def _tsi(close: pd.Series):
    momentum = close.diff()
    sm = momentum.ewm(span=TSI_LONG, adjust=False).mean().ewm(span=TSI_SHORT, adjust=False).mean()
    sa = momentum.abs().ewm(span=TSI_LONG, adjust=False).mean().ewm(span=TSI_SHORT, adjust=False).mean()
    tsi = 100.0 * sm / sa.replace(0.0, float("nan"))
    return tsi, tsi.ewm(span=TSI_SIGNAL, adjust=False).mean()

def calculate_authority_indicators(frame: Any) -> Dict[str, Any]:
    """Calculate the canonical indicators from an already validated closed frame."""
    if not isinstance(frame, pd.DataFrame) or "close" not in frame.columns:
        return {"status": "WAIT", "reason": "M15_CLOSED_DATA_UNAVAILABLE"}
    close = pd.to_numeric(frame["close"], errors="coerce").dropna()
    if len(close) < MIN_CLOSED_BARS:
        return {"status": "WAIT", "reason": "INSUFFICIENT_M15_CLOSED_HISTORY", "bars": int(len(close)), "required": MIN_CLOSED_BARS}
    if not close.map(_finite).all() or (close <= 0).any():
        return {"status": "WAIT", "reason": "INVALID_M15_CLOSE_VALUES", "bars": int(len(close))}
    ema50 = close.ewm(span=EMA_FAST, adjust=False).mean()
    ema100 = close.ewm(span=EMA_SLOW, adjust=False).mean()
    macd = close.ewm(span=MACD_FAST, adjust=False).mean() - close.ewm(span=MACD_SLOW, adjust=False).mean()
    macd_signal = macd.ewm(span=MACD_SIGNAL, adjust=False).mean()
    histogram = macd - macd_signal
    tsi, tsi_signal = _tsi(close)
    values = [ema50.iloc[-1], ema50.iloc[-6], ema100.iloc[-1], close.iloc[-1], macd.iloc[-1], macd_signal.iloc[-1], histogram.iloc[-1], histogram.iloc[-2], tsi.iloc[-1], tsi_signal.iloc[-1], tsi.iloc[-2]]
    if not all(_finite(v) for v in values):
        return {"status": "WAIT", "reason": "M15_INDICATOR_WARMUP_OR_INVALID", "bars": int(len(close))}
    return {"status":"OK", "reason":"INDICATORS_VALID", "bars":int(len(close)), "close":float(close.iloc[-1]), "ema50":float(ema50.iloc[-1]), "ema50_prev":float(ema50.iloc[-6]), "ema100":float(ema100.iloc[-1]), "macd":float(macd.iloc[-1]), "macd_signal":float(macd_signal.iloc[-1]), "histogram":float(histogram.iloc[-1]), "histogram_prev":float(histogram.iloc[-2]), "tsi":float(tsi.iloc[-1]), "tsi_signal":float(tsi_signal.iloc[-1]), "tsi_prev":float(tsi.iloc[-2])}

def evaluate_trend_momentum_gate(frame: Any, side: str) -> Dict[str, Any]:
    """Authorize only when M15 EMA50/100, MACD and TSI support the side."""
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}: return _result("REJECT", "INVALID_ENTRY_SIDE")
    ind = calculate_authority_indicators(frame)
    if ind.get("status") != "OK": return _result(ind.get("status", "WAIT"), ind.get("reason", "M15_INDICATOR_WARMUP_OR_INVALID"), **{k:v for k,v in ind.items() if k not in {"status","reason"}})
    e50,e50p,e100,close = (ind[k] for k in ("ema50","ema50_prev","ema100","close"))
    macd,ms,hist,tsi,ts,tsip = (ind[k] for k in ("macd","macd_signal","histogram","tsi","tsi_signal","tsi_prev"))
    if direction == "BUY":
        trend_aligned, trend_opposed = e50 > e100 and e50 > e50p and close > e50, e50 < e100 and e50 < e50p and close < e50
        macd_support, macd_opposed = macd > ms and hist > 0, macd < ms and hist < 0
        tsi_support, tsi_opposed = tsi > ts and tsi > 0 and tsi > tsip, tsi < ts and tsi < 0 and tsi < tsip
    else:
        trend_aligned, trend_opposed = e50 < e100 and e50 < e50p and close < e50, e50 > e100 and e50 > e50p and close > e50
        macd_support, macd_opposed = macd < ms and hist < 0, macd > ms and hist > 0
        tsi_support, tsi_opposed = tsi < ts and tsi < 0 and tsi < tsip, tsi > ts and tsi > 0 and tsi > tsip
    diag = {"side":direction,"trend":"ALIGNED" if trend_aligned else "OPPOSED" if trend_opposed else "UNCONFIRMED","ema50":round(e50,10),"ema100":round(e100,10),"macd":"SUPPORTING" if macd_support else "OPPOSING" if macd_opposed else "WAITING","macd_histogram":round(hist,10),"tsi":"SUPPORTING" if tsi_support else "OPPOSING" if tsi_opposed else "WAITING","tsi_value":round(tsi,6),"bars":ind["bars"]}
    if trend_opposed: return _result("REJECT", "M15_PRIMARY_TREND_OPPOSES_ENTRY", **diag)
    if not trend_aligned: return _result("WAIT", "M15_PRIMARY_TREND_NOT_CONFIRMED", **diag)
    if macd_opposed or tsi_opposed: return _result("REJECT", "MACD_OR_TSI_OPPOSES_ENTRY", **diag)
    if not macd_support or not tsi_support: return _result("WAIT", "MACD_AND_TSI_NOT_BOTH_SUPPORTING", **diag)
    return _result("ACCEPT", "M15_TREND_MACD_TSI_ALIGNED", **diag)

def evaluate_loss_reversal(frame: Any, side: str) -> Dict[str, Any]:
    """Detect both MACD and TSI reversing against a position on closed M15 bars."""
    direction = str(side or "").strip().upper()
    if direction not in {"BUY", "SELL"}: return _result("REJECT", "INVALID_POSITION_SIDE")
    ind = calculate_authority_indicators(frame)
    if ind.get("status") != "OK": return _result(ind.get("status", "WAIT"), ind.get("reason", "M15_INDICATOR_WARMUP_OR_INVALID"), **{k:v for k,v in ind.items() if k not in {"status","reason"}})
    if direction == "BUY":
        macd_ok = ind["macd"] < ind["macd_signal"] and ind["histogram"] < 0
        tsi_ok = ind["tsi"] < ind["tsi_signal"] and ind["tsi"] < 0
    else:
        macd_ok = ind["macd"] > ind["macd_signal"] and ind["histogram"] > 0
        tsi_ok = ind["tsi"] > ind["tsi_signal"] and ind["tsi"] > 0
    accepted = macd_ok and tsi_ok
    return _result("ACCEPT" if accepted else "WAIT", "MACD_TSI_CONFIRMED_LOSS_REVERSAL" if accepted else "MACD_TSI_REVERSAL_NOT_CONFIRMED", side=direction, macd="REVERSING" if macd_ok else "NOT_CONFIRMED", tsi="REVERSING" if tsi_ok else "NOT_CONFIRMED", bars=ind["bars"], histogram=ind["histogram"], tsi_value=ind["tsi"])
