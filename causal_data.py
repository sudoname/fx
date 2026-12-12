"""Causal candidate enumeration; missing outcomes remain explicit."""
from datetime import timedelta

def candidates(bars, lookback=30, horizon=15):
    if lookback<1 or horizon<1: raise ValueError("invalid window")
    for i in range(lookback,len(bars)):
        past=bars[i-lookback:i+1]
        if any(b.time-a.time!=timedelta(minutes=1) for a,b in zip(past,past[1:])): continue
        decision=bars[i].time+timedelta(minutes=1)
        future=bars[i+1:i+horizon+1]
        complete=len(future)==horizon and all(b.time==decision+timedelta(minutes=j) for j,b in enumerate(future))
        yield {"index":i,"decision":decision,"history":past,"outcome_status":"observed" if complete else "unresolved","future":future if complete else None}
