"""Local-only paper ledger, explicit approvals, INR risk and cost accounting."""
from dataclasses import asdict
from datetime import time, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR
import json
import sqlite3
from pathlib import Path
from .market import TradeError, Instrument, number, stamp, price_to_tick, session
from .strategy import fingerprint

REQUIRED = ("capital_inr", "max_loss_per_trade_inr", "max_daily_loss_inr", "max_position_pct",
            "max_trades_per_day", "cash_buffer_pct", "min_reward_risk", "fee_bps",
            "fixed_fee_inr", "slippage_bps")


def settings(cfg):
    if cfg.get("mode") != "paper" or cfg.get("currency") != "INR":
        raise TradeError("Only INR paper mode is enabled")
    c = dict(cfg)
    for k in REQUIRED:
        c[k] = number(c.get(k), k, positive=k not in ("fee_bps","fixed_fee_inr","slippage_bps","cash_buffer_pct"))
        if c[k] < 0:
            raise TradeError(f"Negative {k}")
    if not 0 < c["max_position_pct"] <= 100 or not 0 <= c["cash_buffer_pct"] < 100:
        raise TradeError("Invalid percentage limit")
    if c["max_trades_per_day"] != int(c["max_trades_per_day"]) or c["slippage_bps"] >= 10000:
        raise TradeError("Invalid trade count/slippage")
    c.setdefault("no_entries_before","09:30")
    c.setdefault("no_entries_after","15:00")
    c.setdefault("flat_by","15:15")
    c.setdefault("max_quote_age_seconds",60)
    c.setdefault("max_signal_age_seconds",300)
    c.setdefault("extra_closed",[])
    for k in ("max_quote_age_seconds","max_signal_age_seconds"):
        c[k] = number(c[k],k,True)
    a,b,d = [time.fromisoformat(c[k]) for k in ("no_entries_before","no_entries_after","flat_by")]
    if not time(9,15) <= a < b < d <= time(15,30):
        raise TradeError("Invalid intraday trading window")
    return c


def quote_price(quote, asof, cfg):
    if not quote or not quote.get("timestamp"):
        raise TradeError("Missing timestamped quote")
    age = (asof-stamp(quote["timestamp"])).total_seconds()
    if age < 0 or age > cfg["max_quote_age_seconds"]:
        raise TradeError("Stale or future quote")
    if quote.get("last_trade_time"):
        last_trade_age=(asof-stamp(quote["last_trade_time"])).total_seconds()
        if last_trade_age<0 or last_trade_age>cfg["max_quote_age_seconds"]:
            raise TradeError("Last trade is stale or future-dated")
    return number(quote.get("last_price"),"quote price",True)


def cost(qty, price, cfg):
    return qty*price*cfg["fee_bps"]/10000+cfg["fixed_fee_inr"]


def proposal(plan, inst, quote, asof, cfg, available, day_loss=0, trades=0, reserved_risk=0):
    asof = stamp(asof)
    if plan.get("currency")!="INR" or plan.get("mode")!="paper" or plan.get("side")!="buy":
        raise TradeError("Invalid plan mode/currency/side")
    if plan.get("instrument")!=asdict(inst) or plan.get("symbol")!=inst.key or not inst.tradable_long:
        raise TradeError("Instrument changed or unsupported")
    if inst.expiry and inst.expiry <= asof.date().isoformat():
        raise TradeError("Expiry-day/expired instruments are excluded from paper orders")
    if quote and quote.get("instrument_token") is not None and int(quote["instrument_token"])!=inst.token:
        raise TradeError("Quote instrument token mismatch")
    if inst.key in cfg.get("blocked",[]):
        raise TradeError("Instrument blocked")
    if not session(asof.date(), cfg["extra_closed"]) or not time.fromisoformat(cfg["no_entries_before"]) <= asof.time() <= time.fromisoformat(cfg["no_entries_after"]):
        raise TradeError("Outside configured entry window")
    signal_at=stamp(plan["signal_time"])
    if signal_at.date()!=asof.date():raise TradeError("Plan date mismatch")
    age = (asof-signal_at).total_seconds()
    if age<0 or age>cfg["max_signal_age_seconds"]:
        raise TradeError("Signal expired")
    last = quote_price(quote,asof,cfg)
    quoted = price_to_tick(last*(1+cfg["slippage_bps"]/10000),inst.tick_size,ROUND_CEILING)
    # This is a maximum entry price, not an executable market order.
    e = max(quoted,number(plan["entry"],"entry",True))
    s,t = number(plan["stop"],"stop",True),number(plan["target"],"target",True)
    if not s<last<t or not s<e<t:
        raise TradeError("Quote outside planned stop/target")
    stop_fill = price_to_tick(s*(1-cfg["slippage_bps"]/10000),inst.tick_size,ROUND_FLOOR)
    unit_risk = e-stop_fill+(e+stop_fill)*cfg["fee_bps"]/10000
    unit_reward = t-e-(e+t)*cfg["fee_bps"]/10000
    if unit_reward/unit_risk < cfg["min_reward_risk"]:
        raise TradeError("Reward/risk below limit after proportional estimated costs")
    if trades>=cfg["max_trades_per_day"]:
        raise TradeError("Daily trade limit reached")
    risk_budget = min(cfg["max_loss_per_trade_inr"], cfg["max_daily_loss_inr"]-day_loss-reserved_risk)
    cash = min(available-cfg["capital_inr"]*cfg["cash_buffer_pct"]/100,
               cfg["capital_inr"]*cfg["max_position_pct"]/100)
    lot = inst.lot_size
    qty = max(0, int(min((risk_budget-2*cfg["fixed_fee_inr"])/unit_risk,
                          (cash-cfg["fixed_fee_inr"])/(e*(1+cfg["fee_bps"]/10000)))/lot)*lot)
    if qty<=0:
        raise TradeError("No affordable lot within cash and risk limits")
    max_loss=qty*unit_risk+2*cfg["fixed_fee_inr"]
    if (qty*unit_reward-2*cfg["fixed_fee_inr"])/max_loss < cfg["min_reward_risk"]:
        raise TradeError("Reward/risk below limit after estimated fixed costs")
    ticket = {"symbol":inst.key,"exchange":inst.exchange,"tradingsymbol":inst.tradingsymbol,
              "transaction_type":"BUY","quantity":qty,"product":"MIS","order_type":"LIMIT",
              "price":e,"validity":"DAY","stop":s,"target":t,"flat_by":cfg["flat_by"],
              "mode":"paper","currency":"INR","date":asof.date().isoformat(),
              "valid_until":(stamp(plan["signal_time"])+timedelta(seconds=cfg["max_signal_age_seconds"])).isoformat(),
              "risk_at_stop_inr":round(max_loss,2),"estimated_entry_fee_inr":round(cost(qty,e,cfg),2),
              "estimated_cost_inr":round(qty*e+cost(qty,e,cfg),2),
              "instrument":asdict(inst),"plan":plan,"config_hash":fingerprint(cfg)}
    ticket["approval_id"]=fingerprint(ticket)
    return ticket


class Ledger:
    """SQLite transaction serializes approvals and prevents duplicate fills."""
    def __init__(self, path, cfg, source):
        self.cfg, self.source = settings(cfg),source
        Path(path).parent.mkdir(parents=True,exist_ok=True)
        self.db = sqlite3.connect(path,timeout=15)
        self.db.row_factory=sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY,value TEXT)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS trades (
            id TEXT PRIMARY KEY, symbol TEXT, day TEXT, opened TEXT, quantity INTEGER, entry REAL,
            stop REAL, target REAL, flat_by TEXT, entry_fee REAL, reserved_risk REAL, ticket TEXT,
            closed TEXT, exit REAL, exit_fee REAL, pnl REAL, reason TEXT)""")
        values={"mode":"paper","source":source,"config_hash":fingerprint(self.cfg)}
        with self.db:
            for k,v in values.items():
                self.db.execute("INSERT OR IGNORE INTO meta VALUES (?,?)",(k,v))
                if self.db.execute("SELECT value FROM meta WHERE key=?",(k,)).fetchone()[0]!=v:
                    raise TradeError("Ledger belongs to a different source or config; use a new ledger")

    def close(self):
        self.db.close()

    def state(self, day):
        rows=[dict(r) for r in self.db.execute("SELECT * FROM trades ORDER BY opened")]
        opened=[r for r in rows if r["closed"] is None]
        realized=sum(r["pnl"] for r in rows if r["pnl"] is not None)
        locked=sum(r["entry"]*r["quantity"]+r["entry_fee"] for r in opened)
        loss=sum(max(0,-r["pnl"]) for r in rows if r["closed"] and stamp(r["closed"]).date().isoformat()==day)
        return {"cash_inr":self.cfg["capital_inr"]+realized-locked,"realized_pnl_inr":realized,
                "day_loss_inr":loss,"reserved_risk_inr":sum(r["reserved_risk"] for r in opened),
                "trades_today":sum(r["day"]==day for r in rows),"open_positions":opened,"trades":rows}

    def propose(self, plan, inst, quote, asof):
        state=self.state(asof.date().isoformat())
        if any(r["symbol"]==inst.key for r in state["open_positions"]):
            raise TradeError("A paper position already exists for this symbol")
        if any(r["day"]!=asof.date().isoformat() for r in state["open_positions"]):
            raise TradeError("Unresolved prior-session paper position; reconcile before new entries")
        return proposal(plan,inst,quote,asof,self.cfg,state["cash_inr"],state["day_loss_inr"],
                        state["trades_today"],state["reserved_risk_inr"])

    def fill(self, ticket, approval, inst, quote, asof):
        clean=dict(ticket); ident=clean.pop("approval_id",None)
        if ident!=approval or ident!=fingerprint(clean):
            raise TradeError("Approval does not match the exact ticket")
        try:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM trades WHERE id=?",(ident,)).fetchone():
                raise TradeError("Ticket already filled")
            # Re-run all risk checks with updated quote/account; changed price/size requires new approval.
            current=self.propose(ticket["plan"],inst,quote,asof)
            if current!=ticket:
                raise TradeError("Quote/risk changed; create and approve a new ticket")
            q,e=ticket["quantity"],ticket["price"]
            self.db.execute("""INSERT INTO trades
                (id,symbol,day,opened,quantity,entry,stop,target,flat_by,entry_fee,reserved_risk,ticket)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (ident,inst.key,ticket["date"],asof.isoformat(),q,e,ticket["stop"],ticket["target"],
                 ticket["flat_by"],cost(q,e,self.cfg),ticket["risk_at_stop_inr"],json.dumps(ticket)))
            self.db.commit()
            return {"status":"PAPER_FILLED","id":ident,"quantity":q,"price":e}
        except Exception:
            self.db.rollback()
            raise

    def monitor(self, provider, asof):
        """Explicit invocation evaluates fresh snapshots; not a guaranteed stop."""
        asof=stamp(asof)
        rows=self.state(asof.date().isoformat())["open_positions"]
        if not rows:
            return []
        quotes=provider.quotes([provider.catalog().resolve(r["symbol"]) for r in rows])
        if provider.source == "kite":
            from .market import now_ist
            asof = now_ist()
        events=[]
        for r in rows:
            try:
                if r["day"]!=asof.date().isoformat() or not session(asof.date(),self.cfg["extra_closed"]) or not time(9,15)<=asof.time()<=time(15,30):
                    raise TradeError("Position unresolved outside normal session; reconcile manually")
                inst=provider.catalog().resolve(r["symbol"])
                if asdict(inst)!=json.loads(r["ticket"])["instrument"]:
                    raise TradeError("Instrument changed")
                p=quote_price(quotes.get(inst.key),asof,self.cfg)
                reason="stop" if p<=r["stop"] else "target" if p>=r["target"] else "time" if asof.time()>=time.fromisoformat(r["flat_by"]) else None
                if not reason:
                    events.append({"symbol":inst.key,"status":"OPEN","ltp":p}); continue
                exit_price=price_to_tick(p*(1-self.cfg["slippage_bps"]/10000),inst.tick_size,ROUND_FLOOR)
                fee=cost(r["quantity"],exit_price,self.cfg)
                pnl=round((exit_price-r["entry"])*r["quantity"]-r["entry_fee"]-fee,2)
                with self.db:
                    cur=self.db.execute("UPDATE trades SET closed=?,exit=?,exit_fee=?,pnl=?,reason=? WHERE id=? AND closed IS NULL",
                        (asof.isoformat(),exit_price,fee,pnl,reason,r["id"]))
                if cur.rowcount:
                    events.append({"symbol":inst.key,"status":"PAPER_CLOSED","reason":reason,"pnl_inr":pnl})
            except TradeError as exc:
                events.append({"symbol":r["symbol"],"status":"BLOCKED","reason":str(exc)})
        return events
