"""Indian research adapters. No news or filings are treated as trading signals."""
from datetime import timedelta
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
import csv
from pathlib import Path
from .market import TradeError, stamp, number
from .strategy import legacy_module

_news=legacy_module("trader-news","news.py")


def yahoo_ticker(instrument):
    if instrument.key=="NSE:NIFTY 50": return "^NSEI"
    if instrument.key=="NSE:NIFTY BANK": return "^NSEBANK"
    if instrument.key=="BSE:SENSEX": return "^BSESN"
    if instrument.key=="NSE:INDIA VIX": return "^INDIAVIX"
    if instrument.exchange not in ("NSE","BSE") or instrument.kind!="EQ":
        raise TradeError("News requires an underlying equity or supported index")
    # BSE Yahoo ticker codes are not reliably inferable from the instrument master.
    if instrument.exchange=="BSE":
        raise TradeError("Use exchange disclosures for BSE; Yahoo BSE symbols are not inferred")
    return instrument.tradingsymbol+".NS"


def headlines(instruments, asof, hours=48, rss_file=None):
    if not 1<=hours<=168:raise TradeError("News lookback must be 1–168 hours")
    items=[];errors={};watch={i.key:i.name for i in instruments}
    if rss_file and len(instruments)!=1:raise TradeError("Offline RSS file requires one instrument")
    for i in instruments:
        try:
            if rss_file:
                body=Path(rss_file).read_bytes()
            else:
                url="https://feeds.finance.yahoo.com/rss/2.0/headline?"+urlencode({"s":yahoo_ticker(i),"region":"IN","lang":"en-IN"})
                with urlopen(Request(url,headers={"User-Agent":"IndianTrade/0.1"}),timeout=20) as res:
                    body=res.read(2_000_000)
            items.extend(_news.parse_rss(body,i.key))
        except (OSError,URLError,HTTPError,TradeError,_news.NewsError) as exc:
            errors[i.key]=str(exc) if isinstance(exc,TradeError) else "News source unavailable or invalid"
    items=_news.dedupe(_news.tag(items,watch))
    cutoff=asof-timedelta(hours=hours)
    out=[]
    for item in sorted((i for i in items if i.get("time") and cutoff<=stamp(i["time"])<=asof),key=lambda i:i["time"],reverse=True):
        out.append({**item,"time":stamp(item["time"]).isoformat()})
    return {"source":"offline RSS" if rss_file else "Yahoo Finance unofficial RSS","items":out,"errors":errors,
            "note":"Headlines are unverified leads. Read underlying sources; availability is not guaranteed."}


def earnings(csv_path, symbol):
    """Summarize a normalized CSV exported from exchange results.
    Financial figures must be consistently reported in INR, not mixed lakhs/crores."""
    with open(csv_path,encoding="utf-8-sig",newline="") as f:
        reader=csv.DictReader(f)
        fields={"symbol","period_end","revenue_inr","net_profit_inr","eps_inr","source_url"}
        if not fields<=set(reader.fieldnames or []):raise TradeError("Results CSV lacks required columns")
        rows=[]
        for r in reader:
            if r["symbol"].upper()!=symbol.upper():continue
            rows.append({"period_end":stamp(r["period_end"]).date().isoformat(),
                         **{k:number(r[k],k) for k in ("revenue_inr","net_profit_inr","eps_inr")},
                         "source_url":r["source_url"]})
    rows.sort(key=lambda r:r["period_end"])
    if not rows or len({r["period_end"] for r in rows})!=len(rows):raise TradeError("No results or duplicate periods")
    latest=rows[-1];previous=rows[-2] if len(rows)>1 else None
    changes={}
    if previous:
        for k in ("revenue_inr","net_profit_inr","eps_inr"):
            changes[k]=round(latest[k]-previous[k],2)
    return {"symbol":symbol,"currency":"INR","periods":rows,"change_vs_previous_reported_period_inr":changes,
            "note":"User-provided figures, not independently verified. Compare like-for-like reporting periods and basis."}
