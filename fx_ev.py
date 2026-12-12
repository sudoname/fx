def decide(long_ev, short_ev, long_pop, short_pop, minimum_pop=.55):
    import math
    if not all(math.isfinite(x) for x in (long_ev,short_ev,long_pop,short_pop)) or not all(0<=p<=1 for p in (long_pop,short_pop)): return 0
    eligible=[(v,s) for v,p,s in [(long_ev,long_pop,1),(short_ev,short_pop,-1)] if v>0 and p>=minimum_pop]
    return max(eligible)[1] if eligible else 0
