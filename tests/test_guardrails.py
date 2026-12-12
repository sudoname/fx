import unittest
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from guardrails import Authorization, AccountState, Proposal, authorize, environment_allows_practice
from practice_orders import PracticeOrders

T=datetime(2026,12,1,tzinfo=timezone.utc)
P=Proposal('EUR_USD',1,.0003,.0010,1.1000,1.1001,T,'research-001')
A=AccountState(10000,10000,10000,0,1,True)

class GuardrailsTest(unittest.TestCase):
    def test_disabled_by_default(self): self.assertEqual(authorize(P,A,now=T).reason,'PRACTICE_ORDERS_DISABLED')
    def test_authorized_size(self):
        result=authorize(P,A,now=T,practice_enabled=True)
        self.assertEqual(result,Authorization(True,'PRACTICE_RISK_GATE_PASSED',10000))
    def test_stale_quote(self): self.assertEqual(authorize(P,A,now=T+timedelta(minutes=1),practice_enabled=True).reason,'STALE_OR_FUTURE_QUOTE')
    def test_drawdown(self):
        account=AccountState(9000,10000,10000,0,1,True)
        self.assertEqual(authorize(P,account,now=T,practice_enabled=True).reason,'DAILY_LOSS_LIMIT')
    def test_unreconciled(self):
        account=AccountState(10000,10000,10000,0,1,False)
        self.assertEqual(authorize(P,account,now=T,practice_enabled=True).reason,'UNRECONCILED_ACCOUNT')
    def test_negative_ev(self):
        from dataclasses import replace
        self.assertEqual(authorize(replace(P,expected_net_quote_per_unit=-1),A,now=T,practice_enabled=True).reason,'NONPOSITIVE_EXPECTED_VALUE')
    def test_reject_live_flag(self):
        with patch.dict('os.environ',{'OANDA_ENVIRONMENT':'practice','OANDA_PAPER_ORDERS_ENABLED':'1','OANDA_LIVE_TRADING_ENABLED':'true'}):
            self.assertFalse(environment_allows_practice())
    def test_no_post_when_disabled(self):
        def forbidden(*args,**kwargs): raise AssertionError('Transport must never be called')
        broker=PracticeOrders('abc','123',forbidden)
        with patch.dict('os.environ',{'OANDA_ENVIRONMENT':'practice','OANDA_PAPER_ORDERS_ENABLED':'0'}):
            self.assertEqual(broker.submit(P,A,now=T)['status'],'BLOCKED')

if __name__=='__main__': unittest.main()
