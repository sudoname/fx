import json, unittest, tempfile, hashlib, math
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from fx_lab_signals import Candle, directions, EXITS, NAMES, MODELS, fit, candles, pip
from fx_lab import Lab, phase, DAY, transition, update
from fx_lab_report import build, publish, inference, comparator
from run_fx_lab import cycle
from fx_execution import Intents
from runtime import Ledger

PAIR = "EUR_USD"
T = int(datetime(2026, 1, 6, 9, tzinfo=timezone.utc).timestamp())


def bars(n=240):
    result = []
    for i in range(n):
        x = 1.1 + i * 0.000001
        result.append(
            Candle(
                T + 60 * i,
                x,
                x + 0.00002,
                x - 0.00002,
                x,
                x + 0.0001,
                x + 0.00012,
                x + 0.00008,
                x + 0.0001,
                25,
            )
        )
    return result


class Forward(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lab = Lab(self.root / "test.sqlite")
        self.addCleanup(self.lab.db.close)
        self.db = self.lab.db

    def test_population(self):
        d, f = directions(bars(), PAIR, {})
        self.assertEqual(len(NAMES), 15)
        self.assertEqual(len(EXITS), 10)
        self.assertEqual(d["breakout"], 1)
        self.assertEqual(d["reversal"], 0)
        self.assertLess(f["ev"], 0)
        self.assertEqual(f["regime"], "floor")
        self.assertEqual(pip("USD_JPY"), 0.01)

    def test_next_open_and_full_rejection_ledger(self):
        w = bars(260)
        self.lab.ingest(PAIR, w[:240])
        self.assertEqual(
            self.db.execute("select count(*) from trades").fetchone()[0], 0
        )
        self.lab.ingest(PAIR, w)
        r = build(self.db)["cohorts"][0]
        a = r["arms"]
        self.assertEqual(r["rejected"], 21)
        self.assertEqual(a["gated/15"]["n"], 0)
        self.assertEqual(a["rejected"]["n"], 5)
        self.assertEqual(a["breakout/15"]["n"], 1)
        self.assertEqual(a["random/breakout/15"]["n"], 1)
        self.assertAlmostEqual(a["breakout/15"]["net"], -0.135)
        self.assertEqual(a["flat"]["equity"], 10000)
        self.assertEqual(len(a), 303)
        publish(self.db, self.root)
        self.assertIn("breakout/15", (self.root / "index.html").read_text())

    def test_restart(self):
        w = bars(245)
        self.lab.ingest(PAIR, w[:240])
        self.lab.ingest(PAIR, w)
        other = Lab(self.root / "test.sqlite")
        self.addCleanup(other.db.close)
        other.ingest(PAIR, w)
        self.assertEqual(build(other.db), build(self.db))
        self.assertEqual(
            self.db.execute("select count(*) from decisions").fetchone()[0], 6
        )

    def test_future_changes(self):
        w = bars(242)
        self.lab.ingest(PAIR, w[:240])
        before = self.db.execute("select data from decisions").fetchone()
        self.lab.ingest(PAIR, [replace(w[-2], volume=9999), w[-1]])
        self.assertEqual(
            before,
            self.db.execute("select data from decisions order by t limit 1").fetchone(),
        )

    def test_revision(self):
        w = bars()
        self.lab.ingest(PAIR, w)
        with self.assertRaises(ValueError):
            self.lab.ingest(PAIR, [replace(w[-1], volume=2)])

    def test_gap(self):
        w = bars(243)
        self.lab.ingest(PAIR, w[:240])
        self.lab.ingest(PAIR, w[242:])
        r = build(self.db)["cohorts"][0]
        self.assertEqual(r["gaps"], 1)
        self.assertGreater(r["unresolved"], 0)
        self.assertEqual(r["warmup"], 1)

    def test_stop_first(self):
        b = replace(bars()[-1], bh=1.15, ah=1.16, bl=1.0, al=1.01)
        for side in [1, -1]:
            p = dict(side=side, rule="2R", risk=0.001)
            self.assertEqual(transition(p, b, 0.000025), (p["stop"], "stop"))

    def test_trail_and_native(self):
        b = bars()[-1]
        s, i = directions(bars(), PAIR, {})
        p = dict(side=1, stop=1, rule="atr", opened=b.t, name="breakout")
        update(p, b, s, i)
        stop = p["stop"]
        i["atr"] = 1
        update(p, b, s, i)
        self.assertEqual(p["stop"], stop)
        p["rule"] = "native"
        s["breakout"] = -1
        update(p, b, s, i)
        self.assertEqual(p["close"], "native")

    def test_expiry(self):
        self.assertEqual(
            [phase(i * DAY) for i in (0, 14, 28, 56)],
            ["train", "validation", "holdout", "closed"],
        )
        w = bars()
        self.lab.ingest(PAIR, w)
        self.lab.ingest(PAIR, [replace(w[-1], t=w[-1].t + 28 * DAY)])
        self.assertTrue(build(self.db)["cohorts"][-1]["sealed"])

    def test_random_day_inference(self):
        a = {"daily": {str(k): 1 for k in range(21)}, "n": 35}
        b = {"daily": {str(k): 0 for k in range(21)}, "n": 35}
        self.assertEqual(inference(a, b, 0)["lower"], 1)
        self.assertEqual(inference(a, b, 1)["status"], "incomplete")
        self.assertEqual(inference(a, dict(b, n=10), 0)["status"], "underpowered")

    def test_mock_oanda(self):
        c = {
            "complete": True,
            "time": "2026-01-06T09:00:00Z",
            "bid": dict.fromkeys("ohlc", "1.1"),
            "ask": dict.fromkeys("ohlc", "1.1001"),
            "volume": 2,
        }
        raw = json.dumps({"candles": [c, dict(c, complete=False)]})
        client = Mock()
        client.candles.return_value = (
            [],
            dict(raw=raw, sha256=hashlib.sha256(raw.encode()).hexdigest()),
        )
        self.assertEqual(len(candles(client, PAIR, T + 60)), 1)
        self.assertFalse(cycle(self.lab, client, T + 60, [PAIR]))
        self.assertEqual(cycle(self.lab, client, T + 500, [PAIR]), [PAIR])
        client.candles.return_value[1]["sha256"] = "bad"
        with self.assertRaises(ValueError):
            candles(client, PAIR, T + 60)

    def test_training(self):
        w = bars(350)
        for i, b in enumerate(w):
            change = 0.001 * math.sin(i / 6)
            w[i] = Candle(
                b.t,
                *(
                    getattr(b, k) + change
                    for k in ("bo", "bh", "bl", "bc", "ao", "ah", "al", "ac")
                ),
                10
            )
        models = fit(w)
        self.assertEqual(set(models), set(MODELS))
        s, i = directions(w[-240:], PAIR, models)
        self.assertEqual(len(i["probs"]), 4)

    def test_practice_read_only(self):
        intents = Intents(str(self.root / "state.sqlite"))
        ledger = Ledger(str(self.root / "ledger.sqlite"))
        intents.reserve(
            "id",
            "breakout",
            json.dumps(dict(side=1, ask=1.1, time="2026-01-06T09:00:00+00:00")),
        )
        ledger.record(
            "order:id",
            "order_result",
            dict(
                result=dict(
                    orderFillTransaction=dict(
                        instrument=PAIR, price="1.1001", time="2026-01-06T09:00:01Z"
                    )
                )
            ),
        )
        intents.db.close()
        ledger.db.close()
        self.assertAlmostEqual(comparator(self.root)[PAIR]["mean_slippage_pips"], 1)

    def test_model_failure_is_local(self):
        model = Mock()
        model.predict_proba.side_effect = OSError("unavailable")
        out, info = directions(bars(), PAIR, {"lightgbm": model})
        self.assertEqual(out["breakout"], 1)
        self.assertEqual(out["lightgbm"], 0)
        self.assertNotIn("lightgbm", info["probs"])

    def test_rollover_flat(self):
        w = bars(242)
        start = int(datetime(2026, 1, 6, 21, 52, tzinfo=timezone.utc).timestamp())
        w = [replace(b, t=start + (i - 239) * 60) for i, b in enumerate(w)]
        self.lab.ingest(PAIR, w[:240])
        self.lab.ingest(PAIR, w)
        self.assertEqual(self.db.execute("select book from state").fetchone()[0], "{}")
        trade = self.db.execute(
            "select data from trades where arm='breakout/15'"
        ).fetchone()
        self.assertEqual(json.loads(trade[0])["reason"], "rollover")

    def test_each_pair_independent(self):
        from guardrails import PAIRS

        w = bars()
        for pair in PAIRS:
            self.lab.ingest(pair, w)
        self.assertEqual(len(build(self.db)["cohorts"]), 7)

    def test_full_sleeve_grid(self):
        w = bars()
        _, info = directions(w, PAIR, {})
        book = {}
        self.lab.step(PAIR, w[-1], "train", book, dict.fromkeys(NAMES, 1), info)
        self.assertEqual(len([k for k in book if k.startswith("random/")]), 150)
        for k in NAMES:
            for rule in EXITS:
                key = k + "/" + rule
                self.assertEqual(book[key]["signal"], book["random/" + key]["signal"])
        self.db.rollback()

    def test_gap_through_stop(self):
        b = bars()[-1]
        p = dict(side=1, entry=1.2, stop=1.19)
        self.assertEqual(transition(p, b, 0), (b.bo, "gap"))

    def test_reproducible_protocol(self):
        with self.db:
            self.db.execute("update registration set id='other'")
        with self.assertRaisesRegex(ValueError, "new cohort"):
            Lab(self.root / "test.sqlite")
