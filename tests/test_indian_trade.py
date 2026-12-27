"""Offline Indian integration tests, no broker credentials or order calls."""
import json
import tempfile
import unittest
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch

from indian_trade.market import (IST, Candle, Instrument, TradeError, session, stamp, closed_bars)
from indian_trade.kite import Catalog, Fixture, Kite, _request
from indian_trade.strategy import orb_signal, make_plan, daily_scan, simulate, backtest
from indian_trade.options import payoff, chain
from indian_trade.paper import Ledger, settings

DAY=date(2026,12,24)
ASOF=datetime.combine(DAY,time(9,36),IST)


def candle_rows(day,n=75):
    start=datetime.combine(day,time(9,15),IST)
    rows=[]
    for i in range(n):
        # First three bars range 99–101; fourth closes at 103.
        o,h,l,c=(100,101,99,100) if i<3 else (102,104,101,103) if i==3 else (103,109,102,106)
        rows.append(Candle.from_row([(start+timedelta(minutes=i*5)).isoformat(),o,h,l,c,1000]))
    return rows


def instrument_row(symbol="TEST", exchange="NSE", kind="EQ", lot=1, tick=.05, expiry="", strike=0,token=101,name="TEST"):
    return {"exchange":exchange,"tradingsymbol":symbol,"instrument_token":token,"instrument_type":kind,
            "lot_size":lot,"tick_size":tick,"expiry":expiry,"strike":strike,"name":name,"segment":exchange}


def config():
    cfg=json.loads(Path("india.config.example.json").read_text())
    cfg.update(fee_bps=0, fixed_fee_inr=0, slippage_bps=0)
    return settings(cfg)


class TestIndianTrade(unittest.TestCase):
    def setUp(self):
        self.catalog=Catalog([instrument_row(),instrument_row("NIFTY27JAN22000CE","NFO","CE",50,.05,"2027-01-28",22000,102,"NIFTY"),
                              instrument_row("NIFTY27JAN22100CE","NFO","CE",50,.05,"2027-01-28",22100,103,"NIFTY")])
        self.inst=self.catalog.resolve("TEST")
        self.signal=orb_signal(candle_rows(DAY),ASOF)
        self.plan=make_plan(self.inst,self.signal)
        self.plan["source"]="offline-fixture:test"

    def test_clock_holidays(self):
        self.assertEqual(stamp("2026-12-24T03:45:00Z").time(),time(9,15))
        self.assertEqual(session(DAY)[1]-session(DAY)[0],timedelta(minutes=375))
        self.assertIsNone(session(date(2026,12,25)))
        self.assertIsNone(session(date(2027,1,26)))
        self.assertIsNone(session(date(2026,12,26)))
        with self.assertRaises(TradeError):session(date(2028,1,3))

    def test_no_future_candle(self):
        rows=candle_rows(DAY)
        self.assertEqual(len(closed_bars(rows,DAY,ASOF)),4)
        self.assertEqual(self.signal["status"],"triggered")
        self.assertEqual(self.signal["bar_index"],3)
        self.assertEqual(orb_signal(rows,stamp("2026-12-24T09:34:00+05:30"))["status"],"waiting")
        with self.assertRaises(TradeError):orb_signal([rows[0],*rows[2:]],ASOF)

    def test_universe_and_no_guessed_token(self):
        self.assertEqual(self.catalog.resolve("TEST").key,"NSE:TEST")
        self.assertEqual(self.catalog.universe("equity"),["NSE:TEST"])
        with self.assertRaises(TradeError):self.catalog.resolve("UNKNOWN")
        with self.assertRaises(TradeError):self.catalog.option_contracts("NIFTY",DAY,"2027-02-01")

    def test_payoff(self):
        result=payoff(self.catalog,[{"symbol":"NFO:NIFTY27JAN22000CE","side":"buy","lots":1,"premium":100},
            {"symbol":"NFO:NIFTY27JAN22100CE","side":"sell","lots":1,"premium":40}],[21900,22060,22200])
        self.assertEqual(result["max_loss_inr"],3000)
        self.assertEqual(result["max_profit_inr"],2000)
        self.assertEqual(result["breakevens"],[22060])
        self.assertEqual(result["scenarios"][1]["pnl_inr"],0)

    def test_short_call_unbounded(self):
        result=payoff(self.catalog,[{"symbol":"NFO:NIFTY27JAN22000CE","side":"sell","lots":1,"premium":100}],[22000])
        self.assertTrue(result["unbounded_loss"])
        self.assertIsNone(result["max_loss_inr"])

    def test_simulation_and_replay(self):
        rows=[]
        d=DAY-timedelta(days=1)
        while len(rows)<25*75:
            if session(d):rows.extend(candle_rows(d))
            d-=timedelta(days=1)
        result=simulate(self.plan,rows,replays=50,seed=12)
        self.assertEqual(result["sessions"],25)
        self.assertAlmostEqual(sum(result["result"][k] for k in ("p_target","p_stop","p_neither")),1)
        hist=backtest(self.inst,rows,DAY,fee_bps=5,fixed_fee=1,slippage_bps=5)
        self.assertEqual(hist["trade_count"],25)
        self.assertGreater(hist["trades"][0]["fees_inr"],0)
        self.assertEqual(hist["trades"][0]["entry"],103.1)

    def test_paper_approval_risk_duplicate_stop(self):
        class Provider:
            source="offline-fixture:test"
            def __init__(self, catalog): self._catalog=catalog
            def catalog(self):return self._catalog
            def quotes(self, insts):return {i.key:{"last_price":99,"timestamp":ASOF.isoformat()} for i in insts}
        quote={"last_price":103,"timestamp":ASOF.isoformat()}
        with tempfile.TemporaryDirectory() as d:
            ledger=Ledger(Path(d)/"paper.sqlite",config(),"offline-fixture:test")
            ticket=ledger.propose(self.plan,self.inst,quote,ASOF)
            self.assertLessEqual(ticket["risk_at_stop_inr"],1000)
            with self.assertRaises(TradeError):ledger.fill(ticket,"no",self.inst,quote,ASOF)
            self.assertEqual(ledger.fill(ticket,ticket["approval_id"],self.inst,quote,ASOF)["status"],"PAPER_FILLED")
            with self.assertRaises(TradeError):ledger.fill(ticket,ticket["approval_id"],self.inst,quote,ASOF)
            ev=ledger.monitor(Provider(self.catalog),ASOF)
            self.assertEqual(ev[0]["reason"],"stop")
            self.assertLess(ev[0]["pnl_inr"],0)
            self.assertFalse(ledger.state(DAY.isoformat())["open_positions"])
            ledger.close()

    def test_stale_quote_and_expired_signal(self):
        with tempfile.TemporaryDirectory() as d:
            ledger=Ledger(Path(d)/"paper.sqlite",config(),"offline-fixture:test")
            with self.assertRaises(TradeError):ledger.propose(self.plan,self.inst,{"last_price":103,"timestamp":"2026-12-24T09:00:00+05:30"},ASOF)
            with self.assertRaises(TradeError):ledger.propose(self.plan,self.inst,{"last_price":103,"timestamp":ASOF.isoformat()},ASOF+timedelta(minutes=10))
            ledger.close()

    def test_kite_read_only_endpoints(self):
        with patch.dict("os.environ",{"KITE_API_KEY":"fake","KITE_ACCESS_TOKEN":"fake"}):
            kite=Kite()
        with patch("indian_trade.kite._request",return_value={"candles":[["2026-12-24T09:15:00+05:30",100,101,99,100,10]]}) as req:
            rows=kite.candles(self.inst,stamp("2026-12-24T09:15:00+05:30"),ASOF,"5m")
            self.assertEqual(len(rows),1)
            self.assertEqual(req.call_args.args[0],"/instruments/historical/101/5minute")
            self.assertIsNone(req.call_args.kwargs.get("form"))
        self.assertFalse(hasattr(kite,"place_order"))

    def test_daily_upstream_setups(self):
        rows=[Candle.from_row([(ASOF-timedelta(days=45-i)).isoformat(),100+i,101+i,99+i,100+i,1000]) for i in range(40)]
        self.assertIn("breakout_20d",daily_scan(rows,ASOF)["setups"])


if __name__=="__main__":unittest.main()
