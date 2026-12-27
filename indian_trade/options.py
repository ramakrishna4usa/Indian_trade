"""Kite contract-master based option chain and same-expiry payoff analysis."""
from dataclasses import asdict
from .market import TradeError, number


def chain(provider, underlying, spot, day, expiry=None, exchange="NFO", strikes=10):
    if not 1 <= strikes <= 100:
        raise TradeError("Strikes must be between 1 and 100")
    spot = number(spot, "spot", True)
    contracts = provider.catalog().option_contracts(underlying, day, expiry, exchange)
    near = set(sorted({i.strike for i in contracts}, key=lambda s: (abs(s-spot), s))[:strikes])
    contracts = [i for i in contracts if i.strike in near]
    quotes = provider.quotes(contracts)
    rows = []
    for i in contracts:
        q = quotes.get(i.key)
        rows.append({**asdict(i), "quote_available": bool(q), "ltp": q.get("last_price") if q else None,
                     "oi": q.get("oi") if q else None, "volume": q.get("volume") if q else None,
                     "timestamp": q.get("timestamp") if q else None,
                     "depth": q.get("depth") if q else None})
    return {"underlying": underlying, "expiry": contracts[0].expiry, "spot": spot, "currency": "INR",
            "source": provider.source, "rows": rows}


def payoff(catalog, legs, spot_prices):
    """Same underlying/expiry, premiums given by user or separately verified quote.
    No margin estimates or live order generation."""
    if not legs:
        raise TradeError("At least one option leg is required")
    normalized = []
    for leg in legs:
        i = catalog.resolve(leg["symbol"])
        if i.kind not in ("CE", "PE") or i.lot_size <= 0 or i.strike <= 0:
            raise TradeError("Leg must be an option from the instrument master")
        side = leg.get("side")
        lots = leg.get("lots")
        premium = number(leg["premium"], "premium", True)
        if side not in ("buy", "sell") or type(lots) is not int or lots <= 0:
            raise TradeError("Invalid leg side/lots")
        normalized.append((i, lots*i.lot_size*(1 if side=="buy" else -1), premium))
    if len({(i.exchange,i.name,i.expiry) for i,_,_ in normalized}) != 1:
        raise TradeError("Payoff requires the same underlying, exchange and expiry")
    def pnl(s):
        return sum(q*(max(s-i.strike,0) if i.kind=="CE" else max(i.strike-s,0))-q*p for i,q,p in normalized)
    knots = sorted({0,*[i.strike for i,_,_ in normalized]})
    values = [pnl(k) for k in knots]
    slope = sum(q for i,q,_ in normalized if i.kind=="CE")
    roots = [k for k,v in zip(knots,values) if abs(v)<1e-8]
    for a,b,y,z in zip(knots,knots[1:],values,values[1:]):
        if y*z < 0:
            roots.append(a+(b-a)*(-y)/(z-y))
    if slope and -values[-1]/slope > 0:
        roots.append(knots[-1]-values[-1]/slope)
    spot_prices = [number(s,"scenario price") for s in spot_prices]
    if any(s<0 for s in spot_prices):
        raise TradeError("Negative underlying scenario")
    return {"currency":"INR", "max_profit_inr": None if slope>0 else round(max(values),2),
            "max_loss_inr": None if slope<0 else round(max(0,-min(values)),2),
            "unbounded_profit": slope>0, "unbounded_loss": slope<0,
            "breakevens": sorted({round(x,2) for x in roots}),
            "scenarios":[{"spot":s,"pnl_inr":round(pnl(s),2)} for s in spot_prices],
            "note":"Expiry payoff only, excludes charges, liquidity, exercise/physical settlement and margin."}
