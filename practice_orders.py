"""OANDA practice-only market entry; disabled unless explicit flags and reconciled state.

Intentionally contains no live API hostname or live execution pathway.
"""
import json
import urllib.request
from guardrails import authorize, environment_allows_practice

PRACTICE_BASE = 'https://api-fxpractice.oanda.com/v3'

class PracticeOrders:
    def __init__(self, token: str, account_id: str, transport=None):
        if not token or not account_id or '/' in account_id:
            raise ValueError('practice credentials required')
        self.token, self.account_id = token, account_id
        self.transport = transport or urllib.request.urlopen

    def submit(self, proposal, state, *, now=None):
        decision = authorize(proposal, state, now=now, practice_enabled=environment_allows_practice())
        if not decision.allowed:
            return {'status':'BLOCKED', 'reason':decision.reason}
        # Stop loss is broker-side at inception. No external endpoint can be selected.
        distance = proposal.stop_distance
        stop_price = proposal.ask-distance if proposal.side == 1 else proposal.bid+distance
        decimals = 3 if proposal.instrument.endswith('_JPY') else 5
        if stop_price <= 0:
            return {'status':'BLOCKED', 'reason':'INVALID_STOP_PRICE'}
        body = {'order':{'type':'MARKET','instrument':proposal.instrument,
                         'units':str(proposal.side*decision.units),
                         'timeInForce':'FOK','positionFill':'DEFAULT',
                         'stopLossOnFill':{'price':f'{stop_price:.{decimals}f}'},
                         'clientExtensions':{'id':proposal.event_id}}}
        req=urllib.request.Request(
            PRACTICE_BASE+'/accounts/'+self.account_id+'/orders',
            data=json.dumps(body).encode('utf8'), method='POST',
            headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        with self.transport(req,timeout=30) as response:
            result=json.load(response)
        return {'status':'SENT_TO_PRACTICE','result':result}
