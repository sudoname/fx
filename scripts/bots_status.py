#!/usr/bin/env python3
"""One-shot status report for all trading bots on this server.

Reads each bot's local read-only dashboard API (no auth needed on 127.0.0.1)
or local state files, plus systemd unit states. Prints a table: status,
equity, daily P&L, total P&L, open/closed trades, win rate. Stdlib only.

  bot #1  alps       127.0.0.1:8787  (Alpaca options paper)
  bot #2  oracle-rh  127.0.0.1:8788  (Robinhood data, local paper fills)
  bot #3  oracle-fx  127.0.0.1:8789  (OANDA FX practice)
  bot #4  dt-orb     cron + sqlite   (SPY ORB options, Alpaca paper)
  lab     fx-lab     report.json     (FX forward lab, shadow only, no orders)
"""
import json
import subprocess
import time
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
    # /api/daily is the legacy spread-trade report and is always empty for the
    # single-leg scheduler; the single-leg endpoints read the live stores
    # (active_trades.json / trading_history.json / episodes.db).
    k = fetch('http://127.0.0.1:8787/api/single-leg/kpis')
    if '_error' in k:
        return {'name': 'alps #1', 'error': k['_error'], 'services': services('alps-bot', 'alps-scheduler', 'alps-dashboard')}
    p = fetch('http://127.0.0.1:8787/api/single-leg/positions')
    open_pl = sum(x.get('unrealized_pl') or 0 for x in p.get('positions', [])) if '_error' not in p else None
    notes = []
    if isinstance(k.get('profit_factor'), (int, float)):
        notes.append(f"pf={k['profit_factor']:.2f}")
    if isinstance(k.get('sharpe_ratio'), (int, float)):
        notes.append(f"sharpe={k['sharpe_ratio']:.2f}")
    if isinstance(open_pl, (int, float)) and k.get('open_positions'):
        notes.append(f"open_pl={open_pl:+,.2f}")
    return {
        'name': 'alps #1',
        'services': services('alps-bot', 'alps-scheduler', 'alps-dashboard'),
        'equity': None,
        'day_pnl': k.get('today_realized'),
        'total_pnl': k.get('realized_total'),
        'open': k.get('open_positions'),
        'closed': k.get('closed_trades'),
        'win': win_rate(k.get('wins', 0), k.get('closed_trades', 0)),
        'notes': ' '.join(notes),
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


def dt():
    """SPY ORB options paper trader (cron-driven, not systemd).

    Equity and P&L come from Alpaca paper-account snapshots in the local
    evidence DB; the public dt dashboard intentionally omits monetary P&L.
    """
    import sqlite3
    from datetime import datetime, timezone
    root = '/var/www/dt.lasgidi.ng'
    out = {'name': 'dt-orb #4', 'services': []}
    try:
        db = sqlite3.connect(f'file:{root}/data/forward_evidence.sqlite?mode=ro', uri=True)
        latest = json.loads(db.execute(
            "SELECT payload_json FROM evidence WHERE kind='account_snapshot' ORDER BY observed_at DESC LIMIT 1").fetchone()[0])
        first = json.loads(db.execute(
            "SELECT payload_json FROM evidence WHERE kind='account_snapshot' ORDER BY observed_at ASC LIMIT 1").fetchone()[0])
        last_run = db.execute("SELECT MAX(observed_at) FROM evidence").fetchone()[0]
        db.close()
    except Exception as e:
        return {'name': 'dt-orb #4', 'error': f'{type(e).__name__}: {e}', 'services': []}
    equity = float(latest['equity'])
    out.update({
        'equity': equity,
        'day_pnl': equity - float(latest['last_equity']),
        'total_pnl': equity - float(first['last_equity']),
        'open': len(latest.get('positions', [])),
        'win': '—',  # monetary outcomes are kept private by dt's protocol
    })
    notes = []
    try:
        dash = json.load(open(f'{root}/results/dashboard_data.json'))
        gate = dash['daily']['latest'].get('gate', {})
        out['closed'] = gate.get('entry_fills')
        notes.append(f"gate={gate.get('promotion', '?')}")
        health = dash['daily']['latest'].get('health', {})
        if not all(health.values()):
            notes.append('HEALTH: ' + ','.join(k for k, v in health.items() if not v))
    except Exception:
        out['closed'] = None
    # Cron freshness: only alarming when stale during US market hours (13-21 UTC Mon-Fri).
    age_min = (datetime.now(timezone.utc) - datetime.fromisoformat(last_run)).total_seconds() / 60
    now = datetime.now(timezone.utc)
    in_window = now.weekday() < 5 and 13 <= now.hour < 21
    if in_window and age_min > 5:
        out['cron_stale'] = True
    notes.append(f'last_run={age_min:.0f}m ago' if age_min < 90 else f'last_run={age_min / 60:.1f}h ago')
    out['notes'] = ' '.join(notes)
    return out


def fx_lab():
    """FX forward lab: shadow strategy cohorts, no orders (see docs/FX_LAB.md).

    Reads the report.json the collector publishes every 15 minutes. Shows
    cohort progress, data quality and feed freshness — there is no money
    here by design, so the P&L columns stay empty.
    """
    out = {'name': 'fx-lab', 'services': services('fx-lab')}
    try:
        with open('/var/lib/fx-lab/data/dashboard/report.json') as f:
            r = json.load(f)
    except Exception as e:
        out['error'] = f'{type(e).__name__}: {e}'
        return out

    def lab_phase(days):
        return ('train' if days < 14 else 'validation' if days < 28
                else 'holdout' if days < 56 else 'closed')

    pairs = {}
    for c in r.get('cohorts', []):
        p = pairs.setdefault(c['pair'], {'last': 0, 'start': None, 'decisions': 0,
                                         'gaps': 0, 'unresolved': 0})
        p['last'] = max(p['last'], c.get('last', 0))
        p['start'] = p['start'] if p['start'] is not None else c.get('start')
        p['decisions'] += c.get('decisions') or 0
        p['gaps'] += c.get('gaps') or 0
        p['unresolved'] += c.get('unresolved') or 0
    phases = {}
    for p in pairs.values():
        if p['start'] is not None:
            k = lab_phase((p['last'] - p['start']) / 86400)
            phases[k] = phases.get(k, 0) + 1
    notes = [f'{len(pairs)} pairs', ' '.join(f'{k}={v}' for k, v in phases.items())]
    gaps = sum(p['gaps'] for p in pairs.values())
    unresolved = sum(p['unresolved'] for p in pairs.values())
    if gaps or unresolved:
        notes.append(f'gaps={gaps} unresolved={unresolved}')
    if pairs:
        age = time.time() - max(p['last'] for p in pairs.values())
        notes.append(f'feed {age / 60:.0f}m ago' if age < 5400 else f'feed {age / 3600:.1f}h ago')
    return {
        'name': 'fx-lab',
        'services': out['services'],
        'equity': None,
        'day_pnl': None,
        'total_pnl': None,
        'open': None,
        'closed': sum(p['decisions'] for p in pairs.values()) or None,
        'win': '—',
        'notes': ' '.join(n for n in notes if n),
    }


def main():
    bots = [alps(), oracle_rh(), oracle_fx(), dt(), fx_lab()]
    cols = ['bot', 'status', 'equity', 'day P&L', 'total P&L', 'open', 'closed', 'win%', 'notes']
    rows = []
    for b in bots:
        svc_bad = [f'{n}={s}' for n, s in b['services'] if s != 'active']
        if svc_bad:
            status = 'DOWN: ' + ','.join(svc_bad)
        elif b.get('cron_stale'):
            status = 'STALE CRON'
        elif not b['services']:
            status = 'cron'
        else:
            status = 'running'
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
