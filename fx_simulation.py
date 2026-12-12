def stressed_quote(bid,ask,multiplier=1.5,slippage=0):
    if not 0<bid<=ask or multiplier<1 or slippage<0: raise ValueError("invalid quote")
    mid=(bid+ask)/2
    half=(ask-bid)*multiplier/2+slippage
    if mid<=half: raise ValueError("invalid stressed quote")
    return mid-half,mid+half
