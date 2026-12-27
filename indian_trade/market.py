"""NSE normal-session clock and validated instrument/candle models."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30), "IST")
OPEN, CLOSE = time(9, 15), time(15, 30)
BAR_MIN = 5
SESSION_BARS = 75
# Capital-market holiday circulars 71775 (2026) and 78111 (2027), plus
# 2026-01-15 election closure. Normal sessions only; special sessions excluded.
HOLIDAYS = set("""
2026-01-15 2026-01-26 2026-03-03 2026-03-26 2026-03-31 2026-04-03
2026-04-14 2026-05-01 2026-05-28 2026-06-26 2026-09-14 2026-10-02
2026-10-20 2026-11-10 2026-11-24 2026-12-25
2027-01-26 2027-03-10 2027-03-22 2027-03-26 2027-04-14 2027-04-15
2027-04-19 2027-05-17 2027-06-16 2027-10-29
""".split())


class TradeError(Exception):
    """User-actionable validation or market-data error."""


def now_ist():
    return datetime.now(IST)


def stamp(value):
    """Kite timestamps without explicit offsets are IST, never machine local time."""
    try:
        d = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return d.replace(tzinfo=IST) if d.tzinfo is None else d.astimezone(IST)
    except (ValueError, TypeError) as exc:
        raise TradeError("Invalid timestamp") from exc


def session(day, extra_closed=()):
    if day.year not in (2026, 2027):
        raise TradeError("Calendar not verified for this year; update the exchange holiday calendar")
    if day.weekday() >= 5 or day.isoformat() in HOLIDAYS or day.isoformat() in extra_closed:
        return None
    return datetime.combine(day, OPEN, IST), datetime.combine(day, CLOSE, IST)


def number(value, name="value", positive=False):
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise TradeError(f"Invalid {name}") from exc
    if not math.isfinite(n) or (positive and n <= 0):
        raise TradeError(f"Invalid {name}")
    return n


def price_to_tick(price, tick, rounding):
    try:
        p, t = Decimal(str(price)), Decimal(str(tick))
        if not p.is_finite() or not t.is_finite() or p <= 0 or t <= 0:
            raise InvalidOperation
        return float((p / t).to_integral_value(rounding=rounding) * t)
    except (InvalidOperation, ValueError) as exc:
        raise TradeError("Invalid price or tick size") from exc


@dataclass(frozen=True)
class Instrument:
    exchange: str
    tradingsymbol: str
    token: int
    kind: str
    lot_size: int
    tick_size: float
    name: str = ""
    expiry: str = ""
    strike: float = 0
    segment: str = ""

    @property
    def key(self):
        return f"{self.exchange}:{self.tradingsymbol}"

    @classmethod
    def from_row(cls, row):
        try:
            exchange = str(row["exchange"]).upper()
            symbol = str(row["tradingsymbol"]).strip().upper()
            kind = str(row["instrument_type"]).upper()
            token, lot = int(row["instrument_token"]), int(row["lot_size"])
            tick = number(row["tick_size"], "tick size")
            strike = number(row.get("strike") or 0, "strike")
            expiry = str(row.get("expiry") or "")
            if expiry:
                date.fromisoformat(expiry)
        except (KeyError, ValueError, TypeError) as exc:
            raise TradeError("Invalid instrument master row") from exc
        if not symbol or token <= 0 or lot < 0 or tick < 0 or strike < 0:
            raise TradeError("Invalid instrument master row")
        return cls(exchange, symbol, token, kind, lot, tick, str(row.get("name") or "").upper(),
                   expiry, strike, str(row.get("segment") or ""))

    @property
    def is_index(self):
        return self.segment.upper() == "INDICES" or self.kind == "INDEX"

    @property
    def tradable_long(self):
        return not self.is_index and self.kind in ("EQ", "CE", "PE") and self.lot_size > 0 and self.tick_size > 0


@dataclass(frozen=True)
class Candle:
    start: datetime
    o: float
    h: float
    l: float
    c: float
    v: float
    oi: float | None = None

    @classmethod
    def from_row(cls, row):
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            raise TradeError("Incomplete candle")
        d = stamp(row[0])
        o, h, l, c = (number(x, "candle price", True) for x in row[1:5])
        v = number(row[5], "volume")
        oi = number(row[6], "open interest") if len(row) > 6 and row[6] is not None else None
        if h < max(o, c) or l > min(o, c) or h < l or v < 0 or (oi is not None and oi < 0):
            raise TradeError("Inconsistent candle OHLC/volume")
        return cls(d, o, h, l, c, v, oi)


def closed_bars(candles, day, asof, minutes=5, extra_closed=()):
    """Only contiguous completed normal-session bars, no duplicates or future bars."""
    bounds = session(day, extra_closed)
    if bounds is None:
        return []
    if minutes not in (1, 5, 15):
        raise TradeError("Unsupported intraday interval")
    start, end = bounds
    cutoff = min(stamp(asof), end)
    step = timedelta(minutes=minutes)
    rows = {}
    for b in candles:
        if not start <= b.start < end or b.start + step > cutoff:
            continue
        if (b.start - start).total_seconds() % step.total_seconds():
            continue
        if b.start in rows and rows[b.start] != b:
            raise TradeError("Conflicting duplicate candle")
        rows[b.start] = b
    # Missing early bars make opening range invalid, not a smaller range.
    ordered = sorted(rows.values(), key=lambda b: b.start)
    if any(b.start != start + i * step for i, b in enumerate(ordered)):
        raise TradeError("Missing intraday candle(s); no signal")
    return ordered


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TradeError(f"Cannot read JSON: {path}") from exc
