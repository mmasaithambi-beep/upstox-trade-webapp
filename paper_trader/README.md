# Paper trader

Simulated, long-only spot trading for NIFTY 50, SENSEX, BANK NIFTY and LINK, using real market prices.
Python 3 standard library only. It contains no code that can place a real order.

```
python3 -m paper_trader once              # one check
python3 -m paper_trader run --minutes 60  # check every 5 min, then write a session report
python3 -m paper_trader serve             # dashboard at http://localhost:8000/dashboard.html
python3 -m unittest discover tests
python3 tools/backtest.py                 # multi-year backtest (downloads history first)
```

## How conflicts in the brief were resolved

| Brief | Resolution |
|---|---|
| Options analysis, but spot only | Option chains feed the score; options are never traded |
| Indices cannot be bought in the spot market | Signals come from the index; simulated trades use NIFTYBEES, SENSEXIETF, BANKBEES |
| LINK in an Indian-market brief | Taken as Chainlink, priced in INR, open 24/7 |
| "All 8 assets", four named | Only the four named are monitored |
| 5% maximum stop vs price gaps | The stop order is never wider than 5%, but a gap can fill below it, so a loss can exceed it. Position size limits the damage |

## Rules (`config.py`)

- **Score (0-100):** trend 25, momentum 20, volume 15, structure 20, options 15, order book 5. Must be above 70, with at
  least 3 categories at 60% or more. Missing data scores 0, so the most possible today is 95 for indices and 80 for LINK.
- **Vetoes:** market closed or closing within 45 min, price older than 5 min, daily downtrend, ADX under 18,
  India VIX over 25, median turnover under INR 1 crore/day (today this blocks
  SENSEXIETF, so SENSEX is watched but not traded), a stop wider than 5%, reward:risk under 1.5 after costs.
- **Risk:** 1% of equity per trade, at most 50% of equity in the position, one position. After a loss, the next position
  can't be larger than the last. New entries stop for the day at -2% or 3 straight losses, and stop entirely at a 10% drawdown.
- **Exits:** stop at 2x hourly ATR (minimum 1%), target at 2.5x the risk, stop to breakeven after 1x, 5-day limit.
  If one bar touches both stop and target, the stop is assumed.

## Data and limits

- Upstox public candles (index, ETF, futures, option prices and open interest), Upstox holiday/timing calendar, Yahoo for LINK.
- No order book: Upstox needs an access token for it. LINK's source has patchy intraday volume, so its daily volume is used.
- Starting capital (INR 1,00,000), fees and slippage are assumptions. Tax, including crypto TDS, is not modelled.

## Backtest: no demonstrated edge

Indices, 11 Feb 2022 to 22 Dec 2026, live rules, untuned, after assumed costs:

| | Score > 70 (live rule) | Score > 59 (scaled for missing data) |
|---|---|---|
| Trades | 50 | 157 |
| Win rate | 42% | 37% |
| Total return | +0.83% | +6.75% |
| Max drawdown | 7.16% | 6.55% |
| Profit factor | 1.06 | 1.16 |
| Average trade (95% interval) | +0.04% (-0.33% to +0.42%) | +0.09% (-0.13% to +0.31%) |

Buying and holding NIFTYBEES returned +54.46% before costs. Both intervals include zero. Option chains and order books
have no history, so they scored 0; the live score, which includes options, is therefore untested. LINK had under
two months of data and produced no trades.

`paper_data/` holds `account.json` (balance and trades), `journal.jsonl` (every entry, exit and filtered signal),
`state.json` (dashboard) and `reports/`. Delete the folder to reset the account.
