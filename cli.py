import argparse,json,os
from datetime import datetime,timedelta
from pathlib import Path
from oracle_fx import PracticeData,Bar,validate
from research import tournament
from runtime import Broker,Ledger
p=argparse.ArgumentParser(); sub=p.add_subparsers(dest='cmd',required=True)
a=sub.add_parser('download'); a.add_argument('pair');a.add_argument('start');a.add_argument('end');a.add_argument('output')
a=sub.add_parser('research');a.add_argument('archive');a.add_argument('output')
a=sub.add_parser('reconcile');a.add_argument('ledger');a.add_argument('cursor')
a=sub.add_parser('mr-replay');a.add_argument('archive');a.add_argument('output');a.add_argument('--ledger');a.add_argument('--units',type=int,default=1000);a.add_argument('--commission',type=float,default=0.0);a.add_argument('--spread-multiplier',type=float,default=1.0);a.add_argument('--slippage',type=float,default=0.0);a.add_argument('--skip-ml',action='store_true')
a=sub.add_parser('health');args=p.parse_args()
if args.cmd=='download':
    start=datetime.fromisoformat(args.start.replace('Z','+00:00'));end=datetime.fromisoformat(args.end.replace('Z','+00:00')); assert start.tzinfo and end.tzinfo and start<end
    dest=Path(args.output);dest.mkdir(parents=True,exist_ok=False); client=PracticeData(os.environ['OANDA_API_TOKEN']); chunks=[]
    while start<end:
        stop=min(end,start+timedelta(days=3)); bars,meta=client.candles(args.pair,start.isoformat(),stop.isoformat()); name=f'{len(chunks):05}.json';(dest/name).write_text(meta.pop('raw'));chunks.append({'file':name,**meta});start=stop
    (dest/'manifest.json').write_text(json.dumps({'pair':args.pair,'chunks':chunks},indent=2))
elif args.cmd=='research':
    import hashlib
    dest=Path(args.archive);m=json.loads((dest/'manifest.json').read_text()); bars=[]
    for c in m['chunks']:
        raw=(dest/c['file']).read_bytes();assert hashlib.sha256(raw).hexdigest()==c['sha256'],'hash mismatch'
        for x in json.loads(raw)['candles']:
            if x['complete']:
                b=Bar(datetime.fromisoformat(x['time'].replace('Z','+00:00')),float(x['bid']['o']),float(x['ask']['o']),float(x['bid']['c']),float(x['ask']['c']))
                if bars and b==bars[-1]:continue
                bars.append(b)
    validate(bars);report=tournament(bars);report['pair']=m['pair'];Path(args.output).write_text(json.dumps(report,indent=2))
elif args.cmd=='mr-replay':
    from mean_reversion_integration import load_archive,research_comparison,accounting
    from mean_reversion_ledger import Ledger as ResearchLedger
    pair,bars,quotes,quote_bars=load_archive(args.archive)
    ledger=ResearchLedger(args.ledger) if args.ledger else None
    report=research_comparison(pair,bars,quotes,quote_bars,units=args.units,commission=args.commission,spread_multiplier=args.spread_multiplier,slippage=args.slippage,with_ml=not args.skip_ml,ledger=ledger)
    if args.ledger: report['accounting']=accounting(args.ledger)
    Path(args.output).write_text(json.dumps(report,indent=2))
else:
    broker=Broker(os.environ['OANDA_API_TOKEN'],os.environ['OANDA_ACCOUNT_ID'])
    if args.cmd=='health': print(json.dumps({'practice_connected':bool(broker.summary().get('account'))}))
    else:print(Ledger(args.ledger).reconcile(broker,args.cursor))
