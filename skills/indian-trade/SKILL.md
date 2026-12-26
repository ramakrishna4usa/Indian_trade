---
name: indian-trade
description: Research Indian NSE/BSE equities and derivative contracts with Zerodha Kite Connect; scan daily setups and opening ranges, analyze options payoff, replay historical sessions, size risk-controlled local paper tickets, monitor paper trades, and summarize user-provided filings. Never send real orders.
---

# Indian Trade

Use the repository's root directory and `python -m indian_trade --help`. Follow the Indian README, not the legacy US skills in the root. Ask users to authenticate locally through the official manual Kite login procedure; never solicit or print secrets or session tokens in chat.

## Research workflow

1. Use `clock` to check IST and the normal trading session. Confirm unusual exchange closure dates.
2. Use `universe` or an up-to-date user watchlist; scan via `scan`, then `entry` and `plan` for a specific setup.
3. Use `simulate` and `backtest` on actual underlying/contract candles. Explain model limits and user-input transaction cost assumptions. No guarantee of returns.
4. For derivatives use `chain` and `payoff` with exact master-listed contracts. Never invent prices, strikes, tokens or lot sizes.
5. Read relevant headlines using `news`; import exchange disclosures via `events` and normalized financial results via `earnings`.
6. Use `ticket` to size and validate a hypothetical paper-only entry. Clearly show quantity, entry, stop, target, estimated fees, risk and approval ID. If an exact ticket is explicitly approved for local simulation, run `approve` with its ID. Never interpret general approval as individual trade approval.
7. Use `monitor` and `journal` to evaluate and report local simulated positions. A quote monitor is not an exchange stop and may fail. Remind users to inspect unresolved positions.
8. For offline operation use fixture data and label outputs accordingly.

## Boundaries

Not financial advice. This tool does not place, modify or cancel live orders. Do not invoke the legacy Alpaca adapter or any brokerage mutation connector. Do not use any live account data in public outputs. If a requested capability is absent, say so rather than silently switching to US scripts or fabricating data.
