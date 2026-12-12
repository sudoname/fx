def summarize(trades):
    values=[float(t["net_pnl"]) for t in trades if t.get("status")=="reconciled"]
    loss=-sum(x for x in values if x<0)
    return {"reconciled":len(values),"unresolved":len(trades)-len(values),"net_pnl":sum(values),"profit_factor":sum(x for x in values if x>0)/loss if loss else None}
