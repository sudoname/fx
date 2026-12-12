"""Read-only OANDA practice connectivity and durable shadow ledger."""
import os,json,sqlite3,urllib.request,urllib.parse,math
from datetime import datetime,timezone
BASE='https://api-fxpractice.oanda.com/v3'
class Broker:
    def __init__(self,token,account):
        if not token or not account: raise ValueError('practice credentials required')
        self.token=token; self.account=urllib.parse.quote(account,safe='')
    def get(self,path,params=None):
        url=BASE+'/accounts/'+self.account+'/'+path+'?'+urllib.parse.urlencode(params or {})
        with urllib.request.urlopen(urllib.request.Request(url,headers={'Authorization':'Bearer '+self.token}),timeout=30) as r:return json.load(r)
    def summary(self):return self.get('summary')
    def prices(self,pairs):return self.get('pricing',{'instruments':','.join(pairs)})
    def transactions(self,cursor):return self.get('transactions/sinceid',{'id':cursor})
class Ledger:
    def __init__(self,path):
        self.db=sqlite3.connect(path); self.db.execute('CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL)')
    def record(self,id,kind,payload):
        data=json.dumps(payload,sort_keys=True,allow_nan=False)
        with self.db:
            old=self.db.execute('SELECT kind,payload FROM events WHERE id=?',(id,)).fetchone()
            if old and old!=(kind,data):raise ValueError('conflicting event')
            self.db.execute('INSERT OR IGNORE INTO events VALUES(?,?,?)',(id,kind,data))
    def reconcile(self,broker,cursor):
        data=broker.transactions(cursor)
        for t in data['transactions']:self.record('broker:'+t['id'],'broker_transaction',t)
        return data['lastTransactionID']
def risk_gate(nav,drawdown,spread,expected_net,stop_distance,existing_risk,conversion=1):
    values=[nav,drawdown,spread,expected_net,stop_distance,existing_risk,conversion]
    if not all(math.isfinite(x) for x in values) or nav<=0 or min(drawdown,spread,existing_risk)<0 or stop_distance<=0 or conversion<=0:return 0
    if drawdown>=.05 or expected_net<=0 or spread>stop_distance*.2:return 0
    return max(0,int(min(nav*.0025,nav*.01-existing_risk)/(stop_distance*conversion)))
