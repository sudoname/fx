#!/usr/bin/env python3
"""Replay the forward-lab protocol over pulled OANDA history.

Feeds historical M1 bars through the exact code the live shadow collector
runs (fx_lab.Lab): same 15 entries x 10 exits, costs, matched random
controls, cohort phases and holdout inference. The year is split into
consecutive 56-day cohorts per pair; each cohort gets its own sqlite and
report, then results are pooled in pips.

A good backtest here can only *disqualify* ideas cheaply. Promotion to live
still requires fresh forward cohorts (docs/FX_LAB_PROMOTION.md).

Usage:
  python scripts/backtest_fx_lab.py /var/lib/fx-backtest/history.sqlite \
      /var/lib/fx-backtest/replay
"""
import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fx_lab import Lab, DAY
from fx_lab_signals import Candle, pip
from fx_lab_report import build
from guardrails import PAIRS

COHORT = 56 * DAY
CHUNK = 1440  # bars per ingest transaction (one day)


def load(src, pair, lo, hi):
    rows, bad = [], 0
    for r in src.execute(
        'SELECT t,bo,bh,bl,bc,ao,ah,al,ac,volume FROM bars'
        ' WHERE pair=? AND t>=? AND t<? ORDER BY t', (pair, lo, hi)):
        try:
            rows.append(Candle(*r))
        except ValueError:
            bad += 1  # rejected by the lab's own bar validation; becomes a gap
    return rows, bad


def summarize(reports, out):
    pooled = {}
    for r in reports:
        for c in r['cohorts']:
            for arm, a in (c.get('arms') or {}).items():
                if not a.get('n'):
                    continue
                g = pooled.setdefault(c['phase'], {}).setdefault(
                    arm, dict(n=0, wins=0, net_pips=0.0, estimated=0, significant=0))
                g['n'] += a['n']
                g['wins'] += a['wins']
                g['net_pips'] += a['net'] / (1000 * pip(c['pair']))
                cmp = a.get('comparison') or {}
                if cmp.get('status') == 'estimated':
                    g['estimated'] += 1
                    if cmp.get('p_adj', 1) < 0.05 and cmp.get('lower', -1) > 0:
                        g['significant'] += 1
    for arms in pooled.values():
        for g in arms.values():
            g['pips_per_trade'] = g['net_pips'] / g['n']
            g['win_rate'] = g['wins'] / g['n']
    (out / 'summary.json').write_text(json.dumps(pooled, sort_keys=True, indent=1))
    for phase in ('validation', 'holdout'):
        arms = pooled.get(phase)
        if not arms:
            continue
        real = sorted(
            ((g['net_pips'], arm, g) for arm, g in arms.items()
             if not arm.startswith(('random/', 'rejected')) and '/' in arm),
            reverse=True)
        print(f'\n== {phase} (pooled across pairs and cohorts, net pips) ==')
        print(f'{"arm":<24}{"n":>7}{"net_pips":>12}{"per_trade":>11}{"win%":>7}'
              f'{"est":>5}{"sig":>5}')
        for net, arm, g in real[:12] + [(None, '...', None)] + real[-12:]:
            if g is None:
                print(arm)
                continue
            print(f'{arm:<24}{g["n"]:>7}{net:>12.1f}{g["pips_per_trade"]:>11.3f}'
                  f'{g["win_rate"]*100:>6.0f}%{g["estimated"]:>5}{g["significant"]:>5}')
    sig = [(arm, g) for arm, g in pooled.get('holdout', {}).items()
           if g['significant']]
    print(f'\nholdout arms beating matched random controls (Bonferroni): '
          f'{len(sig)}' + (' -> ' + ', '.join(a for a, _ in sig) if sig else ''))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('history', type=Path)
    ap.add_argument('out', type=Path)
    ap.add_argument('--pairs', nargs='+', choices=sorted(PAIRS),
                    default=sorted(PAIRS))
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f'file:{a.history.resolve().as_posix()}?mode=ro', uri=True)
    t0, t1 = src.execute('SELECT min(t), max(t) FROM bars').fetchone()
    reports = []
    start, k = t0, 0
    while start + DAY < t1:
        done = a.out / f'cohort_{k:02d}.json'
        if done.exists():  # resume: completed cohorts keep their reports
            reports.append(json.loads(done.read_text()))
            start += COHORT
            k += 1
            continue
        began = time.time()
        path = a.out / f'cohort_{k:02d}.sqlite'
        path.unlink(missing_ok=True)  # partial run from a previous attempt
        lab = Lab(path)
        bad_total = 0
        for pair in a.pairs:
            rows, bad = load(src, pair, start, min(start + COHORT + DAY, t1 + 60))
            bad_total += bad
            if len(rows) < 300:
                continue
            lab.ingest(pair, rows[:240])
            for i in range(240, len(rows), CHUNK):
                lab.ingest(pair, rows[i:i + CHUNK])
            print(f'cohort {k:02d} {pair}: {len(rows)} bars'
                  + (f' ({bad} invalid)' if bad else ''), flush=True)
        report = build(lab.db)
        lab.db.close()
        (a.out / f'cohort_{k:02d}.json').write_text(
            json.dumps(report, sort_keys=True))
        reports.append(report)
        path.unlink()  # ~3 GB per cohort; the JSON report is the artifact
        print(f'cohort {k:02d} done in {time.time() - began:.0f}s'
              + (f', {bad_total} invalid bars' if bad_total else ''), flush=True)
        start += COHORT
        k += 1
    summarize(reports, a.out)


if __name__ == '__main__':
    main()
