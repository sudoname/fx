#!/usr/bin/env python3
"""One-shot status report for all three trading bots on this server.

Reads each bot's local read-only dashboard API (no auth needed on 127.0.0.1)
plus systemd unit states. Prints a table: status, equity, daily P&L, total
P&L, open/closed trades, win rate. Stdlib only.

  bot #1  alps       127.0.0.1:8787  (Alpaca options paper)
  bot #2  oracle-rh  127.0.0.1:8788  (Robinhood data, local paper fills)
  bot #3  oracle-fx  127.0.0.1:8789  (OANDA FX practice)
"""
import json
import subprocess
import urllib.request


def fetch(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return json.load(r)
    except Exception as e:
        return {'_error': f'{type(e).__name__}: {e}'}


def services(*names):
    states = []
    for n in names:
        r = subprocess.run(['systemctl', 'is-active', n], capture_output=True, text=True)
        states.append((n, r.stdout.strip()))
    return states


def win_rate(wins, total):
    return f'{100 * wins / total:.0f}%' if total else '—'


def money(x):
    return f'{x:+,.2f}' if isinstance(x, (int, float)) else '—'


def alps():
    d = fetch('http://127.0.0.1:8787/api/daily')
    if '_error' in d:
        return {'name': 'alps #1', 'error': d['_error'], 'services': services('alps-bot', 'alps-scheduler', 'alps-dashboard')}
    a = d.get('account', {})
    return {
        'name': 'alps #1',
        'services': services('alps-bot', 'alps-scheduler', 'alps-dashboard'),
        'equity': None,
        'day_pnl': (a.get('closed_pnl') or 0) + (a.get('open_pnl') or 0),
        'total_pnl': a.get('total_pnl'),
        'open': a.get('open_positions'),
        'closed': a.get('total_trades'),
        'win': f"{a.get('win_rate', 0):.0f}%" if a.get('total_trades') else '—',
        'notes': f"confidence={d.get('confidence')}" if d.get('confidence') else '',
    }


def oracle_rh():
    k = fetch('http://127.0.0.1:8788/api/single-leg/kpis')
    p = fetch('http://127.0.0.1:8788/api/positions')
    if '_error' in k:
        return {'name': 'oracle-rh #2', 'error': k['_error'], 'services': services('oracle-rh-scheduler', 'oracle-rh-dashboard')}
    acct = p.get('account', {}) if '_error' not in p else {}
    return {
        'name': 'oracle-rh #2',
        'services': services('oracle-rh-scheduler', 'oracle-rh-dashboard'),
        'equity': acct.get('equity'),
        'day_pnl': k.get('today_realized'),
        'total_pnl': k.get('realized_total'),
        'open': k.get('open_positions'),
        'closed': k.get('closed_trades'),
        'win': win_rate(k.get('wins', 0), k.get('closed_trades', 0)),
        'notes': f"avg_return={k['avg_return_pct']:.1f}%" if isinstance(k.get('avg_return_pct'), (int, float)) else '',
    }


def oracle_fx():
    d = fetch('http://127.0.0.1:8789/api/status')
    if '_error' in d:
        return {'name': 'oracle-fx #3', 'error': d['_error'], 'services': services('fx-bot', 'fx-dashboard')}
    s, t = d.get('status', {}), d.get('totals') or {}
    fills = d.get('recent_fills') or []
    wins = sum(1 for f in fills if f.get('pl', 0) > 0)
    notes = [s.get('action', '')]
    if s.get('kill_switch'):
        notes.append('KILL SWITCH')
    if not s.get('reconciled', True):
        notes.append('UNRECONCILED')
    if d.get('stale'):
        notes.append('STALE')
    return {
        'name': 'oracle-fx #3',
        'services': services('fx-bot', 'fx-dashboard'),
        'equity': s.get('nav'),
        'day_pnl': s.get('day_pnl'),
        'total_pnl': t.get('net_pnl'),
        'open': 1 if s.get('position') else 0,
        'closed': t.get('reconciled'),
        'win': win_rate(wins, len(fills)),
        'notes': ' '.join(n for n in notes if n),
    }


def main():
    bots = [alps(), oracle_rh(), oracle_fx()]
    cols = ['bot', 'status', 'equity', 'day P&L', 'total P&L', 'open', 'closed', 'win%', 'notes']
    rows = []
    for b in bots:
        svc_bad = [f'{n}={s}' for n, s in b['services'] if s != 'active']
        status = 'DOWN: ' + ','.join(svc_bad) if svc_bad else 'running'
        if 'error' in b:
            rows.append([b['name'], status, '—', '—', '—', '—', '—', '—', 'api: ' + b['error']])
        else:
            rows.append([b['name'], status, money(b['equity']) if b['equity'] is not None else '—',
                         money(b['day_pnl']), money(b['total_pnl']),
                         str(b['open'] if b['open'] is not None else '—'),
                         str(b['closed'] if b['closed'] is not None else '—'),
                         b['win'], b.get('notes', '')])
    widths = [max(len(str(r[i])) for r in rows + [cols]) for i in range(len(cols))]
    line = '  '.join(c.ljust(w) for c, w in zip(cols, widths))
    print(line)
    print('-' * len(line))
    for r in rows:
        print('  '.join(str(c).ljust(w) for c, w in zip(r, widths)))


if __name__ == '__main__':
    main()
