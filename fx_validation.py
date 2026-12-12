def rolling_splits(n,train,validation,test,purge):
    if min(train,validation,test)<1 or purge<0: raise ValueError("invalid split")
    start=0
    while start+train+validation+test+2*purge<=n:
        a=start+train; b=a+purge; c=b+validation; d=c+purge
        yield range(start,a),range(b,c),range(d,d+test)
        start+=test
