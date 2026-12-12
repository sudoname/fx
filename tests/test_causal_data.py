import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from causal_data import candidates
class CausalTest(unittest.TestCase):
    def test_future_gap_does_not_remove_decision(self):
        t=datetime(2025,1,1,tzinfo=timezone.utc)
        bars=[SimpleNamespace(time=t+timedelta(minutes=i)) for i in [0,1,2,4,5]]
        rows=list(candidates(bars,2,2))
        self.assertEqual(rows[0]["index"],2)
        self.assertEqual(rows[0]["outcome_status"],"unresolved")
    def test_tail_retained(self):
        t=datetime(2025,1,1,tzinfo=timezone.utc)
        bars=[SimpleNamespace(time=t+timedelta(minutes=i)) for i in range(5)]
        rows=list(candidates(bars,2,2))
        self.assertEqual([r["outcome_status"] for r in rows],["observed","unresolved","unresolved"])
