import unittest,tempfile
from runtime import Ledger,risk_gate
from research import dataset
from oracle_fx import Bar
from datetime import datetime,timedelta,timezone
class Extended(unittest.TestCase):
    def test_ledger(self):
        with tempfile.TemporaryDirectory() as d:
            l=Ledger(d+'/ledger');l.record('1','test',{'a':1});l.record('1','test',{'a':1});self.assertEqual(l.db.execute('select count(*) from events').fetchone()[0],1)
            with self.assertRaises(ValueError):l.record('1','test',{'a':2})
    def test_risk(self):
        self.assertEqual(risk_gate(10000,.05,.0001,.001,.001,0),0)
        self.assertEqual(risk_gate(10000,0,.0001,.001,.001,0),25000)
        self.assertEqual(risk_gate(10000,0,.0001,-.001,.001,0),0)
    def test_features_no_future(self):
        t=datetime(2025,1,1,tzinfo=timezone.utc);b=[Bar(t+timedelta(minutes=i),1+i*.00001,1.0001+i*.00001,1+i*.00001,1.0001+i*.00001) for i in range(60)];a=dataset(b)[0];b[40]=Bar(b[40].time,2,2.1,2,2.1);self.assertEqual(a[2],dataset(b)[0][2])
