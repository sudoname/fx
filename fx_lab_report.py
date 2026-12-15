"""Read-only reporting for the FX lab and optional incumbent practice ledger."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
import json, sqlite3, statistics
from fx_lab import DAY, phase
from fx_lab_signals import NAMES, EXITS, pip


def comparator(directory):
    def connection(name):
        return sqlite3.connect(
            (Path(directory) / name).resolve().as_uri() + "?mode=ro", uri=True
        )

    fills = defaultdict(list)
    with closing(connection("ledger.sqlite")) as orders, closing(
        connection("state.sqlite")
    ) as intents:
        for key, payload in orders.execute(
            "SELECT id,payload FROM events WHERE kind='order_result'"
        ):
            row = intents.execute(
                "SELECT payload FROM intents WHERE id=? AND strategy='breakout'",
                (key.removeprefix("order:"),),
            ).fetchone()
            f = json.loads(payload).get("result", {}).get("orderFillTransaction")
            if not row or not f:
                continue
            a = json.loads(row[0])
            s = a["side"]
            pair = f["instrument"]
            price = a["ask" if s == 1 else "bid"]
            latency = (
                datetime.fromisoformat(f["time"].replace("Z", "+00:00"))
                - datetime.fromisoformat(a["time"])
            ).total_seconds()
            fills[pair].append((s * (float(f["price"]) - price) / pip(pair), latency))
    return {
        k: dict(
            fills=len(v),
            mean_slippage_pips=statistics.mean(x[0] for x in v),
            mean_seconds=statistics.mean(x[1] for x in v),
        )
        for k, v in fills.items()
    }


def inference(x, y, missing):
    import numpy as np

    days = sorted(set(x["daily"]) | set(y["daily"]))
    if missing:
        return {"status": "incomplete"}
    if min(x["n"], y["n"]) < 30 or len(days) < 20:
        return {"status": "underpowered"}
    diff = np.array([x["daily"].get(d, 0) - y["daily"].get(d, 0) for d in days])
    draws = (
        np.random.default_rng(20261214).choice(diff, (10000, len(diff))).mean(axis=1)
    )
    p = (1 + int((draws - diff.mean() >= diff.mean()).sum())) / 10001
    return dict(
        status="estimated",
        daily_advantage=float(diff.mean()),
        lower=float(np.quantile(draws, 0.05 / 105)),
        p_adj=min(1, 105 * p),
    )


def build(db):
    report = {
        "protocol": db.execute("SELECT id FROM registration").fetchone()[0],
        "cohorts": [],
    }
    for pair, start, last, raw in db.execute("SELECT * FROM state ORDER BY pair"):
        current = phase(last - start)
        for segment in ("train", "validation", "holdout"):
            if segment == "holdout" and current != "closed":
                if current == "holdout":
                    report["cohorts"].append(
                        dict(pair=pair, phase=segment, sealed=True, last=last)
                    )
                continue
            count, reject, warm = db.execute(
                """SELECT count(*),sum(json_extract(data,'$.rejected')),sum(json_extract(data,'$.status')='warmup') FROM decisions WHERE pair=? AND phase=?""",
                (pair, segment),
            ).fetchone()
            if not count:
                continue
            unresolved = [
                arm
                for t, book in db.execute(
                    "SELECT t,book FROM incidents WHERE pair=?", (pair,)
                )
                if phase(t - 60 - start) == segment
                for arm in json.loads(book)
            ]
            missing = len(unresolved)
            gaps = sum(
                1
                for t, in db.execute(
                    "SELECT t FROM incidents WHERE pair=? AND why='gap'", (pair,)
                )
                if phase(t - start) == segment
            )
            arms = {}

            def arm(k):
                if k.startswith("rejected/"):
                    k = "rejected"
                if k not in arms:
                    arms[k] = dict(
                        n=0,
                        wins=0,
                        net=0.0,
                        balance=10000.0,
                        open_pnl=0.0,
                        peak=10000.0,
                        drawdown=0.0,
                        daily={},
                        attribution={},
                        slippage=0.0,
                        financing=0.0,
                        spread_cost=0.0,
                        gross_win=0.0,
                        gross_loss=0.0,
                    )
                return arms[k]

            for name in NAMES:
                for rule in EXITS:
                    for prefix in ("", "random/"):
                        arm(prefix + name + "/" + rule)
            for k in ("flat", "gated/15", "rejected"):
                arm(k)
            for key, t, pnl, data in db.execute(
                "SELECT arm,t,pnl,data FROM trades WHERE pair=? AND phase=? ORDER BY t,arm",
                (pair, segment),
            ):
                a = arm(key)
                p = json.loads(data)
                day = str(t // DAY)
                a["n"] += 1
                a["wins"] += int(pnl > 0)
                a["net"] += pnl
                a["balance"] += pnl
                a["gross_win"] += max(0, pnl)
                a["gross_loss"] += max(0, -pnl)
                a["peak"] = max(a["peak"], a["balance"])
                a["drawdown"] = max(a["drawdown"], a["peak"] - a["balance"])
                a["daily"][day] = a["daily"].get(day, 0) + pnl
                a["spread_cost"] += 500 * (p["spread"] + p["exit_spread"])
                for k in ("slippage", "financing"):
                    a[k] += p[k]
                tag = p["session"] + " / " + p["regime"]
                a["attribution"][tag] = a["attribution"].get(tag, 0) + pnl
            if current == segment:
                for k, p in json.loads(raw).items():
                    if "mark" in p:
                        arm(k)["open_pnl"] += (
                            1000 * p["side"] * (p["mark"] - p["entry"])
                        )
            for a in arms.values():
                n = a["n"]
                a.update(
                    expectancy=a["net"] / n if n else None,
                    win_rate=a["wins"] / n if n else None,
                    profit_factor=(
                        a["gross_win"] / a["gross_loss"] if a["gross_loss"] else None
                    ),
                    equity=a["balance"] + a["open_pnl"],
                )
            if segment == "holdout":
                for k in NAMES:
                    key = k + "/15"
                    arms[key]["comparison"] = inference(
                        arms[key],
                        arms["random/" + key],
                        key in unresolved or "random/" + key in unresolved or gaps,
                    )
            report["cohorts"].append(
                dict(
                    pair=pair,
                    phase=segment,
                    start=start,
                    last=last,
                    decisions=count,
                    rejected=reject or 0,
                    warmup=warm or 0,
                    unresolved=missing,
                    gaps=gaps,
                    arms=arms,
                )
            )
    return report


def publish(db, directory, practice=None):
    result = build(db)
    if practice:
        result["practice"] = comparator(practice)
    root = Path(directory)
    root.mkdir(exist_ok=True, parents=True)
    data = json.dumps(result, allow_nan=False, sort_keys=True)
    page = """<!doctype html><meta charset=utf-8><title>FX forward lab</title>
 <style>body{font:15px system-ui;color:#143246;background:#f1f6f8;margin:4%}table{width:100%;background:white;border-collapse:collapse}td,th{padding:9px;text-align:right;border-bottom:1px solid #dae4e6}td:first-child,th:first-child{text-align:left}th{background:#16384b;color:white;position:sticky;top:0}select,input{padding:9px;margin-right:10px}pre{white-space:pre-wrap}tr:hover{background:#ddf4ef}</style>
 <h1>FX forward lab</h1><p>Shadow portfolios · amounts in each pair’s quote currency · no automatic promotion</p>
 <select id="cohort"></select><input id="filter" placeholder="Filter strategy or exit"><label><input id="controls" type="checkbox">Show random controls</label>
 <p id="status"></p><table><thead><tr><th>Strategy / exit<th>Trades<th>Net<th>Open P&L<th>Equity<th>Win %<th>Mean<th>PF<th>Drawdown<th>Daily balance</tr></thead><tbody id="rows"></tbody></table>
 <h3>Selected portfolio</h3><pre id="detail">Select a row for session, regime, costs and inference.</pre><h3>Incumbent practice fills</h3><pre id="broker"></pre>
 <script>const report=DATA;const $=k=>document.getElementById(k);
 report.cohorts.forEach((x,i)=>$('cohort').add(new Option(x.pair+' · '+x.phase,i)));
 $('broker').textContent=JSON.stringify(report.practice??'No ledger connected',null,2);
 function draw(){let c=report.cohorts[$('cohort').value];$('rows').replaceChildren();$('detail').textContent='';if(!c)return;
 $('status').textContent=c.sealed?'Holdout sealed':c.decisions+' minutes · '+c.rejected+' rejected breakouts · '+c.gaps+' gaps · '+c.unresolved+' unresolved · last feed '+new Date(c.last*1000).toISOString();
 for(let [k,a] of Object.entries(c.arms||{})){if(!k.includes($('filter').value)||(!$('controls').checked&&k.startsWith('random/')))continue;
 let row=$('rows').insertRow();for(let n of [k,a.n,a.net,a.open_pnl,a.equity,a.n?a.win_rate*100:null,a.expectancy,a.profit_factor,a.drawdown]) row.insertCell().textContent=n==null?'—':typeof n=='number'&&!Number.isInteger(n)?n.toFixed(3):n;
 let v=10000,arr=[v,...Object.values(a.daily).map(x=>v+=x)],lo=Math.min(...arr),hi=Math.max(...arr);
 let g=document.createElement('canvas');g.width=110;g.height=25;row.insertCell().append(g);let p=g.getContext('2d');p.strokeStyle='#008372';arr.forEach((x,i)=>p.lineTo(108*i/(arr.length-1||1),24-22*(x-lo)/(hi-lo||1)));p.stroke();
 row.onclick=()=>$('detail').textContent=k+' '+JSON.stringify(a,null,2)}}
 for(let id of ['cohort','filter','controls'])$(id).oninput=draw;draw()</script>""".replace(
        "=DATA;", "=" + data.replace("<", "\\u003c") + ";"
    )
    for name, body in [("index.html", page), ("report.json", data)]:
        tmp = root / (name + ".tmp")
        tmp.write_text(body, encoding="utf8")
        tmp.replace(root / name)
