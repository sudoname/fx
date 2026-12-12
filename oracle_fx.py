"""Practice-only research foundation. No order submission capability."""
import os, json, urllib.request, urllib.parse, math, hashlib
from dataclasses import dataclass
from datetime import datetime

@dataclass(frozen=True)
class Bar:
    time: datetime
    bid_open: float
    ask_open: float
    bid_close: float
    ask_close: float
    def __post_init__(self):
        if self.time.tzinfo is None or not all(math.isfinite(x) and x>0 for x in (self.bid_open,self.ask_open,self.bid_close,self.ask_close)) or self.bid_open>self.ask_open or self.bid_close>self.ask_close: raise ValueError('invalid quote')
    @property
    def mid(self): return (self.bid_close+self.ask_close)/2

class PracticeData:
    def __init__(self, token): self.token=token
    def candles(self, instrument, start, end, granularity='M1'):
        if instrument not in ('EUR_USD','GBP_USD','USD_JPY','AUD_USD','USD_CAD','USD_CHF','NZD_USD'): raise ValueError('unsupported instrument')
        url='https://api-fxpractice.oanda.com/v3/instruments/'+instrument+'/candles?'+urllib.parse.urlencode({'from':start,'to':end,'granularity':granularity,'price':'BA'})
        with urllib.request.urlopen(urllib.request.Request(url,headers={'Authorization':'Bearer '+self.token}),timeout=30) as response: raw=response.read()
        rows=[]
        for c in json.loads(raw)['candles']:
            if c['complete']:
                rows.append(Bar(datetime.fromisoformat(c['time'].replace('Z','+00:00')),float(c['bid']['o']),float(c['ask']['o']),float(c['bid']['c']),float(c['ask']['c'])))
        validate(rows)
        return rows, {'source':'OANDA practice','request':url,'sha256':hashlib.sha256(raw).hexdigest(),'raw':raw.decode()}

def validate(bars):
    if any(a.time>=b.time for a,b in zip(bars,bars[1:])): raise ValueError('unordered or duplicate timestamps')

def ev(probability, win, loss, cost):
    if not all(math.isfinite(x) for x in (probability,win,loss,cost)) or not 0<=probability<=1 or min(win,loss,cost)<0: raise ValueError('invalid EV inputs')
    return probability*win-(1-probability)*loss-cost

def signal(history, strategy, lookback=20):
    if len(history)<lookback+1: return 0
    prev=[b.mid for b in history[-lookback-1:-1]]; now=history[-1].mid
    if strategy=='breakout': return int(now>max(prev))-int(now<min(prev))
    if strategy=='reversal':
        mean=sum(prev)/len(prev); sd=(sum((x-mean)**2 for x in prev)/len(prev))**.5
        return int(now<mean-2*sd)-int(now>mean+2*sd) if sd else 0
    if strategy=='flat': return 0
    raise ValueError('unknown strategy')

def replay(bars, strategy, units=1000, horizon=15, extra_cost=0.0, lookback=20, max_gap_seconds=60):
    """Single position, next-bar entry, fixed-horizon exit; quote-currency P&L.
    Missing intervals invalidate a candidate, never forward-fill. Offline only.
    """
    validate(bars)
    if units<=0 or horizon<1 or extra_cost<0 or lookback<2 or max_gap_seconds<=0: raise ValueError('invalid settings')
    trades=[]; i=lookback
    while i+horizon<len(bars):
        window=bars[i-lookback:i+horizon+1]
        if any((b.time-a.time).total_seconds()>max_gap_seconds for a,b in zip(window,window[1:])): i+=1; continue
        side=signal(bars[:i+1],strategy,lookback)
        if not side: i+=1; continue
        entry=bars[i+1]; exit=bars[i+horizon]
        gross=(exit.bid_close-entry.ask_open if side==1 else entry.bid_open-exit.ask_close)*units
        trades.append({'decision':bars[i].time.isoformat(),'entry':entry.time.isoformat(),'exit':exit.time.isoformat(),'side':side,'net_quote_currency':gross-extra_cost*units})
        i+=horizon+1
    return trades
