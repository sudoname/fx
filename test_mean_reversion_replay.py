import unittest
from datetime import datetime, timedelta, timezone
from mean_reversion_replay import Bar, Quote, compare, replay, replay_quotes

class ReplayTests(unittest.TestCase):
    def test_next_open(self):
        bars=[Bar("01",99,100,90,99),Bar("02",99,100,90,90),
              Bar("03",92,103,90,102),Bar("04",101,103,99,102)]
        r=replay(bars,"williams",0,0)
        self.assertEqual(r["trades"][0]["entry"],"03")
        self.assertEqual(r["trades"][0]["exit"],"04")
        self.assertAlmostEqual(r["net"],5000*(101-92)/92)
        self.assertEqual(r["promotion"],"BLOCK")
    def test_no_future_fill(self):
        bars=[Bar("01",99,100,90,99),Bar("02",99,100,90,90)]
        self.assertEqual(replay(bars,"williams")["trades"],[])
    def test_order(self):
        b=Bar("01",1,1,1,1)
        with self.assertRaises(ValueError):
            replay([b,b],"triple")
    def test_matrix(self):
        self.assertEqual(len(compare([])),9)

    def test_quote_replay_uses_executable_sides_after_bar_close(self):
        start = datetime(2026, 1, 5, tzinfo=timezone.utc)
        bars = [Bar(start, 99, 100, 90, 99),
                Bar(start + timedelta(minutes=1), 99, 100, 90, 90),
                Bar(start + timedelta(minutes=2), 92, 103, 90, 102)]
        quotes = [Quote(start + timedelta(seconds=119), 90, 91),
                  Quote(start + timedelta(seconds=121), 91, 93),
                  Quote(start + timedelta(seconds=183), 101, 103)]
        result = replay_quotes(bars, quotes, "williams", units=10, commission=1,
                               spread_multiplier=2, slippage=0.5)
        trade, = result["trades"]
        self.assertEqual(trade["entry"], quotes[1].timestamp.isoformat())
        self.assertEqual(trade["entry_price"], 94.5)
        self.assertEqual(trade["exit_price"], 99.5)
        self.assertEqual(result["net"], 48)

    def test_quote_replay_does_not_fill_with_late_quote(self):
        start = datetime(2026, 1, 5, tzinfo=timezone.utc)
        bars = [Bar(start, 99, 100, 90, 99),
                Bar(start + timedelta(minutes=1), 99, 100, 90, 90)]
        quote = Quote(start + timedelta(seconds=126), 90, 91)
        result = replay_quotes(bars, [quote], "williams", units=10)
        self.assertEqual(result["unresolved"], [
            {"decision": (start + timedelta(minutes=2)).isoformat(), "side": "buy"}
        ])
        self.assertIsNone(result["open_position"])
