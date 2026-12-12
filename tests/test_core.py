import unittest
from datetime import datetime, timedelta, timezone
from oracle_fx import Bar, replay, ev, validate
class Core(unittest.TestCase):
    def bars(self):
        t=datetime(2025,1,1,tzinfo=timezone.utc)
        return [Bar(t+timedelta(minutes=i),1+i*.001,1.0002+i*.001,1+i*.001,1.0002+i*.001) for i in range(60)]
    def test_ev(self): self.assertAlmostEqual(ev(.6,15,10,1.5),3.5)
    def test_flat(self): self.assertEqual(replay(self.bars(),'flat'),[])
    def test_next_bar(self):
        b=self.bars(); r=replay(b,'breakout',horizon=3)[0]; self.assertEqual(r['entry'],b[21].time.isoformat()); self.assertAlmostEqual(r['net_quote_currency'],1.8)
    def test_cost(self):
        b=self.bars(); a=replay(b,'breakout'); c=replay(b,'breakout',extra_cost=.001); self.assertAlmostEqual(a[0]['net_quote_currency']-c[0]['net_quote_currency'],1)
    def test_duplicate(self):
        with self.assertRaises(ValueError): validate([self.bars()[0]]*2)
    def test_gap(self): self.assertEqual(replay(self.bars()[::2],'breakout'),[])
    def test_crossed(self):
        with self.assertRaises(ValueError): Bar(self.bars()[0].time,2,1,1,2)
if __name__=='__main__': unittest.main()
