"""Adapt upstream daily setup and Monte Carlo algorithms to Indian sessions."""
from dataclasses import asdict
from datetime import datetime, timedelta, time
from decimal import ROUND_FLOOR, ROUND_CEILING
import importlib.util
import hashlib
import json
from pathlib import Path

from .market import (TradeError, IST, OPEN, CLOSE, SESSION_BARS, BAR_MIN, session,
                     stamp, closed_bars, number, price_to_tick)


def legacy_module(folder, filename):
    path = Path(__file__).resolve().parents[1] / folder / filename
    spec = importlib.util.spec_from_file_location("indian_legacy_" + folder.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_scanner = legacy_module("trader-scanner", "scan.py")
_tm = legacy_module("trader-timemachine", "timemachine.py")
_tm.OPEN_MIN = 9 * 60 + 15
_tm.CLOSE_MIN = 15 * 60 + 30
_tm.SESSION_BARS = SESSION_BARS


def daily_scan(candles, asof, min_price=0, min_volume=0):
    rows = {}
    for b in candles:
        if b.start.date() < asof.date() or (b.start.date() == asof.date() and asof.time() >= CLOSE):
            rows[b.start.date()] = b
    bars = [rows[d] for d in sorted(rows)]
    if len(bars) < 30:
        raise TradeError("Need at least 30 completed daily candles")
    last = bars[-1]
    if last.c < min_price or last.v < min_volume:
        return {"status": "filtered", "setups": [], "close": last.c, "volume": last.v}
    tags, metrics = _scanner.find_setups([b.c for b in bars])
    return {"status": "ok", "setups": tags, "close": last.c, "volume": last.v,
            "date": last.start.date().isoformat(), "metrics": metrics}


def orb_signal(candles, asof, minutes=15, cutoff="15:00", before="09:30", side="buy", extra_closed=()):
    asof = stamp(asof)
    if minutes < 5 or minutes > 120 or minutes % BAR_MIN:
        raise TradeError("Opening range must be 5–120 minutes in multiples of five")
    if side not in ("buy", "sell"):
        raise TradeError("Unknown signal direction")
    bounds = session(asof.date(), extra_closed)
    if not bounds:
        return {"status": "closed", "reason": "No normal market session"}
    bars = closed_bars(candles, asof.date(), asof, extra_closed=extra_closed)
    n = minutes // BAR_MIN
    if len(bars) < n:
        return {"status": "waiting", "reason": "Opening range incomplete", "bars": len(bars)}
    hi, lo = max(b.h for b in bars[:n]), min(b.l for b in bars[:n])
    base = {"range_high": hi, "range_low": lo, "or_minutes": minutes, "side": side}
    if hi <= lo:
        return dict(base, status="waiting", reason="Opening range has no width")
    before, cutoff = time.fromisoformat(before), time.fromisoformat(cutoff)
    for i, b in enumerate(bars[n:], start=n):
        close_time = b.start + timedelta(minutes=5)
        if before <= close_time.time() <= cutoff and (b.c > hi if side == "buy" else b.c < lo):
            # Signal is a historical observation, not permission to enter at its close.
            return dict(base, status="triggered", entry=b.c, bar_index=i, signal_time=close_time.isoformat(),
                        age_minutes=(asof-close_time).total_seconds()/60,
                        entry_window_open=before <= asof.time() <= cutoff)
    return dict(base, status="expired" if asof.time() > cutoff else "waiting")


def make_plan(inst, signal, target_r=2.0, stop_rule="or-mid"):
    if signal.get("status") != "triggered" or not signal.get("entry_window_open"):
        raise TradeError("No active signal")
    if not inst.tradable_long or signal["side"] != "buy":
        raise TradeError("Only cash equity and long-option paper plans supported")
    if stop_rule not in ("or-mid", "or-low"):
        raise TradeError("Invalid stop rule")
    e = price_to_tick(signal["entry"], inst.tick_size, ROUND_CEILING)
    raw = (signal["range_high"] + signal["range_low"])/2 if stop_rule == "or-mid" else signal["range_low"]
    s = price_to_tick(raw, inst.tick_size, ROUND_FLOOR)
    if s >= e:
        raise TradeError("Stop must be below the entry")
    target_r = number(target_r, "reward/risk", True)
    t = price_to_tick(e + (e-s)*target_r, inst.tick_size, ROUND_CEILING)
    return {"instrument": asdict(inst), "symbol": inst.key, "side": "buy", "entry": e, "stop": s,
            "target": t, "signal_time": signal["signal_time"], "bar_index": signal["bar_index"],
            "or_minutes": signal["or_minutes"], "stop_rule": stop_rule, "target_r": target_r,
            "currency": "INR", "mode": "paper"}


def complete_sessions(candles, before, extra_closed=()):
    days = {}
    for b in candles:
        if b.start.date() < before:
            days.setdefault(b.start.date(), []).append(b)
    full, skipped = [], []
    for d, rows in sorted(days.items()):
        if not session(d, extra_closed):
            continue
        try:
            bars = closed_bars(rows, d, datetime.combine(d, CLOSE, IST), extra_closed=extra_closed)
        except TradeError:
            bars = []
        if len(bars) == SESSION_BARS:
            full.append((d.isoformat(), [{"o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": b.v} for b in bars]))
        else:
            skipped.append(d.isoformat())
    return full, skipped


def simulate(plan, candles, replays=10000, seed=19, flat_by="15:15", extra_closed=()):
    if not 1 <= replays <= 100000:
        raise TradeError("Replays must be 1–100000")
    when = stamp(plan["signal_time"])
    full, skipped = complete_sessions(candles, when.date(), extra_closed)
    if len(full) < 20:
        raise TradeError("Need 20 complete prior normal sessions")
    end = time.fromisoformat(flat_by)
    if end.second or end.microsecond:raise TradeError("Flat time must be on the five-minute grid")
    last = (end.hour*60 + end.minute - (9*60+15))//5 - 1
    k = int(plan["bar_index"])
    if end > CLOSE or end.minute % 5 or not 0 <= k < last < SESSION_BARS:
        raise TradeError("Invalid simulation time span")
    result = _tm.simulate(_tm.build_pool(full), plan["entry"], plan["stop"], plan["target"], k, last,
                          replays=replays, seed=seed, side=plan["side"])
    return {"mode": "simulation", "sessions": len(full), "skipped": skipped, "result": result,
            "note": "Upstream resampling model assumes stop/target fills, ignores costs and gaps; not a prediction."}


def backtest(inst, candles, before, minutes=15, target_r=2.0, flat_by="15:15", cutoff="15:00",
             qty=None, fee_bps=0, fixed_fee=0, slippage_bps=0, extra_closed=()):
    """Historical ORB with next-bar open entry; conservative stop-first/gap treatment."""
    if not inst.tradable_long:
        raise TradeError("Backtest supports cash equity and individual long option contracts")
    qty = inst.lot_size if qty is None else qty
    if not isinstance(qty, int) or qty <= 0 or qty % inst.lot_size:
        raise TradeError("Invalid lot quantity")
    if minutes < 5 or minutes > 120 or minutes % 5:
        raise TradeError("Invalid opening range")
    target_r = number(target_r, "target R", True)
    fee_bps, fixed_fee, slippage_bps = (number(x) for x in (fee_bps, fixed_fee, slippage_bps))
    if min(fee_bps, fixed_fee, slippage_bps) < 0 or slippage_bps >= 10000:
        raise TradeError("Invalid cost assumptions")
    def index(t):
        t = time.fromisoformat(t)
        if t.minute%5 or t.second or t.microsecond:raise TradeError("Time must be on the five-minute grid")
        return (t.hour*60+t.minute-555)//5
    last, last_entry = index(flat_by)-1, index(cutoff)-1
    n = minutes//5
    if not n <= last_entry < last < SESSION_BARS:
        raise TradeError("Invalid cutoff/flat time")
    full, skipped = complete_sessions(candles, before, extra_closed)
    trades = []
    for day, bars in full:
        hi = max(x["h"] for x in bars[:n])
        lo = min(x["l"] for x in bars[:n])
        trigger = next((i for i in range(n, last_entry+1) if bars[i]["c"] > hi), None)
        if trigger is None or trigger+1 > last:
            continue
        e = price_to_tick(bars[trigger+1]["o"]*(1+slippage_bps/10000), inst.tick_size, ROUND_CEILING)
        s = price_to_tick((hi+lo)/2, inst.tick_size, ROUND_FLOOR)
        if s >= e:
            continue
        t = price_to_tick(e+(e-s)*target_r, inst.tick_size, ROUND_CEILING)
        out, reason = bars[last]["c"], "time"
        for b in bars[trigger+1:last+1]:
            if b["o"] <= s or b["l"] <= s:
                out, reason = min(b["o"], s), "stop"
                break
            if b["o"] >= t or b["h"] >= t:
                out, reason = t, "target"
                break
        out = price_to_tick(out*(1-slippage_bps/10000), inst.tick_size, ROUND_FLOOR)
        cost = (e+out)*qty*fee_bps/10000 + 2*fixed_fee
        trades.append({"date": day, "entry": e, "exit": out, "stop": s, "target": t, "qty": qty,
                       "reason": reason, "fees_inr": round(cost,2), "pnl_inr": round((out-e)*qty-cost,2)})
    equity = peak = drawdown = 0
    for t in trades:
        equity += t["pnl_inr"]
        peak = max(peak, equity)
        drawdown = max(drawdown, peak-equity)
    return {"sessions": len(full), "skipped": skipped, "trade_count": len(trades),
            "wins": sum(t["pnl_inr"]>0 for t in trades), "net_pnl_inr": round(equity,2),
            "max_drawdown_inr": round(drawdown,2), "trades": trades,
            "note": "Fixed quantity historical replay, not capital-compounded; fees/slippage are user assumptions."}


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
