"""Oracle FX bot #3: 24/7 practice-only runner.

Each minute: reconcile ledger, refresh account state, manage time-based exits,
compute a breakout signal with a conservative EV heuristic, and submit at most
one guarded practice order per instrument per minute through the fail-closed
guardrails path. A kill-switch file ($FX_STATE_DIR/KILL) blocks all new orders
and closes nothing; removal resumes trading. Live trading is impossible: only
the practice host exists in this codebase.
"""
import json
import logging
import math
import os
import re
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fx_execution import Intents
from guardrails import AccountState, Proposal
from oracle_fx import PracticeData, signal
from practice_orders import PRACTICE_BASE, PracticeOrders
from runtime import Broker, Ledger

log = logging.getLogger('fx-bot')


def parse_oanda_time(value):
    # OANDA returns RFC3339 with nanoseconds; Python handles at most microseconds.
    value = re.sub(r'(\.\d{6})\d+', r'\1', value.replace('Z', '+00:00'))
    return datetime.fromisoformat(value)


class KV:
    def __init__(self, db):
        self.db = db
        self.db.execute('CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT NOT NULL)')

    def get(self, key, default=None):
        row = self.db.execute('SELECT value FROM kv WHERE key=?', (key,)).fetchone()
        return row[0] if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute('INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, str(value)))

    def delete(self, key):
        with self.db:
            self.db.execute('DELETE FROM kv WHERE key=?', (key,))


class Bot:
    def __init__(self):
        self.token = os.environ['OANDA_API_TOKEN']
        self.account = os.environ['OANDA_ACCOUNT_ID']
        self.instrument = os.environ.get('FX_INSTRUMENT', 'EUR_USD')
        self.horizon = int(os.environ.get('FX_HORIZON_MINUTES', '15'))
        self.lookback = int(os.environ.get('FX_LOOKBACK', '20'))
        self.extra_cost = float(os.environ.get('FX_EXTRA_COST', '0.00005'))
        # Assumed edge as a fraction of stop distance. At the historical 0.1
        # default the 5-pip stop floor made expected_net = -spread in calm
        # markets, so the bot could never trade outside volatility spikes.
        self.edge_fraction = float(os.environ.get('FX_EDGE_FRACTION', '0.25'))
        self.state_dir = Path(os.environ.get('FX_STATE_DIR', '.')).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.kill_file = self.state_dir / 'KILL'
        self.broker = Broker(self.token, self.account)
        self.data = PracticeData(self.token)
        self.orders = PracticeOrders(self.token, self.account)
        self.ledger = Ledger(str(self.state_dir / 'ledger.sqlite'))
        self.intents = Intents(str(self.state_dir / 'state.sqlite'))
        self.kv = KV(self.intents.db)

    # --- broker helpers (practice host only) ---

    def open_position(self):
        for p in self.broker.get('openPositions').get('positions', []):
            if p['instrument'] == self.instrument:
                return p
        return None

    def close_position(self, position):
        body = {}
        if float(position['long']['units']):
            body['longUnits'] = 'ALL'
        if float(position['short']['units']):
            body['shortUnits'] = 'ALL'
        req = urllib.request.Request(
            PRACTICE_BASE + '/accounts/' + urllib.parse.quote(self.account, safe='') + '/positions/' + self.instrument + '/close',
            data=json.dumps(body).encode('utf8'), method='PUT',
            headers={'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    # --- account/state tracking ---

    def reconcile(self, summary):
        cursor = self.kv.get('cursor')
        if cursor is None:
            # First run: start the cursor at the current head instead of importing history.
            cursor = summary['lastTransactionID']
        self.kv.set('cursor', self.ledger.reconcile(self.broker, cursor))

    def account_state(self, summary, reconciled):
        nav = float(summary['account']['NAV'])
        day_key = 'day_nav:' + datetime.now(timezone.utc).date().isoformat()
        if self.kv.get(day_key) is None:
            self.kv.set(day_key, nav)
        peak = max(nav, float(self.kv.get('peak_nav', nav)))
        self.kv.set('peak_nav', peak)
        return AccountState(
            nav=nav, starting_day_nav=float(self.kv.get(day_key)), peak_nav=peak,
            open_risk_account_currency=0.0, account_currency_per_quote_currency=1.0,
            reconciled=reconciled)

    # --- strategy ---

    def propose(self, bars, pricing):
        side = signal(bars, 'breakout', self.lookback)
        if not side:
            return None, 'NO_SIGNAL'
        price = pricing['prices'][0]
        bid, ask = float(price['bids'][0]['price']), float(price['asks'][0]['price'])
        quote_time = parse_oanda_time(price['time'])
        mids = [b.mid for b in bars]
        moves = [abs(b - a) for a, b in zip(mids, mids[1:])]
        if len(moves) < 10:
            return None, 'INSUFFICIENT_HISTORY'
        sigma = statistics.pstdev(moves) * math.sqrt(self.horizon)
        pip = 0.01 if self.instrument.endswith('_JPY') else 0.0001
        stop_distance = max(5 * pip, 3 * sigma)
        # Conservative heuristic: assume a small edge fraction of the stop distance,
        # net of spread and assumed costs. Abstain unless positive.
        expected_net = self.edge_fraction * stop_distance - (ask - bid) - self.extra_cost
        if expected_net <= 0:
            return None, 'NO_POSITIVE_EV'
        event_id = f'{self.instrument}-{bars[-1].time.strftime("%Y%m%dT%H%M")}'
        return Proposal(instrument=self.instrument, side=side,
                        expected_net_quote_per_unit=expected_net, stop_distance=stop_distance,
                        bid=bid, ask=ask, quote_time=quote_time, event_id=event_id), 'PROPOSED'

    # --- main cycle ---

    def cycle(self):
        now = datetime.now(timezone.utc)
        summary = self.broker.summary()
        reconciled = True
        try:
            self.reconcile(summary)
        except Exception:
            log.exception('reconcile failed')
            reconciled = False
        account = self.account_state(summary, reconciled)
        kill = self.kill_file.exists()
        position = self.open_position()
        action = 'IDLE'
        if position:
            opened = self.kv.get('opened:' + self.instrument)
            if opened is None:
                opened = now.isoformat()
                self.kv.set('opened:' + self.instrument, opened)
            if now - datetime.fromisoformat(opened) >= timedelta(minutes=self.horizon):
                result = self.close_position(position)
                self.ledger.record('close:' + self.instrument + ':' + now.strftime('%Y%m%dT%H%M'), 'position_close', result)
                self.kv.delete('opened:' + self.instrument)
                action = 'CLOSED_POSITION'
            else:
                action = 'HOLDING'
        else:
            self.kv.delete('opened:' + self.instrument)
            bars, _ = self.data.candles(self.instrument, (now - timedelta(minutes=self.lookback + 40)).isoformat(), now.isoformat())
            pricing = self.broker.prices([self.instrument])
            proposal, action = self.propose(bars, pricing)
            if proposal and kill:
                action = 'KILL_SWITCH_ACTIVE'
            elif proposal:
                if not self.intents.reserve(proposal.event_id, 'breakout', json.dumps({
                        'side': proposal.side, 'stop': proposal.stop_distance,
                        'bid': proposal.bid, 'ask': proposal.ask, 'time': now.isoformat()})):
                    action = 'DUPLICATE_INTENT'
                else:
                    result = self.orders.submit(proposal, account, now=now)
                    with self.intents.db:
                        self.intents.db.execute('UPDATE intents SET status=? WHERE id=?', (result['status'], proposal.event_id))
                    self.ledger.record('order:' + proposal.event_id, 'order_result', result)
                    if result['status'] == 'SENT_TO_PRACTICE':
                        self.kv.set('opened:' + self.instrument, now.isoformat())
                    action = result['status'] + (':' + result.get('reason', '') if 'reason' in result else '')
        self.write_status(now, account, kill, position, action)
        log.info('%s nav=%.2f reconciled=%s kill=%s %s', self.instrument, account.nav, reconciled, kill, action)

    def write_status(self, now, account, kill, position, action):
        status = {
            'bot': 'oracle-fx #3', 'instrument': self.instrument, 'time': now.isoformat(),
            'nav': account.nav, 'starting_day_nav': account.starting_day_nav, 'peak_nav': account.peak_nav,
            'day_pnl': account.nav - account.starting_day_nav, 'reconciled': account.reconciled,
            'kill_switch': kill, 'action': action,
            'position': {'instrument': position['instrument'],
                         'long_units': position['long']['units'], 'short_units': position['short']['units'],
                         'unrealized_pl': position.get('unrealizedPL')} if position else None,
            'horizon_minutes': self.horizon,
            'orders_enabled': os.environ.get('OANDA_PAPER_ORDERS_ENABLED') == '1',
        }
        tmp = self.state_dir / 'status.json.tmp'
        tmp.write_text(json.dumps(status, indent=2))
        os.replace(tmp, self.state_dir / 'status.json')

    def run(self):
        interval = int(os.environ.get('FX_LOOP_SECONDS', '15'))
        log.info('starting: instrument=%s state=%s interval=%ss orders_enabled=%s',
                 self.instrument, self.state_dir, interval, os.environ.get('OANDA_PAPER_ORDERS_ENABLED'))
        while True:
            try:
                self.cycle()
            except urllib.error.HTTPError as e:
                # Transient broker-side errors (e.g. practice-API 504s) are
                # expected occasionally; the next cycle retries. Keep the log
                # at one warning line instead of a full traceback.
                if 500 <= e.code < 600:
                    log.warning('cycle skipped: broker %s %s', e.code, e.reason)
                else:
                    log.exception('cycle failed')
            except Exception:
                log.exception('cycle failed')
            # Align to the next interval boundary plus a small buffer for candle completion.
            now = time.time()
            time.sleep(interval - now % interval + 2)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    Bot().run()
