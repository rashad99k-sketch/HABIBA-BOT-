import numpy as np, pandas as pd
from macd_anti_chase import evaluate_macd_anti_chase

def frame(c):
 c=np.asarray(c,float); sp=np.full(len(c),.002)
 return pd.DataFrame({'open':c-sp*.15,'high':c+sp,'low':c-sp,'close':c,'volume':np.ones(len(c))*1000})

for side in ('BUY','SELL'):
 x=np.arange(200,dtype=float)
 if side=='BUY':
  close=100+.02*x+.10*np.sin(2*np.pi*x/8)
  close[-8:]=close[-9]+np.array([.90,.80,.65,.45,.20,-.10,-.45,-.80])
 else:
  close=120-.02*x+.10*np.sin(2*np.pi*x/8)
  close[-8:]=close[-9]-np.array([.90,.80,.65,.45,.20,-.10,-.45,-.80])
 r=evaluate_macd_anti_chase(frame(close),side)
 print(side, r['decision'],r['reason'],r.get('cross_direction'),r.get('zero_line_location_at_cross'),r.get('macd_line'),r.get('signal_line'),r.get('cross_age_bars'))
