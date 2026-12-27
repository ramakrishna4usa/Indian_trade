"""CLI for the Indian research and paper workflow (python -m indian_trade)."""
import argparse
import csv
from dataclasses import asdict
from datetime import datetime, timedelta, time
import json
from pathlib import Path
import sys
import time as clock

from .market import TradeError, IST, OPEN, CLOSE, now_ist, stamp, session, load_json, number
from .kite import Kite, Fixture, login
from .strategy import daily_scan, orb_signal, make_plan, simulate, backtest
from .options import chain, payoff
from .paper import Ledger, settings
from .research import headlines, earnings


def write(obj, path=None):
    text=json.dumps(obj,indent=2,default=str,allow_nan=False)
    if path:
        p=Path(path); p.parent.mkdir(parents=True,exist_ok=True); p.write_text(text+"\n",encoding="utf-8")
    print(text)


def history(provider, inst, asof, days, interval):
    if not 1<=days<=365:
        raise TradeError("Days must be from 1 to 365")
    start=datetime.combine(asof.date()-timedelta(days=days),time(0),IST)
    return provider.candles(inst,start,asof,interval)


def symbols(path):
    return [x.strip().split("|")[0].strip() for x in Path(path).read_text(encoding="utf-8").splitlines()
            if x.strip() and not x.strip().startswith("#")]


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--fixture",help="Offline JSON provider; never contacts Kite")
    p.add_argument("--as-of",help="IST or ISO timestamp; offline fixture only")
    p.add_argument("--config",default="india.config.json")
    p.add_argument("--ledger",default=".indian-local/paper.sqlite")
    sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("login",help="Manual Kite authentication")
    sub.add_parser("clock")
    u=sub.add_parser("universe")
    u.add_argument("--group",choices=["equity","fno","watchlist"],default="fno")
    u.add_argument("--exchange",choices=["NSE","BSE"],default="NSE")
    u.add_argument("--members")
    u.add_argument("--out")
    q=sub.add_parser("quote"); q.add_argument("symbols",nargs="+")
    sub.add_parser("account")
    v=sub.add_parser("scan"); v.add_argument("symbols",nargs="*"); v.add_argument("--watchlist")
    v.add_argument("--mode",choices=["daily","orb"],default="daily")
    v.add_argument("--limit",type=int,default=25); v.add_argument("--min-price",type=float,default=0)
    v.add_argument("--min-volume",type=float,default=0); v.add_argument("--out")
    for name in ("entry","plan"):
        c=sub.add_parser(name); c.add_argument("symbol"); c.add_argument("--or-minutes",type=int,default=15)
        c.add_argument("--target-r",type=float,default=2); c.add_argument("--stop",choices=["or-mid","or-low"],default="or-mid")
        c.add_argument("--out")
    m=sub.add_parser("simulate"); m.add_argument("plan"); m.add_argument("--days",type=int,default=90)
    m.add_argument("--replays",type=int,default=10000); m.add_argument("--seed",type=int,default=19); m.add_argument("--out")
    b=sub.add_parser("backtest"); b.add_argument("symbol"); b.add_argument("--days",type=int,default=90)
    b.add_argument("--or-minutes",type=int,default=15); b.add_argument("--target-r",type=float,default=2)
    b.add_argument("--qty",type=int); b.add_argument("--out")
    c=sub.add_parser("chain"); c.add_argument("underlying"); c.add_argument("--spot",type=float,required=True)
    c.add_argument("--expiry"); c.add_argument("--exchange",choices=["NFO","BFO"],default="NFO")
    c.add_argument("--strikes",type=int,default=10); c.add_argument("--out")
    c=sub.add_parser("payoff"); c.add_argument("legs"); c.add_argument("--spots",nargs="+",type=float,required=True); c.add_argument("--out")
    c=sub.add_parser("ticket"); c.add_argument("plan"); c.add_argument("--out",required=True)
    c=sub.add_parser("approve"); c.add_argument("ticket"); c.add_argument("--approval-id",required=True)
    c=sub.add_parser("monitor"); c.add_argument("--every",type=int,default=0); c.add_argument("--cycles",type=int,default=1)
    sub.add_parser("journal")
    c=sub.add_parser("events"); c.add_argument("csv"); c.add_argument("--symbols",nargs="*")
    c=sub.add_parser("earnings"); c.add_argument("csv"); c.add_argument("symbol")
    c=sub.add_parser("news"); c.add_argument("symbols",nargs="+"); c.add_argument("--hours",type=int,default=48); c.add_argument("--rss-file")
    # Explicitly local CSVs for market news, exchange filings, earnings and deals.
    c=sub.add_parser("stream"); c.add_argument("symbols",nargs="+")
    return p


def run(a):
    if a.as_of and not a.fixture:
        raise TradeError("--as-of is for offline replay only")
    asof=stamp(a.as_of) if a.as_of else now_ist()
    cfg=load_json(a.config) if Path(a.config).exists() else {}
    extra=cfg.get("extra_closed",[])
    before=cfg.get("no_entries_before","09:30")
    cutoff=cfg.get("no_entries_after","15:00")
    flat=cfg.get("flat_by","15:15")
    if a.cmd=="login":
        if a.fixture: raise TradeError("Cannot log in in fixture mode")
        login(); return
    if a.cmd=="clock":
        s=session(asof.date(),extra)
        write({"time":asof.isoformat(),"normal_session":bool(s),"market_open":bool(s and s[0]<=asof<s[1]),
               "open":str(OPEN),"close":str(CLOSE),"timezone":"IST","calendar":"NSE normal sessions only"})
        return
    if a.cmd=="events":
        # User exports NSE/BSE corporate announcements, financial outcomes or deals into normalized CSV.
        with open(a.csv,encoding="utf-8-sig",newline="") as f:
            reader=csv.DictReader(f)
            required={"symbol","timestamp","category","title","source_url"}
            if not required<=set(reader.fieldnames or []):
                raise TradeError("CSV requires symbol,timestamp,category,title,source_url")
            rows=[]
            for r in reader:
                when=stamp(r["timestamp"])
                if when<=asof and (not a.symbols or r["symbol"].upper() in {x.upper() for x in a.symbols}):
                    rows.append(r)
        write({"source":"user-provided CSV; not verified live","events":sorted(rows,key=lambda x:stamp(x["timestamp"]),reverse=True)})
        return
    if a.cmd=="earnings":
        write(earnings(a.csv,a.symbol));return
    provider=Fixture(a.fixture) if a.fixture else Kite()
    if a.cmd=="news":
        if a.fixture and not a.rss_file:raise TradeError("Fixture news requires --rss-file")
        write(headlines([provider.catalog().resolve(x) for x in a.symbols],asof,a.hours,a.rss_file));return
    if a.cmd=="account":
        write(provider.account()); return
    if a.cmd=="stream":
        if a.fixture: raise TradeError("Streaming requires Kite")
        try: from kiteconnect import KiteTicker
        except ImportError: raise TradeError("Install optional dependency: python -m pip install -r requirements-kite.txt")
        inst=[provider.catalog().resolve(x) for x in a.symbols]
        ticker=KiteTicker(provider.key,provider.token)
        ticker.on_connect=lambda ws,response:(ws.subscribe([i.token for i in inst]),ws.set_mode(ws.MODE_FULL,[i.token for i in inst]))
        ticker.on_ticks=lambda ws,ticks:print(json.dumps({"source":"kite-stream","ticks":ticks},default=str),flush=True)
        ticker.on_error=lambda ws,code,reason:print(f"Kite stream error {code}",file=sys.stderr)
        ticker.connect()
        return
    if a.cmd=="universe":
        items=provider.catalog().universe(a.group,a.exchange,symbols(a.members) if a.members else None,asof.date())
        if a.out:
            p=Path(a.out);p.parent.mkdir(parents=True,exist_ok=True);p.write_text("\n".join(items)+"\n",encoding="utf-8")
        write({"source":provider.source,"count":len(items),"symbols":items});return
    if a.cmd=="quote":
        write({"source":provider.source,"quotes":provider.quotes([provider.catalog().resolve(x) for x in a.symbols])});return
    if a.cmd=="scan":
        if not 1<=a.limit<=500: raise TradeError("Scan limit must be 1–500")
        rows=[];errors={}
        syms=list(dict.fromkeys(a.symbols+(symbols(a.watchlist) if a.watchlist else [])))[:a.limit]
        if not syms: raise TradeError("Provide symbols or a watchlist")
        for sym in syms:
            try:
                i=provider.catalog().resolve(sym)
                candles=history(provider,i,asof,120 if a.mode=="daily" else 1,"1d" if a.mode=="daily" else "5m")
                row=daily_scan(candles,asof,a.min_price,a.min_volume) if a.mode=="daily" else orb_signal(candles,asof,before=before,cutoff=cutoff,extra_closed=extra)
                rows.append({"symbol":i.key,**row})
            except TradeError as exc: errors[sym]=str(exc)
        write({"source":provider.source,"mode":a.mode,"results":rows,"errors":errors},a.out);return
    if a.cmd in ("entry","plan"):
        i=provider.catalog().resolve(a.symbol)
        signal=orb_signal(history(provider,i,asof,1,"5m"),asof,a.or_minutes,cutoff,before,extra_closed=extra)
        result={"source":provider.source,"symbol":i.key,**signal} if a.cmd=="entry" else make_plan(i,signal,a.target_r,a.stop)
        if a.cmd=="plan":result["source"]=provider.source
        write(result,a.out);return
    if a.cmd=="simulate":
        plan=load_json(a.plan)
        if plan.get("source")!=provider.source:raise TradeError("Plan data source mismatch")
        i=provider.catalog().resolve(plan["symbol"])
        if asdict(i)!=plan.get("instrument"):raise TradeError("Instrument changed")
        write(simulate(plan,history(provider,i,stamp(plan["signal_time"]),a.days,"5m"),a.replays,a.seed,flat,extra),a.out);return
    if a.cmd=="backtest":
        c=settings(cfg);i=provider.catalog().resolve(a.symbol)
        write(backtest(i,history(provider,i,asof,a.days,"5m"),asof.date(),a.or_minutes,a.target_r,flat,cutoff,a.qty,
                       c["fee_bps"],c["fixed_fee_inr"],c["slippage_bps"],extra),a.out);return
    if a.cmd=="chain":
        write(chain(provider,a.underlying,a.spot,asof.date(),a.expiry,a.exchange,a.strikes),a.out);return
    if a.cmd=="payoff":
        write(payoff(provider.catalog(),load_json(a.legs),a.spots),a.out);return
    # No live execution exists. Separate offline fixture and live-data paper ledgers.
    ledger_path=a.ledger
    if a.fixture and ledger_path==".indian-local/paper.sqlite":
        ledger_path=".indian-local/fixture-paper.sqlite"
    ledger=Ledger(ledger_path,cfg,provider.source)
    try:
        if a.cmd=="journal":write(ledger.state(asof.date().isoformat()))
        elif a.cmd in ("ticket","approve"):
            doc=load_json(a.plan if a.cmd=="ticket" else a.ticket)
            plan=doc if a.cmd=="ticket" else doc["plan"]
            if plan.get("source")!=provider.source:raise TradeError("Plan data source mismatch")
            i=provider.catalog().resolve(plan["symbol"]);q=provider.quotes([i]).get(i.key)
            if not a.fixture:asof=now_ist()
            if a.cmd=="ticket":write(ledger.propose(plan,i,q,asof),a.out)
            else:write(ledger.fill(doc,a.approval_id,i,q,asof))
        elif a.cmd=="monitor":
            if not 1<=a.cycles<=10000 or a.every<0 or (a.cycles>1 and (a.every<5 or a.fixture)):
                raise TradeError("Multi-cycle monitor requires Kite and at least five seconds between cycles")
            for j in range(a.cycles):
                write(ledger.monitor(provider,asof if a.fixture else now_ist()))
                if j+1<a.cycles:clock.sleep(a.every)
    finally:ledger.close()


def main():
    try:
        run(parser().parse_args())
    except (TradeError, ValueError, KeyError, OSError) as exc:
        print("ERROR: "+str(exc),file=sys.stderr);return 2
    except KeyboardInterrupt:
        return 130
    return 0


if __name__=="__main__":
    sys.exit(main())
