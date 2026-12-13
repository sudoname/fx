"""Read-only dashboard for Oracle FX bot #3 (waitress on 127.0.0.1:8789).

Reads status.json plus the ledger/state SQLite files in read-only mode.
Never writes state and has no order capability.
"""
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify

from fx_monitoring import summarize

STATE_DIR = Path(os.environ.get('FX_STATE_DIR', '.')).resolve()
app = Flask(__name__)


def read_only(name):
    return sqlite3.connect(f'file:{STATE_DIR / name}?mode=ro', uri=True)


def fills():
    try:
        db = read_only('ledger.sqlite')
    except sqlite3.OperationalError:
        return []
    rows = []
    for (payload,) in db.execute("SELECT payload FROM events WHERE kind='broker_transaction'"):
        t = json.loads(payload)
        if t.get('type') == 'ORDER_FILL':
            rows.append({'id': t['id'], 'time': t['time'], 'instrument': t.get('instrument'),
                         'units': t.get('units'), 'price': t.get('price'), 'pl': float(t.get('pl', 0))})
    db.close()
    rows.sort(key=lambda r: int(r['id']))
    return rows


def intents_tail(limit=20):
    try:
        db = read_only('state.sqlite')
    except sqlite3.OperationalError:
        return []
    rows = [{'id': i, 'strategy': s, 'status': st}
            for i, s, st in db.execute('SELECT id,strategy,status FROM intents ORDER BY rowid DESC LIMIT ?', (limit,))]
    db.close()
    return rows


def mean_reversion_status(state_dir=None):
    """Read-only summary of the mean-reversion research artifacts, if present."""
    root = Path(state_dir) if state_dir else STATE_DIR
    out = {}
    try:
        report = json.loads((root / 'mr_report.json').read_text())
        out['report'] = {'pair': report.get('pair'), 'promotion': report.get('promotion'),
                         'evidence': report.get('evidence'), 'rules_full': report.get('rules_full'),
                         'rules_holdout': report.get('rules_holdout'),
                         'ml_status': (report.get('ml') or {}).get('status')}
    except (FileNotFoundError, json.JSONDecodeError):
        out['report'] = None
    try:
        db = sqlite3.connect(f'file:{root / "mean_reversion.sqlite"}?mode=ro', uri=True)
        out['ledger'] = [{'strategy': s, 'instrument': i, 'kind': k, 'count': n}
                         for s, i, k, n in db.execute('SELECT strategy,instrument,kind,count(*) FROM events GROUP BY strategy,instrument,kind ORDER BY strategy,instrument,kind')]
        db.close()
    except sqlite3.OperationalError:
        out['ledger'] = []
    return out


@app.get('/api/status')
def api_status():
    try:
        status = json.loads((STATE_DIR / 'status.json').read_text())
    except FileNotFoundError:
        status = {}
    all_fills = fills()
    today = datetime.now(timezone.utc).date().isoformat()
    trades = [{'status': 'reconciled', 'net_pnl': f['pl']} for f in all_fills]
    return jsonify({
        'status': status,
        'stale': bool(status) and (datetime.now(timezone.utc) - datetime.fromisoformat(status['time'])).total_seconds() > 180,
        'totals': summarize(trades),
        'today_realized_pl': sum(f['pl'] for f in all_fills if f['time'][:10] == today),
        'recent_fills': all_fills[-50:][::-1],
        'recent_intents': intents_tail(),
        'mean_reversion': mean_reversion_status(),
    })


PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Oracle FX — Bot #3</title>
<style>
body{background:#0d1117;color:#c9d1d9;font-family:ui-monospace,Consolas,monospace;margin:2rem}
h1{font-size:1.2rem;color:#58a6ff} .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:.8rem;margin:1rem 0}
.card{background:#161b22;border:1px solid #30363d;border-radius:6px;padding:.8rem}
.card .k{font-size:.7rem;color:#8b949e;text-transform:uppercase} .card .v{font-size:1.1rem;margin-top:.3rem}
table{border-collapse:collapse;width:100%;margin:.5rem 0 1.5rem} th,td{border:1px solid #30363d;padding:.3rem .6rem;font-size:.8rem;text-align:left}
th{background:#161b22;color:#8b949e} .pos{color:#3fb950} .neg{color:#f85149} .warn{color:#d29922}
</style></head><body>
<h1>Oracle FX — Bot #3 <span id="badge"></span></h1>
<div class="grid" id="cards"></div>
<h1>Recent fills</h1><table id="fills"><thead><tr><th>time</th><th>instrument</th><th>units</th><th>price</th><th>pl</th></tr></thead><tbody></tbody></table>
<h1>Recent intents</h1><table id="intents"><thead><tr><th>id</th><th>strategy</th><th>status</th></tr></thead><tbody></tbody></table>
<h1>Mean-reversion research</h1><div id="mrmeta" style="font-size:.8rem;color:#8b949e;margin:.3rem 0"></div>
<table id="mr"><thead><tr><th>arm</th><th>trades</th><th>net (quote)</th><th>win rate</th><th>unresolved</th><th>fill coverage</th><th>open</th></tr></thead><tbody></tbody></table>
<table id="mrledger"><thead><tr><th>strategy</th><th>instrument</th><th>kind</th><th>count</th></tr></thead><tbody></tbody></table>
<script>
const fmt=(x,d=2)=>x==null?'—':Number(x).toFixed(d);
const cls=x=>x>0?'pos':x<0?'neg':'';
async function load(){
  const r=await fetch('api/status'); const d=await r.json(); const s=d.status||{};
  document.getElementById('badge').innerHTML=(d.stale?'<span class="warn">[STALE]</span> ':'')
    +(s.kill_switch?'<span class="neg">[KILL SWITCH]</span> ':'')
    +(s.orders_enabled?'':'<span class="warn">[ORDERS DISABLED]</span>');
  const cards=[['Instrument',s.instrument],['NAV',fmt(s.nav)],['Day P&L',`<span class="${cls(s.day_pnl)}">${fmt(s.day_pnl)}</span>`],
    ['Today realized',`<span class="${cls(d.today_realized_pl)}">${fmt(d.today_realized_pl)}</span>`],
    ['Total realized',`<span class="${cls(d.totals&&d.totals.net_pnl)}">${fmt(d.totals&&d.totals.net_pnl)}</span>`],
    ['Fills',d.totals?d.totals.reconciled:'—'],['Profit factor',fmt(d.totals&&d.totals.profit_factor)],
    ['Reconciled',s.reconciled?'yes':'<span class="neg">no</span>'],['Action',s.action||'—'],
    ['Position',s.position?`${s.position.long_units}/${s.position.short_units} (upl ${s.position.unrealized_pl})`:'none'],
    ['Last cycle',s.time?s.time.replace('T',' ').slice(0,19)+'Z':'—']];
  document.getElementById('cards').innerHTML=cards.map(([k,v])=>`<div class="card"><div class="k">${k}</div><div class="v">${v}</div></div>`).join('');
  document.querySelector('#fills tbody').innerHTML=(d.recent_fills||[]).map(f=>
    `<tr><td>${f.time.slice(0,19)}</td><td>${f.instrument||''}</td><td>${f.units||''}</td><td>${f.price||''}</td><td class="${cls(f.pl)}">${fmt(f.pl,4)}</td></tr>`).join('');
  document.querySelector('#intents tbody').innerHTML=(d.recent_intents||[]).map(i=>
    `<tr><td>${i.id}</td><td>${i.strategy}</td><td>${i.status}</td></tr>`).join('');
  const mr=d.mean_reversion||{}; const rep=mr.report;
  document.getElementById('mrmeta').innerHTML=rep?
    `pair ${rep.pair||'—'} · evidence ${rep.evidence||'—'} · ml ${rep.ml_status||'—'} · <span class="warn">${rep.promotion||''}</span>`:
    'no mr_report.json in state dir';
  document.querySelector('#mr tbody').innerHTML=rep&&rep.rules_full?Object.entries(rep.rules_full).map(([k,v])=>
    `<tr><td>${k}</td><td>${v.trades}</td><td class="${cls(v.net_quote)}">${fmt(v.net_quote,4)}</td><td>${fmt(v.win_rate)}</td><td>${v.unresolved}</td><td>${fmt(v.fill_coverage)}</td><td>${v.open_position?'<span class="warn">yes</span>':'no'}</td></tr>`).join(''):'';
  document.querySelector('#mrledger tbody').innerHTML=(mr.ledger||[]).map(e=>
    `<tr><td>${e.strategy}</td><td>${e.instrument}</td><td>${e.kind}</td><td>${e.count}</td></tr>`).join('');
}
load(); setInterval(load,30000);
</script></body></html>"""


@app.get('/')
def index():
    return PAGE


if __name__ == '__main__':
    from waitress import serve
    serve(app, host='127.0.0.1', port=int(os.environ.get('FX_DASHBOARD_PORT', '8789')))
