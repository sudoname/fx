"""Integration tests on synthetic fixture archives only. No network, no broker.

Order submission paths are exercised exclusively through injected fake
transports; the practice flags are patched per-test and default to disabled.
"""
import hashlib
import json
import math
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import dashboard
from fx_execution import Intents
from guardrails import AccountState, Proposal, authorize
from mean_reversion_integration import (account_currency_per_quote, accounting,
                                        load_archive, paper_cycle, record_replay,
                                        research_comparison, run_replay, summarize)
from mean_reversion_ledger import Ledger
from mean_reversion_replay import Quote

START = datetime(2026, 1, 5, tzinfo=timezone.utc)


def candle(minute, o, h, l, c, complete=True, spread=1.0):
    def side(sign):
        return {k: v + sign * spread / 2 for k, v in zip("ohlc", (o, h, l, c))}
    return {"time": (START + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z"),
            "complete": complete, "bid": side(-1), "ask": side(1)}


WILLIAMS = [candle(0, 99, 100, 90, 99), candle(1, 99, 100, 90, 90),
            candle(2, 92, 103, 90, 102), candle(3, 101, 103, 99, 102)]


def write_archive(root, chunk_lists, pair="EUR_USD"):
    chunks = []
    for i, candles in enumerate(chunk_lists):
        raw = json.dumps({"candles": candles}).encode()
        name = f"{i:05}.json"
        (Path(root) / name).write_bytes(raw)
        chunks.append({"file": name, "sha256": hashlib.sha256(raw).hexdigest()})
    (Path(root) / "manifest.json").write_text(json.dumps({"pair": pair, "chunks": chunks}))


class ArchiveTests(unittest.TestCase):
    def test_dedup_and_open_quotes(self):
        with tempfile.TemporaryDirectory() as d:
            write_archive(d, [WILLIAMS[:2], WILLIAMS[1:]])
            pair, bars, quotes, quote_bars = load_archive(d)
        self.assertEqual(pair, "EUR_USD")
        self.assertEqual(len(bars), 4)
        self.assertEqual(len(quote_bars), 4)
        self.assertEqual(quotes[2].timestamp, START + timedelta(minutes=2))
        self.assertEqual((quotes[2].bid, quotes[2].ask), (91.5, 92.5))
        self.assertEqual(bars[2].open, 92)

    def test_hash_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            write_archive(d, [WILLIAMS])
            path = Path(d) / "00000.json"
            path.write_bytes(path.read_bytes() + b" ")
            with self.assertRaises(ValueError):
                load_archive(d)

    def test_incomplete_candles_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            write_archive(d, [WILLIAMS[:2] + [candle(2, 92, 103, 90, 102, complete=False),
                                             WILLIAMS[3]]])
            _, bars, _, _ = load_archive(d)
        self.assertEqual(len(bars), 3)

    def test_disorder_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            write_archive(d, [[WILLIAMS[1], WILLIAMS[0]]])
            with self.assertRaises(ValueError):
                load_archive(d)


class ReplayTests(unittest.TestCase):
    def test_williams_fills_at_stressed_open_sides(self):
        with tempfile.TemporaryDirectory() as d:
            write_archive(d, [WILLIAMS])
            _, bars, quotes, _ = load_archive(d)
        results = run_replay(bars, quotes, units=10, commission=1.0)
        trade, = results["williams"]["trades"]
        self.assertEqual(trade["entry"], (START + timedelta(minutes=2)).isoformat())
        self.assertEqual(trade["entry_price"], 92.5)
        self.assertEqual(trade["exit_price"], 100.5)
        self.assertAlmostEqual(trade["net"], 78.0)
        summary = summarize(results["williams"])
        self.assertEqual(summary["trades"], 1)
        self.assertEqual(summary["fill_coverage"], 1.0)
        self.assertEqual(summary["promotion"], "BLOCK")
        self.assertEqual(results["triple"]["trades"], [])

    def test_gap_leaves_unresolved_decision(self):
        with tempfile.TemporaryDirectory() as d:
            write_archive(d, [WILLIAMS[:2] + [candle(5, 92, 103, 90, 102)]])
            _, bars, quotes, _ = load_archive(d)
        result = run_replay(bars, quotes, units=10)["williams"]
        self.assertEqual(result["trades"], [])
        self.assertEqual(result["unresolved"], [
            {"decision": (START + timedelta(minutes=2)).isoformat(), "side": "buy"}])
        self.assertEqual(summarize(result)["fill_coverage"], 0.0)


class LedgerAccountingTests(unittest.TestCase):
    def test_idempotent_cohorts_and_books(self):
        with tempfile.TemporaryDirectory() as d:
            write_archive(d, [WILLIAMS])
            _, bars, quotes, _ = load_archive(d)
            path = str(Path(d) / "ledger.db")
            results = run_replay(bars, quotes, units=10, commission=1.0)
            self.assertEqual(record_replay(Ledger(path), "EUR_USD", results,
                                           units=10, commission=1.0), 3)
            # Restart with a fresh Ledger handle: identical cohort writes nothing.
            self.assertEqual(record_replay(Ledger(path), "EUR_USD", results,
                                           units=10, commission=1.0), 0)
            book, = accounting(path)
            self.assertEqual((book["strategy"], book["instrument"]), ("williams", "EUR_USD"))
            self.assertEqual((book["fills"], book["intents"], book["position_units"]), (2, 1, 0))
            self.assertAlmostEqual(book["fees_quote"], 2.0)
            self.assertAlmostEqual(book["cash_quote"], 78.0)
            self.assertAlmostEqual(book["realized_net_quote"], 78.0)
            # A different settings cohort records separately and aggregates.
            bigger = run_replay(bars, quotes, units=20, commission=1.0)
            self.assertEqual(record_replay(Ledger(path), "EUR_USD", bigger,
                                           units=20, commission=1.0), 3)
            book, = accounting(path)
            self.assertEqual((book["fills"], book["position_units"]), (4, 0))
            self.assertAlmostEqual(book["fees_quote"], 4.0)
            self.assertAlmostEqual(book["cash_quote"], 236.0)
            self.assertAlmostEqual(book["realized_net_quote"], 236.0)


class ConversionSizingTests(unittest.TestCase):
    def test_conversion_factors(self):
        self.assertEqual(account_currency_per_quote("EUR_USD", "USD", {}), 1.0)
        self.assertAlmostEqual(
            account_currency_per_quote("USD_JPY", "USD", {"USD_JPY": 150.0}), 1 / 150)
        self.assertAlmostEqual(
            account_currency_per_quote("EUR_GBP", "USD", {"GBP_USD": 1.25}), 1.25)
        with self.assertRaises(ValueError):
            account_currency_per_quote("USD_JPY", "USD", {})
        with self.assertRaises(ValueError):
            account_currency_per_quote("USD_JPY", "USD", {"USD_JPY": 0.0})

    def test_sizing_uses_account_currency_risk(self):
        def units(instrument, bid, ask, stop, conversion):
            account = AccountState(10000.0, 10000.0, 10000.0, 0.0, conversion, True)
            proposal = Proposal(instrument=instrument, side=1,
                                expected_net_quote_per_unit=0.001, stop_distance=stop,
                                bid=bid, ask=ask, quote_time=START, event_id="e")
            decision = authorize(proposal, account, now=START, practice_enabled=True)
            self.assertTrue(decision.allowed, decision.reason)
            return decision.units
        self.assertEqual(units("EUR_USD", 1.1000, 1.1001, 0.005, 1.0), 5000)
        conversion = account_currency_per_quote("USD_JPY", "USD", {"USD_JPY": 128.0})
        self.assertEqual(units("USD_JPY", 128.00, 128.02, 0.5, conversion), 6400)


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self, *args):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeTransport:
    def __init__(self):
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        return FakeResponse(b'{"orderCreateTransaction":{"id":"1"}}')


PRACTICE_ENV = {"OANDA_ENVIRONMENT": "practice", "OANDA_PAPER_ORDERS_ENABLED": "1",
                "OANDA_LIVE_TRADING_ENABLED": "false"}
DISABLED_ENV = {**PRACTICE_ENV, "OANDA_PAPER_ORDERS_ENABLED": "0"}


class PaperCycleTests(unittest.TestCase):
    def cycle(self, ledger, intents, **overrides):
        quote_time = START + timedelta(minutes=2)
        base = dict(strategy="williams", instrument="EUR_USD",
                    high=[100.0, 100.0], low=[90.0, 90.0], close=[99.0, 90.0],
                    bar_timestamp=quote_time.isoformat(),
                    quote=Quote(quote_time, 1.1000, 1.1001),
                    account=AccountState(10000.0, 10000.0, 10000.0, 0.0, 1.0, True),
                    ledger=ledger, intents=intents, stop_distance=0.005,
                    expected_net_quote_per_unit=0.001, now=quote_time)
        base.update(overrides)
        return paper_cycle(**base)

    def test_disabled_by_default_blocks_before_any_submission(self):
        class Boom:
            def submit(self, *args, **kwargs):
                raise AssertionError("submit must never be reached while disabled")
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "ledger.db")
            intents = Intents(str(Path(d) / "intents.db"))
            try:
                with mock.patch.dict(os.environ, DISABLED_ENV):
                    first = self.cycle(Ledger(path), intents, orders=Boom())
                    again = self.cycle(Ledger(path), intents, orders=Boom())
                self.assertEqual((first["status"], first["reason"]),
                                 ("BLOCKED", "PRACTICE_ORDERS_DISABLED"))
                self.assertEqual(again, first)
                with closing(sqlite3.connect(path)) as db:
                    kinds = sorted(k for (k,) in db.execute("SELECT kind FROM events"))
                    self.assertEqual(kinds, ["abstain", "decision"])
                self.assertEqual(intents.db.execute(
                    "SELECT count(*) FROM intents").fetchone()[0], 0)
            finally:
                intents.db.close()

    def test_enabled_submits_once_via_injected_transport(self):
        transport = FakeTransport()
        from practice_orders import PracticeOrders
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "ledger.db")
            intents = Intents(str(Path(d) / "intents.db"))
            try:
                orders = PracticeOrders("token", "demo-account", transport=transport)
                with mock.patch.dict(os.environ, PRACTICE_ENV):
                    first = self.cycle(Ledger(path), intents, orders=orders)
                    again = self.cycle(Ledger(path), intents, orders=orders)
                self.assertEqual(first["status"], "SENT_TO_PRACTICE")
                self.assertEqual(first["units"], 5000)
                self.assertEqual(again["status"], "DUPLICATE_INTENT")
                self.assertEqual(len(transport.requests), 1)
                request = transport.requests[0]
                self.assertTrue(request.full_url.endswith("/accounts/demo-account/orders"))
                self.assertIn("api-fxpractice", request.full_url)
                order = json.loads(request.data)["order"]
                self.assertEqual(order["timeInForce"], "FOK")
                self.assertEqual(order["units"], "5000")
                self.assertEqual(order["clientExtensions"]["id"], first["event_id"])
                with closing(sqlite3.connect(path)) as db:
                    kinds = sorted(k for (k,) in db.execute("SELECT kind FROM events"))
                self.assertEqual(kinds, ["decision", "intent"])
            finally:
                intents.db.close()

    def test_stale_quote_blocks_even_when_enabled(self):
        class Boom:
            def submit(self, *args, **kwargs):
                raise AssertionError("stale quotes must never submit")
        with tempfile.TemporaryDirectory() as d:
            intents = Intents(str(Path(d) / "intents.db"))
            try:
                with mock.patch.dict(os.environ, PRACTICE_ENV):
                    result = self.cycle(Ledger(str(Path(d) / "ledger.db")), intents,
                                        orders=Boom(),
                                        now=START + timedelta(minutes=2, seconds=30))
                self.assertEqual((result["status"], result["reason"]),
                                 ("BLOCKED", "STALE_OR_FUTURE_QUOTE"))
            finally:
                intents.db.close()


class MLGateTests(unittest.TestCase):
    def test_missing_ml_evidence_blocks_explicitly(self):
        with tempfile.TemporaryDirectory() as d:
            write_archive(d, [WILLIAMS])
            pair, bars, quotes, quote_bars = load_archive(d)
        report = research_comparison(pair, bars, quotes, quote_bars, units=10)
        self.assertEqual(report["ml"]["status"], "UNAVAILABLE")
        self.assertIn("BLOCK", report["ml"]["promotion"])
        self.assertIn("williams", report["rules_full"])
        self.assertTrue(report["promotion"].startswith("BLOCK"))
        json.dumps(report)

    def test_walk_forward_holdout_is_like_for_like(self):
        candles = []
        for i in range(420):
            o = 1.1 + 0.002 * math.sin(i / 7)
            c = o + 0.0003 * math.sin(i / 3)
            candles.append(candle(i, o, max(o, c) + 0.0005, min(o, c) - 0.0005, c,
                                  spread=0.0002))
        with tempfile.TemporaryDirectory() as d:
            write_archive(d, [candles])
            pair, bars, quotes, quote_bars = load_archive(d)
            # lightgbm is an optional model family; its native library is not
            # reliable on every platform, so pin it out for a deterministic test.
            with mock.patch.dict(sys.modules, {"lightgbm": None}):
                report = research_comparison(pair, bars, quotes, quote_bars, units=1000,
                                             ledger=Ledger(str(Path(d) / "ledger.db")))
        self.assertIn("results", report["ml"], msg=json.dumps(report["ml"]))
        self.assertIn("logistic", report["ml"]["results"])
        self.assertIn("momentum", report["ml"]["results"])
        self.assertIn("BLOCK", report["ml"]["promotion"])
        self.assertEqual(report["rules_holdout"]["start"],
                         (START + timedelta(minutes=330)).isoformat())
        self.assertIn("williams", report["rules_holdout"])
        self.assertIn("ledger_events_written", report)
        json.dumps(report)


class DashboardTests(unittest.TestCase):
    def test_empty_state_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(dashboard.mean_reversion_status(d),
                             {"report": None, "ledger": []})

    def test_report_and_ledger_counts(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "mr_report.json").write_text(json.dumps(
                {"pair": "EUR_USD", "promotion": "BLOCK: offline replay only",
                 "evidence": "historical_bid_ask",
                 "rules_full": {"williams": {"trades": 1}},
                 "ml": {"status": "UNAVAILABLE"}}))
            Ledger(str(Path(d) / "mean_reversion.sqlite")).record(
                "williams", "EUR_USD", "fill", "2026-01-05T00:02:00+00:00",
                {"side": "buy", "units": 10, "price": 92.5, "fee": 1.0}, "event-1")
            status = dashboard.mean_reversion_status(d)
        self.assertEqual(status["report"]["pair"], "EUR_USD")
        self.assertEqual(status["report"]["ml_status"], "UNAVAILABLE")
        self.assertEqual(status["ledger"], [
            {"strategy": "williams", "instrument": "EUR_USD", "kind": "fill", "count": 1}])


if __name__ == "__main__":
    unittest.main()
