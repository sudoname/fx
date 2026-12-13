"""Offline research replay; underlying-price proxy, not broker fills."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from fx_simulation import stressed_quote
from mean_reversion_research import signals

@dataclass(frozen=True)
class Bar:
    timestamp: str
    open: float
    high: float
    low: float
    close: float

@dataclass(frozen=True)
class Quote:
    timestamp: datetime
    bid: float
    ask: float


def replay_quotes(bars, quotes, strategy, *, units, commission=0.0,
                  spread_multiplier=1.0, slippage=0.0, max_delay_seconds=5):
    """Replay long, fixed-unit FX trades in the pair's quote currency.

    Bars are completed one-minute mid candles, timestamped at their open.
    Quotes must be from the same instrument. Missing execution windows are
    recorded explicitly, and outstanding inventory is reported separately.
    """
    if strategy not in ("williams", "triple", "combined"):
        raise ValueError("unknown strategy")
    if type(units) is not int or units <= 0:
        raise ValueError("units must be a positive integer")
    if not all(isfinite(x) and x >= 0 for x in
               (commission, slippage, spread_multiplier, max_delay_seconds)):
        raise ValueError("invalid execution costs or delay")
    if spread_multiplier < 1 or max_delay_seconds >= 60:
        raise ValueError("invalid spread multiplier or delay")

    def utc(timestamp):
        if not isinstance(timestamp, datetime) or timestamp.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware datetimes")
        return timestamp.astimezone(timezone.utc)

    bars = list(bars)
    times = [utc(b.timestamp) for b in bars]
    if any(t.second or t.microsecond for t in times):
        raise ValueError("bar timestamps must align to minute boundaries")
    if any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError("bars must be strictly increasing")
    priced_quotes = []
    for q in quotes:
        timestamp = utc(q.timestamp)
        if priced_quotes and timestamp <= priced_quotes[-1][0]:
            raise ValueError("quotes must be strictly increasing")
        if not isfinite(q.bid) or not isfinite(q.ask):
            raise ValueError("nonfinite quote")
        bid, ask = stressed_quote(q.bid, q.ask, spread_multiplier, slippage)
        if not isfinite(bid) or not isfinite(ask):
            raise ValueError("nonfinite execution price")
        priced_quotes.append((timestamp, bid, ask))

    high, low, close = [], [], []
    trades, unresolved = [], []
    position = None
    quote_index = 0
    minute = timedelta(minutes=1)
    delay = timedelta(seconds=max_delay_seconds)
    for index, (timestamp, bar) in enumerate(zip(times, bars)):
        if not all(isfinite(x) and x > 0 for x in (bar.open, bar.high, bar.low, bar.close)):
            raise ValueError("invalid OHLC")
        if not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high:
            raise ValueError("invalid OHLC")
        if index and timestamp - times[index - 1] != minute:
            high.clear()
            low.clear()
            close.clear()
        high.append(bar.high)
        low.append(bar.low)
        close.append(bar.close)
        decision = timestamp + minute
        flags = signals(high, low, close)
        if position is None:
            triggered = (flags["williams_entry"] and flags["triple_entry"]
                         if strategy == "combined" else flags[strategy + "_entry"])
        else:
            triggered = (flags["williams_exit"] or flags["triple_exit"]
                         if strategy == "combined" else flags[strategy + "_exit"])
        if not triggered:
            continue

        while quote_index < len(priced_quotes) and priced_quotes[quote_index][0] < decision:
            quote_index += 1
        if (quote_index == len(priced_quotes) or
                priced_quotes[quote_index][0] > decision + delay):
            unresolved.append({"decision": decision.isoformat(),
                               "side": "buy" if position is None else "sell"})
            continue

        execution, bid, ask = priced_quotes[quote_index]
        if position is None:
            position = {"entry": execution.isoformat(), "entry_price": ask, "units": units}
        else:
            trades.append({**position, "exit": execution.isoformat(), "exit_price": bid,
                           "net": units * (bid - position["entry_price"]) - 2 * commission})
            position = None

    return {"strategy": strategy, "trades": trades, "unresolved": unresolved,
            "open_position": position, "net": sum(trade["net"] for trade in trades),
            "evidence": "historical_bid_ask", "pnl_basis": "quote_currency",
            "promotion": "BLOCK"}


def replay(bars, strategy, bps=5, fee=1, notional=5000):
    if strategy not in ("williams", "triple", "combined"):
        raise ValueError("unknown strategy")
    if not all(isfinite(x) and x >= 0 for x in (bps,fee,notional)) or notional == 0 or bps >= 10000:
        raise ValueError("invalid costs or capital")
    if any(a.timestamp >= b.timestamp for a,b in zip(bars,bars[1:])):
        raise ValueError("timestamps must be strictly increasing")
    for b in bars:
        if not all(isfinite(x) and x > 0 for x in (b.open,b.high,b.low,b.close)) or not b.low <= min(b.open,b.close) <= max(b.open,b.close) <= b.high:
            raise ValueError("invalid OHLC")
    high,low,close=[],[],[]
    trades=[]
    position=None
    pending=None
    equity=peak=notional
    drawdown=0.0
    exposure=0
    rate=bps/10000
    for b in bars:
        if pending == "entry" and position is None:
            price=b.open*(1+rate)
            position=(b.timestamp,price,notional/price)
        elif pending == "exit" and position is not None:
            ts,price,qty=position
            net=qty*(b.open*(1-rate)-price)-2*fee
            trades.append(dict(entry=ts,exit=b.timestamp,net=net))
            equity+=net
            position=None
        pending=None
        high.append(b.high); low.append(b.low); close.append(b.close)
        s=signals(high,low,close)
        entry=s[strategy+"_entry"] if strategy!="combined" else s["williams_entry"] and s["triple_entry"]
        exit_=s[strategy+"_exit"] if strategy!="combined" else s["williams_exit"] or s["triple_exit"]
        if position is None and entry:
            pending="entry"
        elif position is not None and exit_:
            pending="exit"
        marked=equity
        if position is not None:
            exposure+=1
            _,price,qty=position
            marked+=qty*(b.close*(1-rate)-price)-2*fee
        peak=max(peak,marked)
        drawdown=max(drawdown,(peak-marked)/peak)
    wins=sum(t["net"] for t in trades if t["net"]>0)
    losses=-sum(t["net"] for t in trades if t["net"]<0)
    return dict(strategy=strategy,trades=trades,net=sum(t["net"] for t in trades),
                profit_factor=wins/losses if losses else None,
                win_rate=sum(t["net"]>0 for t in trades)/len(trades) if trades else None,
                max_drawdown=drawdown,exposure_bars=exposure,open_position=position,
                pending_signal=pending,promotion="BLOCK",evidence="underlying_proxy")

def compare(bars):
    return [replay(bars,s,bps=c,fee=0 if c==0 else 1)
            for s in ("williams","triple","combined") for c in (0,5,10)]
