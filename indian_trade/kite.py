"""Read-only Kite Connect adapter and deterministic offline provider.

Only /session/token is POSTed (manual auth); the adapter has no order mutation API.
"""
from dataclasses import asdict
from datetime import datetime, timedelta
import csv
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import time
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from .market import Candle, Instrument, TradeError, now_ist, stamp, number

BASE = "https://api.kite.trade"
SESSION_FILE = Path(".indian-local/session.json")
ENV_FILE = Path(".env")
ENV_KEYS = ("KITE_API_KEY", "KITE_API_SECRET")
INTERVALS = {"1m": "minute", "5m": "5minute", "15m": "15minute", "1d": "day"}
ALIASES = {"NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:NIFTY BANK",
           "INDIA VIX": "NSE:INDIA VIX", "SENSEX": "BSE:SENSEX"}


def _request(path, key, token=None, params=None, form=None, raw=False):
    url = BASE + path + ("?" + urlencode(params, doseq=True) if params else "")
    headers = {"X-Kite-Version": "3", "Accept": "text/csv" if raw else "application/json"}
    if token:
        headers["Authorization"] = f"token {key}:{token}"
    data = urlencode(form).encode() if form is not None else None
    if data:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        with urlopen(Request(url, headers=headers, data=data), timeout=25) as response:
            body = response.read().decode("utf-8-sig")
    except HTTPError as exc:
        # Don't echo response bodies, credentials or URL query strings.
        msg = {401: "Authentication failed; log in again", 403: "Access denied; check Kite API permissions",
               429: "Kite rate limit exceeded; retry later"}.get(exc.code, f"Kite HTTP {exc.code}")
        raise TradeError(msg) from None
    except (URLError, TimeoutError, OSError) as exc:
        raise TradeError("Kite connection failed; check network") from None
    if raw:
        return body
    try:
        obj = json.loads(body)
        if obj.get("status") != "success" or "data" not in obj:
            raise TradeError("Kite returned an unsuccessful response")
        return obj["data"]
    except (ValueError, AttributeError) as exc:
        raise TradeError("Invalid Kite response") from None


def kite_credentials():
    """Read only Kite credentials from the local .env; process env takes precedence.
    Do not execute/interpolate the file or include its contents in errors.
    """
    values = {}
    try:
        lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        lines = []
    except (OSError, UnicodeError):
        raise TradeError("Cannot read .env; use a local UTF-8 text file") from None
    for line_no, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if key not in ENV_KEYS:
            continue
        value = value.strip()
        if not sep or key in values:
            raise TradeError(f"Invalid or duplicate Kite setting on .env line {line_no}")
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise TradeError(f"Unclosed quote on .env line {line_no}")
            value = value[1:-1]
        elif "#" in value:
            value = value.split("#", 1)[0].strip()
        values[key] = value
    return {key: os.environ.get(key) or values.get(key) for key in ENV_KEYS}


def login_url(key=None):
    key = key or kite_credentials()["KITE_API_KEY"]
    if not key:
        raise TradeError("Set KITE_API_KEY in .env or your local environment")
    return "https://kite.zerodha.com/connect/login?" + urlencode({"v": 3, "api_key": key})


def login():
    """Manual browser login; request token is never persisted."""
    credentials = kite_credentials()
    key = credentials["KITE_API_KEY"]
    print("Open this URL in your browser and log in manually:\n" + login_url(key))
    secret = credentials["KITE_API_SECRET"] or getpass.getpass("Kite API secret: ")
    request_token = getpass.getpass("Request token from redirect (not the full URL): ").strip()
    if not secret or not request_token:
        raise TradeError("Missing login inputs")
    checksum = hashlib.sha256((key + request_token + secret).encode()).hexdigest()
    data = _request("/session/token", key, form={"api_key": key, "request_token": request_token,
                                                "checksum": checksum})
    if not isinstance(data, dict) or not data.get("access_token"):
        raise TradeError("Kite did not return a session token")
    SESSION_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Exclusive temporary file prevents following an unexpected existing symlink.
    temp = SESSION_FILE.with_suffix(".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"api_key": key, "access_token": data["access_token"]}, fh)
    os.replace(temp, SESSION_FILE)
    print("Session saved locally. Never commit the session directory.")


class Catalog:
    def __init__(self, rows):
        self.items = {}
        for row in rows:
            # Other Kite segments (commodities, currency) are out of scope.
            if row.get("exchange") not in ("NSE", "BSE", "NFO", "BFO"):
                continue
            inst = Instrument.from_row(row)
            if inst.key in self.items:
                raise TradeError(f"Duplicate instrument {inst.key}")
            self.items[inst.key] = inst

    def resolve(self, symbol):
        key = symbol.strip().upper()
        key = ALIASES.get(key, key)
        if ":" not in key:
            key = "NSE:" + key
        if key not in self.items:
            raise TradeError(f"Instrument not in Kite master: {key}. Use exact exchange:tradingsymbol.")
        return self.items[key]

    def universe(self, group, exchange="NSE", members=None, day=None):
        day = day or now_ist().date()
        if group == "watchlist":
            if not members:
                raise TradeError("Provide a current watchlist; index membership is not hardcoded")
            return list(dict.fromkeys(self.resolve(x).key for x in members))
        if group == "fno":
            segment = "NFO" if exchange == "NSE" else "BFO"
            names = {i.name for i in self.items.values() if i.exchange == segment and
                     i.kind in ("FUT", "CE", "PE") and i.expiry and i.expiry >= day.isoformat()}
            # Underlying name is typically tradingsymbol; indices are opt-in aliases.
            return sorted(i.key for i in self.items.values() if i.exchange == exchange and
                          i.kind == "EQ" and not i.is_index and i.tradingsymbol in names)
        if group != "equity":
            raise TradeError("Unknown universe")
        return sorted(i.key for i in self.items.values() if i.exchange == exchange and
                      i.kind == "EQ" and not i.is_index and i.tradable_long)

    def option_contracts(self, underlying, day, expiry=None, exchange="NFO"):
        name = underlying.upper()
        if name == "NIFTY 50":
            name = "NIFTY"
        if name == "NIFTY BANK":
            name = "BANKNIFTY"
        items = [i for i in self.items.values() if i.exchange == exchange and i.name == name and
                 i.kind in ("CE", "PE") and i.expiry and i.expiry >= day.isoformat()]
        expiries = sorted({i.expiry for i in items})
        expiry = expiry or (expiries[0] if expiries else None)
        if expiry not in expiries:
            raise TradeError("No matching unexpired option contracts")
        return sorted((i for i in items if i.expiry == expiry), key=lambda i: (i.strike, i.kind))


class Kite:
    source = "kite"
    def __init__(self):
        self.key = kite_credentials()["KITE_API_KEY"]
        self.token = os.getenv("KITE_ACCESS_TOKEN")
        if self.key and not self.token and SESSION_FILE.exists():
            try:
                data = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
                if data.get("api_key") == self.key:
                    self.token = data.get("access_token")
            except (OSError, ValueError):
                raise TradeError("Local Kite session cannot be read; log in again") from None
        if not self.key or not self.token:
            raise TradeError("Kite credentials unavailable. Set KITE_API_KEY in .env and run login locally.")
        self._catalog = None
        self._next_call = 0.0

    def get(self, path, params=None, raw=False):
        wait = self._next_call - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            return _request(path, self.key, self.token, params, raw=raw)
        finally:
            # Conservative single-process pacing, including error responses.
            self._next_call = time.monotonic() + 1.05

    def catalog(self):
        if self._catalog is None:
            self._catalog = Catalog(csv.DictReader(io.StringIO(self.get("/instruments", raw=True))))
        return self._catalog

    def candles(self, instrument, start, end, interval):
        if interval not in INTERVALS or start > end:
            raise TradeError("Invalid interval or date range")
        # Bounded windows avoid huge history calls; 5m up to 60 calendar days.
        limit = {"1m": 30, "5m": 60, "15m": 60, "1d": 365}[interval]
        rows = {}
        cursor, end = stamp(start), stamp(end)
        while cursor <= end:
            until = min(end, cursor + timedelta(days=limit-1))
            data = self.get(f"/instruments/historical/{instrument.token}/{INTERVALS[interval]}",
                            {"from": cursor.strftime("%Y-%m-%d %H:%M:%S"),
                             "to": until.strftime("%Y-%m-%d %H:%M:%S"),
                             "oi": int(instrument.kind in ("CE", "PE", "FUT"))})
            if not isinstance(data, dict) or not isinstance(data.get("candles"), list):
                raise TradeError("Kite returned invalid candle data")
            for row in data["candles"]:
                candle = Candle.from_row(row)
                if start <= candle.start <= end:
                    if candle.start in rows and rows[candle.start] != candle:
                        raise TradeError("Conflicting candles from Kite")
                    rows[candle.start] = candle
            cursor = until + timedelta(seconds=1)
        return [rows[k] for k in sorted(rows)]

    def quotes(self, instruments):
        keys = list(dict.fromkeys(i.key for i in instruments))
        data = {}
        for k in range(0, len(keys), 200):
            response = self.get("/quote", {"i": keys[k:k+200]})
            if not isinstance(response, dict):
                raise TradeError("Invalid Kite quote response")
            data.update({key: q for key, q in response.items() if key in keys[k:k+200]})
        return data

    def account(self):
        # Read-only account queries. Keep results local.
        return {p: self.get("/" + p) for p in ("user/margins", "portfolio/holdings", "portfolio/positions", "orders")}


class Fixture:
    source = "offline-fixture"
    def __init__(self, path):
        from .market import load_json
        self.doc = load_json(path)
        # Keep the fixture source separate from real Kite data. A fixture may carry
        # an explicit scenario ID for successive quote snapshots in one replay.
        self.source = "offline-fixture:" + str(self.doc.get("scenario_id") or hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16])
        self._catalog = Catalog(self.doc["instruments"])

    def catalog(self):
        return self._catalog

    def candles(self, instrument, start, end, interval):
        rows = [Candle.from_row(r) for r in self.doc.get("candles", {}).get(instrument.key, {}).get(interval, [])]
        return sorted((r for r in rows if stamp(start) <= r.start <= stamp(end)), key=lambda x: x.start)

    def quotes(self, instruments):
        return {i.key: self.doc["quotes"][i.key] for i in instruments if i.key in self.doc.get("quotes", {})}

    def account(self):
        raise TradeError("Account data is unavailable in offline mode")
