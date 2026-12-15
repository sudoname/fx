"""Run the isolated collector with the existing OANDA practice data token."""

import argparse, os, time, logging
from pathlib import Path
from oracle_fx import PracticeData
from fx_lab import Lab
from fx_lab_signals import candles
from fx_lab_report import publish
from guardrails import PAIRS


def cycle(lab, client, now, pairs):
    errors = []
    for pair in pairs:
        try:
            rows = candles(client, pair, now)
            if not rows or now - rows[-1].t > 120:
                raise ValueError("no fresh minute")
            lab.ingest(pair, rows)
        except Exception as exc:
            logging.warning("%s unavailable (%s)", pair, type(exc).__name__)
            errors.append(pair)
    return errors


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--pairs", nargs="+", choices=sorted(PAIRS), default=sorted(PAIRS))
    p.add_argument("--practice-ledger", type=Path)
    p.add_argument("--mode", choices=["once", "watch", "report"], default="once")
    a = p.parse_args()
    a.directory.mkdir(parents=True, exist_ok=True)
    lab = Lab(a.directory / "lab.sqlite")
    client = None if a.mode == "report" else PracticeData(os.environ["OANDA_API_TOKEN"])
    last = None
    try:
        while True:
            now = int(time.time())
            errors = cycle(lab, client, now, a.pairs) if client else []
            if last != now // 900:
                publish(lab.db, a.directory / "dashboard", a.practice_ledger)
                last = now // 900
            if a.mode != "watch":
                return int(bool(errors))
            time.sleep(60 - time.time() % 60 + 3)
    finally:
        lab.db.close()


if __name__ == "__main__":
    raise SystemExit(main())
