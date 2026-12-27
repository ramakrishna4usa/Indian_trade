# Indian Trade

Indian market adaptation of [Jake Schincariol's Day Trader skill](https://github.com/Jakeschincariol/day-trader-skill), under the original MIT license. The upstream Python scripts and fixtures remain intact in the root `trader-*` directories; they are US-only legacy tools, not Indian order execution tools. For Indian trading, use **`python -m indian_trade`** or the new Indian Trade skill. Do not run the old Alpaca broker script with Indian plans.

## Status and safety

Research/backtesting and local paper trading only. The Kite adapter can authenticate, read quotes, candles, instrument metadata and account information, and optionally stream market data. It has **no real order placement, cancellation or modification method**. Never supply secrets in chat, GitHub, command-line arguments or logs. No strategy guarantees profitability. Before any real-order implementation, separately verify current Zerodha/API entitlements, exchange/SEBI retail-algo requirements, margins, broker restrictions and order lifecycle handling.

| Original skill | Indian workflow |
|---|---|
| Scanner | `universe`, `scan` (daily setups and ORB) |
| Entry | `entry` (complete 5-minute opening-range breakout signals) |
| Exit | `plan` (tick-aligned stop, target) |
| Time Machine | `simulate` (upstream resampling), `backtest` (historical ORB) |
| Risk and Budget | `ticket` (INR loss, lot, cash, cost, daily limit, freshness checks) |
| Broker | `approve` (explicit exact-ticket approval, **local paper fill only**) |
| Alerts | `monitor`, `stream` (read-only prices/ticks); `journal` |
| News | `news` (unofficial Yahoo India RSS; optional offline RSS) |
| Analyst | `earnings` (normalized exchange-results CSV) |
| Pelosi tracker | `events` (normalized NSE/BSE news, announcements, bulk/block/insider transactions CSV) |

Option chain and same-expiry multi-leg payoff analysis are additional commands. Options and futures instruments are discovered from Kite's master, not guessed. Live orders, margin/short/futures paper execution and automated multi-leg execution are deliberately unavailable. Cash equity and individual long-option paper plans are supported; index symbols themselves cannot be ordered. Cash-only sizing is conservative and is not a broker margin calculation. No US PDT or dollar limits are applied to the Indian workflow.

## Windows setup

Python 3.10+ is required for the Indian package. Core commands are standard-library Python.
In PowerShell, from your clone:

```powershell
git switch indian-market-integration
Copy-Item india.config.example.json india.config.json
python -m indian_trade --help
python -m unittest discover -s tests -p test_indian_trade.py -v
python -m indian_trade clock
```

Edit the local config to your own capital and risk limits before using it. Example capital, thresholds, fee basis points and flat fees are **illustrative, not recommended trading settings or current statutory rates**. Costs are user-supplied estimates for both sides, not exact Zerodha/STT/GST/stamp-duty computation. Review charge schedules and choose realistic slippage. Gaps and execution issues can exceed stop-based estimated risk.

### Kite Connect login (manual)

1. Create your Kite Connect developer app and configure its redirect URL and market-data entitlement.
2. Create a local credentials file in the repository root (PowerShell):
   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```
   Enter your own values, save and close Notepad:
   ```dotenv
   KITE_API_KEY=your_actual_api_key
   KITE_API_SECRET=your_actual_api_secret
   ```
   The application reads this file automatically. Existing non-empty PowerShell environment variables take precedence. Use one setting per line, without PowerShell syntax; quotes are optional. The real .env is ignored by Git and is plaintext; restrict its file permissions to your account and never share it.
   ```powershell
   python -m indian_trade login
   ```
3. Open the URL printed in the terminal, sign in normally on Kite, and copy only the short-lived request token from your redirect URL. With the secret in .env, the terminal prompts only for the request token (without echoing it). It exchanges the token and saves the access token separately in `.indian-local/session.json` (ignored by Git). No need to put the access token in .env; an explicitly set `KITE_ACCESS_TOKEN` environment variable overrides the saved session.
4. The session expires per Kite's login rules; run the manual login again when required. Never automate 2FA, share tokens or print private account details in public.

```powershell
python -m indian_trade quote NIFTY BANKNIFTY NSE:INFY
python -m indian_trade account
python -m indian_trade universe --group fno --out .indian-local/fno.txt
python -m indian_trade scan --watchlist .indian-local/fno.txt --limit 25
python -m indian_trade scan NSE:INFY NSE:RELIANCE --mode orb
```

The watchlist accepts one exchange-qualified symbol per line (or SYMBOL|Name). Use the current exchange-published NIFTY 50/NIFTY 500 constituents as a watchlist; the package never pretends all NSE shares are index members. The F&O universe matches unexpired derivative names to cash underlyings, and may omit special naming cases. A scan is paced sequentially; a large universe will take time and may encounter rate limits. Kite historical candle polling is a research tool, not exchange tick-level live execution.

### Trade research and paper workflow

During the normal session, for a chosen stock with a current valid signal:

```powershell
python -m indian_trade entry NSE:INFY
python -m indian_trade plan NSE:INFY --out .indian-local/plan.json
python -m indian_trade simulate .indian-local/plan.json --out .indian-local/simulation.json
python -m indian_trade backtest NSE:INFY --days 90 --qty 1
python -m indian_trade ticket .indian-local/plan.json --out .indian-local/ticket.json
```

Review the ticket's cash requirement, quantity, stop, target and risk. If you explicitly decide to simulate the trade, copy the exact approval ID:

```powershell
$ticket = Get-Content .indian-local/ticket.json -Raw | ConvertFrom-Json
python -m indian_trade approve .indian-local/ticket.json --approval-id $ticket.approval_id
python -m indian_trade monitor --every 10 --cycles 60
python -m indian_trade journal
```

Approval rechecks the exact ticket with fresh prices and current ledger limits and blocks duplicate fills or changed risk. The simulated entry is at the proposed limit (conservative when below the quote-adjusted cap). Monitor only acts when explicitly running and when a fresh price is available; it is **not an exchange stop order**. If the process or feed fails, positions may remain unresolved and later new entries are blocked. Backtests buy at the following bar's open, include user-assumed costs and slippage, and prioritize a stop when both stop/target appear inside one candle. They do not compound capital or simulate exchange order queues. The Monte Carlo model is retained from upstream and assumes ideal stop/target fills; use it as a scenario model, not as a calibrated forecast.

### Options

```powershell
python -m indian_trade chain NIFTY --spot 22000 --strikes 10
python -m indian_trade chain BANKNIFTY --spot 48000
```

The spot inputs are examples only; use an observed underlying value. Chain displays LTP, OI, volume, bid/ask depth and quote timestamps as available. Missing quotes remain missing, not zero. Expiry dates/lot sizes/tick sizes come from the master. For payoff, create a local JSON array with exact option symbols from the chain, for example each leg has `symbol`, `side` ("buy" or "sell"), `lots` (positive integer), and `premium` (positive INR per unit). Then:

```powershell
python -m indian_trade payoff .indian-local/legs.json --spots 21500 22000 22500
```

A same-expiry combination can represent long straddle, strangle, vertical spread, butterfly or iron condor. Payoff is at expiry only, excludes costs/margin/exercise and cannot handle calendar spreads. No historical option premium is invented. Expired options require an independently retained actual historical instrument and candle dataset; current Kite instrument snapshots do not substitute for these. Historical contract-token reuse is a reason to retain dated snapshots.

### News, company results, disclosures and streaming

```powershell
python -m indian_trade news NSE:INFY NSE:RELIANCE --hours 24
python -m indian_trade events .indian-local/announcements.csv --symbols NSE:INFY
python -m indian_trade earnings .indian-local/results.csv NSE:INFY
python -m pip install -r requirements-kite.txt
python -m indian_trade stream NSE:INFY NSE:RELIANCE
```

CSV events fields: `symbol,timestamp,category,title,source_url`.
CSV earnings fields: `symbol,period_end,revenue_inr,net_profit_inr,eps_inr,source_url`.
Normalize dates/amount units and export or enter official NSE/BSE filing, deal or results data. These commands do not scrape exchange-protected endpoints or claim live corporate feed integration. The Yahoo RSS feed is unofficial and may be unavailable or incomplete. WebSocket streaming uses the optional SDK and does not build trading candles or submit orders. Normal clock is IST 09:15–15:30. The included NSE capital-market calendar covers published 2026–27 closure dates, excluding special sessions, and can be supplemented through `extra_closed`. Verify BSE/F&O holidays and any revised/special days separately before using the workflows. Unknown calendar years fail closed.

## Offline testing

Pass `--fixture` before a command, optionally with `--as-of` using a timezone-aware ISO format. Fixture JSON has `instruments` (Kite master-style objects), `candles` (exchange-qualified symbol -> interval -> rows of [timestamp, O,H,L,C,volume, optional OI]), and `quotes` (symbol -> full quote objects with last_price and timestamp). Optional `scenario_id` identifies successive fixture snapshots. Offline news requires an RSS file. Fixture and Kite paper ledgers are isolated. Use a new explicitly named ledger for a different fixture/config.

```powershell
python -m unittest discover -s tests -v
```

The upstream suite remains US-fixture regression coverage. The Indian tests cover IST, holidays, candle completeness, simulation, historical replay, instrument metadata, payoff, risk, exact ticket approvals, duplicate blocking, fees and read-only API contracts. Live credentials/entitlements and actual exchange data must be tested locally by the user; this branch is not production-ready.

## References

- [Kite user authentication](https://kite.trade/docs/connect/v3/user/)
- [Historical candles](https://kite.trade/docs/connect/v3/historical/)
- [Instruments and market quotes](https://kite.trade/docs/connect/v3/market-quotes/)
- [Kite streaming](https://kite.trade/docs/connect/v3/websocket/)
- [NSE holidays](https://www.nseindia.in/resources/exchange-communication-holidays), [2026 circular](https://nsearchives.nseindia.in/content/circulars/CMTR71775.pdf), [2027 circular](https://nsearchives.nseindia.in/content/circulars/CMTR78111.pdf)
- [SEBI retail algorithmic trading framework](https://www.sebi.gov.in/legal/circulars/feb-2025/safer-participation-of-retail-investors-in-algorithmic-trading_91614.html)
- [Original README and attribution](README_UPSTREAM.md)

### Quick synthetic demonstration (no API key required)

```powershell
python -m indian_trade --fixture examples/demo_fixture.json --as-of "2026-12-24T09:36:00+05:30" entry NSE:DEMO
python -m indian_trade --fixture examples/demo_fixture.json --as-of "2026-12-24T09:36:00+05:30" plan NSE:DEMO --out .indian-local/demo-plan.json
python -m indian_trade --fixture examples/demo_fixture.json --as-of "2026-12-24T09:36:00+05:30" --config india.config.example.json ticket .indian-local/demo-plan.json --out .indian-local/demo-ticket.json
```

This synthetic fixture is intentionally fictional, not NSE market data.
