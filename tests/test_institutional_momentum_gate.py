import numpy as np
import pandas as pd
from institutional_momentum_gate import evaluate_institutional_momentum_gate

def frame(values):
    c = pd.Series(values, dtype=float)
    prev = c.shift(1).fillna(c.iloc[0])
    return pd.DataFrame({"open":prev,"high":pd.concat([c,prev],axis=1).max(axis=1)+0.5,
                         "low":pd.concat([c,prev],axis=1).min(axis=1)-0.5,
                         "close":c,"volume":1000.0})

def test_missing_history_fails_closed():
    assert not evaluate_institutional_momentum_gate(frame([1,2,3]),"BUY","TREND_CONTINUATION_RETEST")["allowed"]

def test_buy_and_sell_direction_are_mirrored():
    x=np.arange(180)
    up=frame(np.linspace(100,160,180)+2*np.sin(x/3+4.0))
    down=frame(np.linspace(160,100,180)-2*np.sin(x/3+4.0))
    buy=evaluate_institutional_momentum_gate(up,"BUY","TREND_CONTINUATION_RETEST")
    sell=evaluate_institutional_momentum_gate(down,"SELL","TREND_CONTINUATION_RETEST")
    assert buy["valid"] and buy["allowed"]
    assert sell["valid"] and sell["allowed"]

def test_reversal_does_not_inherit_continuation_ema_gate():
    x=np.arange(180)
    down=frame(np.linspace(160,100,180)-2*np.sin(x/3+4.0))
    out=evaluate_institutional_momentum_gate(down,"SELL","LIQUIDITY_SWEEP_REVERSAL")
    assert out["valid"] and out["allowed"] and out["ema_required"] is False
