def currency_legs(instrument,units,price):
    import math
    base,quote=instrument.split("_")
    if base==quote or not math.isfinite(units) or not math.isfinite(price) or price<=0: raise ValueError("invalid exposure")
    return {base:units,quote:-units*price}
