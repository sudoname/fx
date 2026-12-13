"""Archive-driven mean-reversion integration: replay, ledger accounting, paper gating.

Research-only by default. Order submission requires the existing fail-closed
practice scaffold (guardrails + practice_orders) with explicit opt-in flags,
and even then only through an injected sender. Nothing here contains a live
endpoint or bypasses the practice-only authorization path.
"""
import hashlib
import json
import math
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import oracle_fx
from guardrails import Limits, Proposal, authorize, environment_allows_practice
from mean_reversion_ledger import decision_id
from mean_reversion_replay import Bar, Quote, replay_quotes
from mean_reversion_research import signals

STRATEGIES = ("williams", "triple", "combined")


def protocol_hash(settings):
    """Stable hash of the decision+execution protocol; keys ledger cohorts."""
    body = {"signals": "mean_reversion_research.signals",
            "execution": "next_minute_open_bid_ask", "version": 1, **settings}
    return hashlib.sha256(json.dumps(body, sort_keys=True, allow_nan=False).encode()).hexdigest()


def load_archive(path):
    """Load a hash-verified OANDA M1 bid/ask archive written by `cli.py download`.

    Returns (pair, mid_bars, open_quotes, quote_bars): mid candles for signal
    evaluation, each bar's open bid/ask as the executable quote at that minute,
    and oracle_fx bid/ask bars for the ML tournament. Incomplete candles are
    skipped, chunk-boundary duplicates dropped, and disorder or a hash
    mismatch is an error, never silently repaired.
    """
    root = Path(path)
    manifest = json.loads((root / "manifest.json").read_text())
    bars, quotes, quote_bars = [], [], []
    for chunk in manifest["chunks"]:
        raw = (root / chunk["file"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != chunk["sha256"]:
            raise ValueError("archive hash mismatch: " + chunk["file"])
        for candle in json.loads(raw)["candles"]:
            if not candle["complete"]:
                continue
            time = datetime.fromisoformat(candle["time"].replace("Z", "+00:00"))
            if quote_bars and time == quote_bars[-1].time:
                continue
            if quote_bars and time < quote_bars[-1].time:
                raise ValueError("archive candles out of order")
            bid, ask = candle["bid"], candle["ask"]
            mid = {k: (float(bid[k]) + float(ask[k])) / 2 for k in ("o", "h", "l", "c")}
            bars.append(Bar(time, mid["o"], mid["h"], mid["l"], mid["c"]))
            quotes.append(Quote(time, float(bid["o"]), float(ask["o"])))
            quote_bars.append(oracle_fx.Bar(time, float(bid["o"]), float(ask["o"]),
                                            float(bid["c"]), float(ask["c"])))
    oracle_fx.validate(quote_bars)
    return manifest["pair"], bars, quotes, quote_bars


def run_replay(bars, quotes, *, units, commission=0.0, spread_multiplier=1.0, slippage=0.0):
    return {s: replay_quotes(bars, quotes, s, units=units, commission=commission,
                             spread_multiplier=spread_multiplier, slippage=slippage)
            for s in STRATEGIES}


def summarize(result):
    trades = result["trades"]
    decisions = 2 * len(trades) + len(result["unresolved"]) + bool(result["open_position"])
    return {"trades": len(trades), "net_quote": result["net"],
            "win_rate": sum(t["net"] > 0 for t in trades) / len(trades) if trades else None,
            "unresolved": len(result["unresolved"]),
            "fill_coverage": 1 - len(result["unresolved"]) / decisions if decisions else None,
            "open_position": result["open_position"] is not None,
            "promotion": "BLOCK"}


def record_replay(ledger, instrument, results, *, units, commission=0.0,
                  spread_multiplier=1.0, slippage=0.0):
    """Write replay outcomes as idempotent ledger events, keyed per settings cohort.

    Re-running with identical settings writes nothing; different settings get
    a different cohort hash so they never collide. Returns new events written.
    """
    cohort = protocol_hash({"units": units, "commission": commission,
                            "spread_multiplier": spread_multiplier, "slippage": slippage})
    written = 0
    for strategy, result in results.items():
        def record(kind, ts, payload, tag):
            nonlocal written
            written += ledger.record(strategy, instrument, kind, ts, payload,
                                     decision_id(strategy, instrument, tag, cohort))
        for trade in result["trades"]:
            record("intent", trade["entry"], {"side": "buy", "units": units},
                   "intent:" + trade["entry"])
            record("fill", trade["entry"], {"side": "buy", "units": units,
                   "price": trade["entry_price"], "fee": commission}, "fill:" + trade["entry"])
            record("fill", trade["exit"], {"side": "sell", "units": units,
                   "price": trade["exit_price"], "fee": commission, "net": trade["net"]},
                   "fill:" + trade["exit"])
        for miss in result["unresolved"]:
            record("abstain", miss["decision"],
                   {"reason": "NO_EXECUTABLE_QUOTE", "side": miss["side"]},
                   "abstain:" + miss["decision"])
        if result["open_position"]:
            position = result["open_position"]
            record("intent", position["entry"], {"side": "buy", "units": units},
                   "intent:" + position["entry"])
            record("fill", position["entry"], {"side": "buy", "units": units,
                   "price": position["entry_price"], "fee": commission},
                   "fill:" + position["entry"])
            record("mark", position["entry"],
                   {"open_units": units, "entry_price": position["entry_price"]},
                   "mark:" + position["entry"])
    return written


def accounting(path):
    """Reconstruct per-arm books from the ledger alone; quote-currency amounts.

    Invariant: cash_quote equals realized_net_quote whenever position_units is
    zero and only replay fills were recorded (fees are already inside both).
    """
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT strategy,instrument,kind,payload FROM events").fetchall()
    books = {}
    for strategy, instrument, kind, payload in rows:
        book = books.setdefault((strategy, instrument), {
            "position_units": 0, "cash_quote": 0.0, "fees_quote": 0.0,
            "realized_net_quote": 0.0, "decisions": 0, "intents": 0, "fills": 0,
            "abstains": 0, "blocked": 0, "rejects": 0, "open_marks": 0})
        data = json.loads(payload)
        if kind == "fill":
            book["fills"] += 1
            fee = data.get("fee", 0.0)
            book["fees_quote"] += fee
            if data["side"] == "buy":
                book["position_units"] += data["units"]
                book["cash_quote"] -= data["units"] * data["price"] + fee
            else:
                book["position_units"] -= data["units"]
                book["cash_quote"] += data["units"] * data["price"] - fee
            if "net" in data:
                book["realized_net_quote"] += data["net"]
        elif kind == "abstain":
            book["abstains"] += 1
            if data.get("reason") != "NO_EXECUTABLE_QUOTE":
                book["blocked"] += 1
        elif kind in ("decision", "intent", "reject"):
            book[kind + "s"] += 1
        elif kind == "mark":
            book["open_marks"] += 1
    return [{"strategy": s, "instrument": i, **book}
            for (s, i), book in sorted(books.items())]


def account_currency_per_quote(instrument, account_currency, mid_rates):
    """Conversion factor from the pair's quote currency into the account currency.

    mid_rates maps BASE_QUOTE pair names to positive mid prices. Raises when no
    conversion evidence exists: sizing must never guess an exchange rate.
    """
    quote = instrument.split("_")[1]
    if quote == account_currency:
        return 1.0
    for pair, invert in ((quote + "_" + account_currency, False),
                         (account_currency + "_" + quote, True)):
        if pair in mid_rates:
            rate = float(mid_rates[pair])
            if not math.isfinite(rate) or rate <= 0:
                raise ValueError("invalid conversion rate for " + pair)
            return 1.0 / rate if invert else rate
    raise ValueError(f"no conversion rate from {quote} to {account_currency}")


PAPER_PROTOCOL = protocol_hash({"mode": "paper_cycle"})


def paper_cycle(*, strategy, instrument, high, low, close, bar_timestamp, quote,
                account, ledger, intents, stop_distance, expected_net_quote_per_unit,
                orders=None, now=None, limits=None):
    """One fail-closed paper decision for the final completed bar.

    Every outcome is ledgered idempotently under a stable decision id. Nothing
    is ever submitted unless a sender is injected AND the practice environment
    flags are set; a durable intent is reserved before any submission so a
    crash can never resubmit. Acks/fills arrive via `cli.py reconcile`.
    """
    if strategy not in STRATEGIES:
        raise ValueError("unknown strategy")
    flags = signals(high, low, close)
    entry = (flags["williams_entry"] and flags["triple_entry"]
             if strategy == "combined" else flags[strategy + "_entry"])
    event = decision_id(strategy, instrument, bar_timestamp, PAPER_PROTOCOL)
    ledger.record(strategy, instrument, "decision", bar_timestamp,
                  {"entry": bool(entry)}, event)
    if not entry:
        return {"status": "NO_SIGNAL", "event_id": event}
    proposal = Proposal(instrument=instrument, side=1,
                        expected_net_quote_per_unit=expected_net_quote_per_unit,
                        stop_distance=stop_distance, bid=quote.bid, ask=quote.ask,
                        quote_time=quote.timestamp, event_id=event)
    decision = authorize(proposal, account, now=now, limits=limits or Limits(),
                         practice_enabled=environment_allows_practice())
    if not decision.allowed:
        ledger.record(strategy, instrument, "abstain", bar_timestamp,
                      {"reason": decision.reason},
                      decision_id(strategy, instrument,
                                  "blocked:" + decision.reason + ":" + bar_timestamp,
                                  PAPER_PROTOCOL))
        return {"status": "BLOCKED", "reason": decision.reason, "event_id": event}
    if not intents.reserve(event, strategy, json.dumps(
            {"instrument": instrument, "units": decision.units, "bar": bar_timestamp},
            sort_keys=True)):
        return {"status": "DUPLICATE_INTENT", "event_id": event}
    ledger.record(strategy, instrument, "intent", bar_timestamp,
                  {"side": "buy", "units": decision.units},
                  decision_id(strategy, instrument, "intent:" + bar_timestamp, PAPER_PROTOCOL))
    if orders is None:
        return {"status": "AUTHORIZED_NO_SENDER", "units": decision.units, "event_id": event}
    outcome = orders.submit(proposal, account, now=now)
    if outcome.get("status") != "SENT_TO_PRACTICE":
        ledger.record(strategy, instrument, "reject", bar_timestamp,
                      {"reason": outcome.get("reason", "SUBMIT_FAILED")},
                      decision_id(strategy, instrument, "reject:" + bar_timestamp,
                                  PAPER_PROTOCOL))
    return {"status": outcome.get("status"), "units": decision.units,
            "event_id": event, "outcome": outcome}


def research_comparison(pair, bars, quotes, quote_bars, *, units, commission=0.0,
                        spread_multiplier=1.0, slippage=0.0, with_ml=True, ledger=None):
    """Rule-arm replay plus the existing purged chronological ML tournament.

    Rule arms are also re-replayed on the ML holdout window so the comparison
    is like-for-like; rule indicators warm up inside that window, which only
    understates the rule arms. Missing ML evidence is reported explicitly and
    blocks promotion rather than being skipped silently.
    """
    settings = {"units": units, "commission": commission,
                "spread_multiplier": spread_multiplier, "slippage": slippage}
    full = run_replay(bars, quotes, **settings)
    report = {"pair": pair, "settings": settings, "bars": len(bars),
              "evidence": "historical_bid_ask",
              "rules_full": {s: summarize(r) for s, r in full.items()},
              "trades": {s: r["trades"] for s, r in full.items()},
              "unresolved": {s: r["unresolved"] for s, r in full.items()},
              "promotion": "BLOCK: offline replay only; no forward evidence"}
    if ledger is not None:
        report["ledger_events_written"] = record_replay(ledger, pair, full, **settings)
    if not with_ml:
        report["ml"] = {"status": "SKIPPED", "promotion": "BLOCK: missing ML evidence"}
        return report
    try:
        from research import dataset, tournament
        rows = dataset(quote_bars)
        if len(rows) < 300:
            raise ValueError("insufficient contiguous observations")
        start = quote_bars[rows[int(len(rows) * 0.8)][0]].time
        report["ml"] = tournament(quote_bars)
        holdout = run_replay([b for b in bars if b.timestamp >= start],
                             [q for q in quotes if q.timestamp >= start], **settings)
        report["rules_holdout"] = {
            "start": start.isoformat(),
            "note": "rule indicators warm up inside the holdout window (conservative)",
            **{s: summarize(r) for s, r in holdout.items()}}
    except (ImportError, ValueError) as error:
        report["ml"] = {"status": "UNAVAILABLE", "reason": str(error),
                        "promotion": "BLOCK: missing ML evidence"}
    return report
