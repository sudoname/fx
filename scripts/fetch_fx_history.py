#!/usr/bin/env python3
"""Pull OANDA practice M1 bid/ask history into sqlite for offline backtests.

Kept deliberately separate from the forward lab's evidence store: per
docs/FX_LAB_PROMOTION.md, anything tuned on this data needs a fresh forward
cohort before it counts as evidence. Resumable: re-running continues from the
newest stored bar per pair.

Usage (server, needs OANDA_API_TOKEN):
  python scripts/fetch_fx_history.py /var/lib/fx-backtest/history.sqlite --days 365
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from oracle_fx import PracticeData
from guardrails import PAIRS

CHUNK_MINUTES = 4800  # OANDA caps from/to ranges at 5,000 candles per request


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def fetch(client, pair, start, end):
    for attempt in range(4):
        try:
            _, meta = client.candles(pair, iso(start), iso(end))
            return json.loads(meta['raw'])['candles']
        except Exception as exc:
            if attempt == 3:
                raise
            print(f'{pair} {iso(start)}: retrying after {type(exc).__name__}', flush=True)
            time.sleep(10 * (attempt + 1))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('database', type=Path)
    p.add_argument('--days', type=int, default=365)
    p.add_argument('--pairs', nargs='+', choices=sorted(PAIRS), default=sorted(PAIRS))
    a = p.parse_args()
    client = PracticeData(os.environ['OANDA_API_TOKEN'])
    a.database.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(a.database)
    db.execute('''CREATE TABLE IF NOT EXISTS bars(
        pair TEXT, t INTEGER,
        bo REAL, bh REAL, bl REAL, bc REAL,
        ao REAL, ah REAL, al REAL, ac REAL,
        volume INTEGER, PRIMARY KEY(pair, t))''')
    end = int(time.time()) // 60 * 60 - 120  # never ask for the live minute
    for pair in a.pairs:
        newest = db.execute('SELECT max(t) FROM bars WHERE pair=?', (pair,)).fetchone()[0]
        t = newest + 60 if newest else end - a.days * 86400
        while t < end:
            hi = min(t + CHUNK_MINUTES * 60, end)
            for c in fetch(client, pair, t, hi):
                if not c['complete']:
                    continue
                ts = int(datetime.fromisoformat(c['time'].replace('Z', '+00:00')).timestamp())
                db.execute(
                    'INSERT OR IGNORE INTO bars VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (pair, ts,
                     *(float(c[k][x]) for k in ('bid', 'ask') for x in 'ohlc'),
                     int(c['volume'])))
            db.commit()
            t = hi
            time.sleep(0.25)
        n, lo, hi = db.execute(
            'SELECT count(*), min(t), max(t) FROM bars WHERE pair=?', (pair,)).fetchone()
        print(f'{pair}: {n} bars  {iso(lo)} -> {iso(hi)}', flush=True)
    db.close()


if __name__ == '__main__':
    main()
