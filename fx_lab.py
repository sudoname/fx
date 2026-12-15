"""Isolated shadow portfolios. Never imports an order sender."""

import json, sqlite3, hashlib
from pathlib import Path
from datetime import datetime
from guardrails import PAIRS
from fx_lab_signals import Candle, NY, EXITS, directions, fit, pip

DAY = 86400


def phase(seconds):
    return (
        "train"
        if seconds < 14 * DAY
        else (
            "validation"
            if seconds < 28 * DAY
            else "holdout" if seconds < 56 * DAY else "closed"
        )
    )


def encode(x):
    return json.dumps(x, sort_keys=True, allow_nan=False, separators=(",", ":"))


def direction(pair, t, k):
    return (
        1 if hashlib.sha256(f"20261214/{pair}/{t}/{k}".encode()).digest()[0] % 2 else -1
    )


def transition(p, b, cost, force=False):
    """Apply the previously committed action before inspecting this minute's range."""
    s = p["side"]
    opening = b.bo if s > 0 else b.ao
    if "entry" not in p:
        p.update(
            entry=(b.ao if s > 0 else b.bo) + s * cost, opened=b.t, spread=b.ao - b.bo
        )
        p["stop"] = p["entry"] - s * p["risk"]
        if p["rule"] in ("2R", "3R"):
            p["target"] = p["entry"] + s * int(p["rule"][0]) * p["risk"]
    low, high = (b.bl, b.bh) if s > 0 else (b.al, b.ah)
    bad, good = (low, high) if s > 0 else (high, low)
    target = p.get("target")
    if s * (opening - p["stop"]) <= 0:
        return opening, "gap"
    if force:
        return opening, "rollover"
    if p.get("close"):
        return opening, p["close"]
    if target and s * (opening - target) >= 0:
        return opening, "target_gap"
    if s * (bad - p["stop"]) <= 0:
        return p["stop"], "stop"
    if target and s * (good - target) >= 0:
        return target, "target"
    p["mark"] = b.bc if s > 0 else b.ac


def update(p, b, out, info):
    rule = p["rule"]
    s = p["side"]
    age = 1 + (b.t - p["opened"]) // 60
    if age >= (int(rule) if rule.isdigit() else 240):
        p["close"] = "time"
    elif rule in ("ema", "sma") and s * (b.mid - info[rule]) < 0:
        p["close"] = rule
    elif rule == "native" and info["native"].get(p["name"], out.get(p["name"]) == -s):
        p["close"] = "native"
    elif rule in ("atr", "low10"):
        level = (
            b.mid - s * 3 * info["atr"]
            if rule == "atr"
            else info["low10" if s > 0 else "high10"]
        )
        if s * (level - p["stop"]) > 0:
            p["stop"] = level


def incident(last, b, book):
    if b.t == last + 60:
        return "split"
    previous = datetime.fromtimestamp(last, NY)
    now = b.time.astimezone(NY)
    # Known rollover and weekend closures are only exempt when already flat.
    if (
        not book
        and previous.hour == 16
        and previous.minute >= 54
        and now.hour == 17
        and now.minute <= 10
    ):
        if previous.date() == now.date() or (
            previous.weekday() == 4
            and now.weekday() == 6
            and (now.date() - previous.date()).days == 2
        ):
            return "scheduled closure"
    return "gap"


class Lab:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.models = {}
        self.db.executescript(
            """
  CREATE TABLE IF NOT EXISTS registration(id TEXT PRIMARY KEY);
  CREATE TABLE IF NOT EXISTS state(pair TEXT PRIMARY KEY,start INTEGER,last INTEGER,book TEXT);
  CREATE TABLE IF NOT EXISTS bars(pair TEXT,t INTEGER,data TEXT,PRIMARY KEY(pair,t));
  CREATE TABLE IF NOT EXISTS decisions(pair TEXT,t INTEGER,phase TEXT,data TEXT,PRIMARY KEY(pair,t));
  CREATE TABLE IF NOT EXISTS trades(pair TEXT,phase TEXT,arm TEXT,t INTEGER,pnl REAL,data TEXT,PRIMARY KEY(pair,arm,t));
  CREATE TABLE IF NOT EXISTS incidents(pair TEXT,t INTEGER,why TEXT,book TEXT);
  CREATE INDEX IF NOT EXISTS closed ON trades(pair,phase,arm,t);
  """
        )
        root = Path(__file__).parent
        key = hashlib.sha256(
            b"".join(
                (root / f).read_text().encode()
                for f in (
                    "docs/FX_LAB.md",
                    "fx_lab.py",
                    "fx_lab_signals.py",
                    "fx_lab_report.py",
                    "mean_reversion_research.py",
                    "oracle_fx.py",
                )
            )
        ).hexdigest()
        with self.db:
            if self.db.execute(
                "SELECT 1 FROM registration WHERE id!=?", (key,)
            ).fetchone():
                raise ValueError("new cohort required")
            self.db.execute("INSERT OR IGNORE INTO registration VALUES(?)", (key,))

    def train(self, pair, start):
        if pair not in self.models:
            rows = self.db.execute(
                "SELECT data FROM bars WHERE pair=? AND t>=? AND t<? ORDER BY t LIMIT 1500",
                (pair, start, start + 14 * DAY),
            ).fetchall()
            if len(rows) == 1500:
                self.models[pair] = fit([Candle(**json.loads(r[0])) for r in rows])
        return self.models.get(pair, {})

    def ingest(self, pair, rows):
        if (
            pair not in PAIRS
            or not rows
            or any(a.t >= b.t for a, b in zip(rows, rows[1:]))
        ):
            raise ValueError("bad feed")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.db.execute(
                "SELECT start,last,book FROM state WHERE pair=?", (pair,)
            ).fetchone()
            start, last, book = (
                (old[0], old[1], json.loads(old[2]))
                if old
                else (rows[-1].t, rows[-1].t - 60, {})
            )
            if old and phase(last - start) == "closed":
                return
            if old:
                saved = dict(
                    self.db.execute(
                        "SELECT t,data FROM bars WHERE pair=? AND t>=?",
                        (pair, rows[0].t),
                    )
                )
                for b in rows:
                    if b.t in saved and saved[b.t] != encode(b.record()):
                        raise ValueError("revised candle")
            else:
                self.db.executemany(
                    "INSERT INTO bars VALUES(?,?,?)",
                    [(pair, b.t, encode(b.record())) for b in rows[:-1]],
                )
            w = [
                Candle(**json.loads(x[0]))
                for x in self.db.execute(
                    "SELECT data FROM bars WHERE pair=? ORDER BY t DESC LIMIT 239",
                    (pair,),
                )
            ][::-1]
            for b in rows:
                if b.t <= last:
                    continue
                segment = phase(b.t - start)
                if b.t != last + 60 or segment != phase(last - start):
                    self.db.execute(
                        "INSERT INTO incidents VALUES(?,?,?,?)",
                        (
                            pair,
                            last + 60,
                            incident(last, b, book),
                            encode(book),
                        ),
                    )
                    book = {}
                if segment == "closed":
                    self.db.execute(
                        "UPDATE state SET book='{}',last=? WHERE pair=?", (b.t, pair)
                    )
                    break
                w = (w + [b])[-240:]
                self.db.execute(
                    "INSERT INTO bars VALUES(?,?,?)", (pair, b.t, encode(b.record()))
                )
                if len(w) == 240 and w[-1].t - w[0].t == 239 * 60:
                    models = self.train(pair, start) if b.t - start >= 1499 * 60 else {}
                    self.step(pair, b, segment, book, *directions(w, pair, models))
                else:
                    self.db.execute(
                        "INSERT INTO decisions VALUES(?,?,?,?)",
                        (pair, b.t, segment, encode({"status": "warmup"})),
                    )
                last = b.t
                self.db.execute(
                    "INSERT OR REPLACE INTO state VALUES(?,?,?,?)",
                    (pair, start, last, encode(book)),
                )

    def step(self, pair, b, segment, book, out, info):
        local = b.time.astimezone(NY)
        minute = local.hour * 60 + local.minute
        blocked = (
            16 * 60 + 54 <= minute < 17 * 60 + 5
            or local.weekday() == 4
            and minute >= 16 * 60 + 54
        )
        cost = 0.25 * pip(pair)
        for arm, p in list(book.items()):
            result = transition(p, b, cost, blocked)
            if not result:
                update(p, b, out, info)
                continue
            price, reason = result
            p.update(
                exit=price - p["side"] * cost,
                reason=reason,
                exit_spread=b.ao - b.bo,
                slippage=2 * cost * 1000,
                financing=0,
            )
            pnl = p["side"] * (p["exit"] - p["entry"]) * 1000
            self.db.execute(
                "INSERT INTO trades VALUES(?,?,?,?,?,?)",
                (pair, segment, arm, b.t, pnl, encode(p)),
            )
            del book[arm]
        reject = bool(out["breakout"] and info["ev"] <= 0)
        self.db.execute(
            "INSERT INTO decisions VALUES(?,?,?,?)",
            (
                pair,
                b.t,
                segment,
                encode(dict(signals=out, info=info, rejected=reject, blocked=blocked)),
            ),
        )
        if blocked or minute == 16 * 60 + 53:
            return

        def enter(key, name, rule, s):
            book[key] = dict(
                name=name,
                rule=rule,
                side=s,
                risk=info["risk"],
                signal=b.t,
                session=info["session"],
                regime=info["regime"],
                ev=info["ev"],
            )

        for name, s in out.items():
            if not s:
                continue
            for rule in EXITS:
                arm = name + "/" + rule
                if arm not in book and "random/" + arm not in book:
                    enter(arm, name, rule, s)
                    enter("random/" + arm, name, rule, direction(pair, b.t, name))
        if out["breakout"]:
            if reject:
                enter("rejected/" + str(b.t), "breakout", "15", out["breakout"])
            elif "gated/15" not in book:
                enter("gated/15", "breakout", "15", out["breakout"])
