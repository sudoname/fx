"""Chronological, cost-aware tournament. USD-quoted pairs only for USD P&L."""
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.neural_network import MLPClassifier
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from oracle_fx import validate

def dataset(bars,horizon=15):
    validate(bars); rows=[]
    for i in range(30,len(bars)-horizon):
        w=bars[i-30:i+horizon+1]
        if any((b.time-a.time).total_seconds()!=60 for a,b in zip(w,w[1:])): continue
        m=np.array([b.mid for b in w[:31]]); r=np.diff(np.log(m)); e=bars[i+1]; x=bars[i+horizon]
        rows.append((i,bars[i].time.isoformat(),[r[-1],r[-5:].sum(),r[-15:].sum(),r.std(),(m[-1]/m.mean()-1),(bars[i].ask_close-bars[i].bid_close)/m[-1]],(x.bid_close-e.ask_open)/e.ask_open,(e.bid_open-x.ask_close)/e.bid_open))
    return rows

def tournament(bars,horizon=15,extra_cost=.00005):
    rows=dataset(bars,horizon); n=len(rows)
    if n<300: raise ValueError('insufficient contiguous observations')
    a,b=int(n*.6),int(n*.8); train=rows[:a]; val=rows[a:b]; test=rows[b:]; train=[r for r in train if r[0]+horizon<val[0][0]]; val=[r for r in val if r[0]+horizon<test[0][0]]
    X=lambda rs: np.array([r[2] for r in rs]); y=lambda rs: np.array([int(r[3]>r[4]) for r in rs]); models={'logistic':LogisticRegression(max_iter=500),'nn':MLPClassifier(hidden_layer_sizes=(32,16),max_iter=300,random_state=42),'gbm':HistGradientBoostingClassifier(max_iter=100,random_state=42)}
    try:
        from lightgbm import LGBMClassifier
        models['lightgbm']=LGBMClassifier(n_estimators=100,verbosity=-1,random_state=42,n_jobs=1)
    except ImportError: pass
    def score(rs,signals,cost):
        trades=[]; last=-1
        for r,s in zip(rs,signals):
            if not s or r[0]<=last: continue
            trades.append({'day':r[1][:10],'net_return':float(r[3 if s==1 else 4]-cost)}); last=r[0]+horizon
        return trades
    def stats(t):
        p=np.array([x['net_return'] for x in t]); days={}
        for x in t: days[x['day']]=days.get(x['day'],0)+x['net_return']
        d=np.array(list(days.values())); rng=np.random.default_rng(42); ci=None
        if len(d)>=20: ci=float(np.quantile(rng.choice(d,(2000,len(d)),replace=True).mean(axis=1),.05/(2*(len(models)+3))))
        equity=np.cumsum(np.r_[0,p]); loss=-p[p<0].sum(); return {'trades':len(t),'net_return_sum':float(p.sum()),'profit_factor':float(p[p>0].sum()/loss) if loss else None,'drawdown_return':float((np.maximum.accumulate(equity)-equity).max()),'adjusted_daily_lower_bound':ci,'active_days':len(d)}
    result={}
    for name,model in models.items():
        model=make_pipeline(StandardScaler(),model); model.fit(X(train),y(train)); pv=model.predict_proba(X(val))[:,1]; pt=model.predict_proba(X(test))[:,1]
        def sig(p,t): return np.where(p>=t,1,np.where(p<=1-t,-1,0))
        threshold=max([.55,.60,.65,.70,.75],key=lambda t:sum(x['net_return'] for x in score(val,sig(pv,t),extra_cost)))
        s=sig(pt,threshold); result[name]={'threshold':threshold,'holdout':stats(score(test,s,extra_cost)),'stress':stats(score(test,s,extra_cost*1.5)),'abstentions':int((s==0).sum())}
    for name,s in {'flat':np.zeros(len(test)), 'momentum':np.sign(X(test)[:,2]),'reversal':-np.sign(X(test)[:,2])}.items(): result[name]={'holdout':stats(score(test,s,extra_cost)),'stress':stats(score(test,s,extra_cost*1.5))}
    return {'status':'research_only','split':{'train':len(train),'validation':len(val),'holdout':len(test)},'results':result,'promotion':'BLOCK: forward evidence and full execution stress required'}
