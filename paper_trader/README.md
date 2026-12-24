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
| Indices cannot be bought in the spot market | At the owner's request, trades are simulated directly at index prices in fractional units. Results are theoretical: real trading would need a product that tracks the index |
| LINK in an Indian-market brief | Taken as Chainlink, priced in INR, open 24/7 |
| "All 8 assets", four named | Only the four named are monitored |
| 5% maximum stop vs price gaps | The stop order is never wider than 5%, but a gap can fill below it, so a loss can exceed it. Position size limits the damage |

## Rules (`config.py`)

- **Score (0-100):** trend 25, momentum 20, volume 15, structure 20, options 15, order book 5. Must be above 70, with at
  least 3 categories at 60% or more. Missing data scores 0, so the most possible today is 95 for indices and 80 for LINK.
- **Vetoes:** market closed or closing within 45 min, price older than 5 min, daily downtrend, ADX under 18,
  India VIX over 25, median turnover under INR 1 crore/day (LINK only), a stop wider than 5%, reward:risk under 1.5 after costs.
- **Risk:** 1% of equity per trade, at most 50% of equity in the position, one position. After a loss, the next position
  can't be larger than the last. New entries stop for the day at -2% or 3 straight losses, and stop entirely at a 10% drawdown.
- **Exits:** stop at 2x hourly ATR (minimum 1%), target at 2.5x the risk, stop to breakeven after 1x, 5-day limit.
  If one bar touches both stop and target, the stop is assumed.

## Data and limits

- Upstox public candles (index, futures, option prices and open interest), Upstox holiday/timing calendar, Yahoo for LINK.
- No order book: Upstox needs an access token for it. LINK's source has patchy intraday volume, so its daily volume is used.
- Starting capital (INR 1,00,000), fees and slippage are assumptions. Tax, including crypto TDS, is not modelled.

## Backtest: no demonstrated edge

At index prices, 11 Feb 2022 to 22 Dec 2026, live rules, untuned. Each index has its own INR 1,00,000 account;
"combined" is one account holding one position at a time.

| | Trades | Win rate | Return after costs | Return before costs | Buy and hold |
|---|---|---|---|---|---|
| **Score > 70 (live rule)** | | | | | |
| NIFTY 50 | 26 | 46% | -0.01% | +2.78% | +46.32% |
| SENSEX | 22 | 45% | -1.51% | +0.72% | +42.24% |
| BANK NIFTY | 34 | 41% | +0.77% | +4.66% | +62.16% |
| Combined | 52 | 42% | +1.46% | +7.13% | |
| **Score > 59 (scaled for missing data)** | | | | | |
| NIFTY 50 | 104 | 38% | -1.69% | +12.14% | +46.32% |
| SENSEX | 94 | 43% | -2.02% | +8.30% | +42.24% |
| BANK NIFTY | 115 | 34% | -1.82% | +12.65% | +62.16% |
| Combined | 151 | 38% | -1.13% | +16.95% | |

Trades and win rate are after costs. After costs, every 95% interval for the average trade includes zero. Option chains
and order books have no history and scored 0, so the live score is untested. ETF volume was used only for the volume
score, because indices have no volume. LINK had under two months of data and produced no trades.

## Search for a better strategy (not adopted)

`tools/research.py` compared 45 configurations of four daily strategies on 2006-2024, then tested one choice once on
2025-2026. Choice: hold an index while it is over 1% above its 200-day average, sell at 1% below, one position, 4.5% stop.

| All three indices, after costs | 2006-2024 (used to choose) | 2025 to 22 Dec 2026 (unseen) |
|---|---|---|
| Return per year, 100% of account per trade | +11.1% | -1.5% |
| Max drawdown, 100% | 35.9% | 13.2% |
| Return per year, 50% | +6.2% | -0.7% |
| Max drawdown, 50% | 23.1% | 7.1% |
| Trades | 38 | 6 |
| NIFTY 50 buy and hold, per year / drawdown | +12.0% / 59.9% | +3.9% / 15.6% |

It failed the unseen test, though six trades are too few to be conclusive. The 10% drawdown halt is not simulated here;
it would have triggered in 2006-2024 even at 21% per trade. 2025-2026 is now used up: judging further variants on it
would be fitting to it, so new ideas need forward paper trading.

## Model using option OI, Greeks, futures OI and FII positioning (candidate, not adopted)

`tools/fetch_fo.py` downloads NSE end-of-day F&O data; `tools/model.py` compares 36 models on NIFTY and BANK NIFTY (no
SENSEX option history). Each year 2016-2024 was predicted from earlier years only. The best model using option data
(gradient boosting on option OI, Greeks and participant OI, 10-day hold) was then tested once on 2025-2026.
After costs, 100% of the account per trade:

| | 2016-2024 (used to choose) | 2025 to 22 Dec 2026 (unseen) |
|---|---|---|
| Chosen model: per year / max drawdown | +16.6% / 36.4% | +8.0% / 11.6% (total +16.3%, 29 trades) |
| Same model, price data only | +3.9% / 27.2% | +1.9% / 20.2% |
| NIFTY 50 buy and hold | +13.0% / 38.4% | +3.9% / 15.6% |
| BANK NIFTY buy and hold | +13.1% / 47.9% | +11.3% / 18.3% |

Reasons for caution: on 16 placebo datasets (features moved to unrelated dates) the best of 18 models matched or beat
the winner's Sharpe of 0.92 three times; in 2016-2024 the average 10-day return after a buy signal (0.51%) was lower than
on other days (0.68%); 29 unseen trades are too few to rule out luck. Needs forward paper trading.

## Rotation and option selling (`tools/opportunities.py`)

Hurdle: an 8% fixed deposit. Idle money earns 6%. Chosen on data to 2024, tested once on 2025 to 22 Dec 2026.

| | Design period, per year / drawdown | Unseen: total / per year / drawdown |
|---|---|---|
| Rotation: each month hold the strongest 2 of NIFTY 50, Next 50, Midcap 100, Bank, gold | 15.6% / 30% (2008-2024) | +34.8% / 16.4% / 20% |
| Rotation, strongest 1 only | 16.3% / 31% | +59.2% / 26.5% / 29% (it simply held gold) |
| Rotation without gold | 13.0% / 55% | +12.0% / 5.9% / 16% |
| Selling NIFTY monthly put spreads, 5% at risk | 7.1% / 11% (2012-2024) | +7.0% / 3.5% / 5% |
| NIFTY 50 buy and hold | 10.1% / 52% | +7.3% / 3.6% / 16% |
| 8% fixed deposit | 8.0% / 0% | +16.4% / 8.0% / 0% |

Rotation beat the deposit, but the unseen gain depended on gold: +37.7% in 2025, then -6.3% in 2026. Over rolling two-year
windows in 2008-2024 it beat 8% about 75% of the time; the worst window returned 1.1%. Strength is the average 3, 6 and
12-month return. Index returns exclude dividends; income tax and the INR 20 order fee are not modelled.

### When gold and shares fall together (`tools/defence.py`)

NIFTY and gold both fell in 35 of 236 months (15%); both fell over 3% in six: Oct 2008, Dec 2011, Feb 2013, Nov 2016, Mar 2026, Sep 2026.

| Rotation variant | 2008-2024 per year / drawdown | 2025-2026 per year / drawdown (already seen) | 2026 only |
|---|---|---|---|
| Always invested | 15.6% / 30% | 16.3% / 20% | -6.3% |
| Move to cash under the 200-day average, checked weekly | 13.4% / 24% | 14.3% / 18% | -7.4% |
| Smaller positions when volatile (10% target) | 11.3% / 23% | 18.6% / 12% | -0.8% |
| Start with 50% rotation, 50% in an 8% deposit | 12.8% / 15% | 12.2% / 11% | +0.8% |
| Start with 33% rotation, 67% in an 8% deposit | 11.5% / 11% | 10.8% / 8% | +3.1% |

Correction: the first version of the two tables above missed gold prices for 2011-2014; they are now filled from Yahoo.

## Futures and bought options (`tools/instruments.py`)

Unleveraged futures give the same return as the index view behind them. All settings shown in the script; none selected.

| | 2012-2024 per year / drawdown | 2025-2026 per year / drawdown |
|---|---|---|
| NIFTY futures, long above 20/50/100/200-day average | 6.6% to 11.0% / 14-24% | -0.2% to 5.6% / 8-11% |
| BANK NIFTY futures, same | 10.6% to 14.7% / 18-22% | 2.3% to 14.1% / 5-12% |
| NIFTY futures, long and short | -0.4% to 7.1% / 28-40% | -4.4% to 7.5% / 14-23% |
| Buy monthly at-the-money option by trend, 5% premium | 2.2% to 7.2% / 38-54% | -15.5% to 27.9% / 24-46% |

## Individual shares (`tools/fetch_cash.py`, `tools/stocks.py`)

Each month, from the 200 most-traded NSE shares at that time (delisted companies included), hold the 10 with the best
6 + 12-month return divided by volatility. Next-day close, 0.25% cost per side, chosen on data to 2024 from 16 settings.

| | Apr 2011-2024 | Unseen 2025 to 22 Dec 2026 | 2025 only | 2026 only |
|---|---|---|---|---|
| 10 shares | 28.2% a year, drawdown 41% | +20.0% (9.6% a year), drawdown 25% | -4.6% | +40.4% |
| Same, double costs | 26.4% a year | +16.1% (7.7% a year) | | |
| 20 shares | 23.8% a year, drawdown 40% | +20.9% (10.1% a year), drawdown 20% | -0.7% | +25.6% |
| NIFTY 50 | 10.7% a year, drawdown 38% | +7.3% (3.6% a year), drawdown 16% | | |

The unseen result depends on the rebalance day: 3.5% to 16.5% a year for 10 shares. After the first unseen run an audit found
ordinary 20% crashes treated as 4:5 bonuses; fixing it moved the unseen total from 20.2% to 20.0% and did not change the
chosen rule. Dividends, demerger value, income tax and lower-circuit lockups are not modelled.

## Small losses, large wins (`tools/swing.py`)

Goal tested: about half the trades win, wins at least 1.5 times losses, 30-50% a year. Individual shares, buy at the next
open, stop-loss, 1% of the account at risk per trade, no borrowing. 16 combinations of signal and exit, chosen on data to 2024:
the 20 strongest shares (as above) over their 200-day average, stop trailing 5 average daily ranges below the highest close.

| | 2011-2024 | 2025 to 22 Dec 2026 |
|---|---|---|
| Winning trades | 44% | 32% |
| Average win / average loss | 2.5 | 1.6 |
| Per year after costs, 1% risk | 14.1%, drawdown 27% | 6.9%, drawdown 17% |
| Per year after costs, 2% risk | 17.5%, drawdown 50% | 8.6%, drawdown 30% |
| Same exit, shares picked at random | 7.9% | |

It made 30% or more in 4 of 14 years and lost money in 4. A fixed 1.5R target won 44-45% of trades but earned -3.6% to 3.1% a
year. These shares' 2025-26 returns had already been seen in the monthly test above, so that period is not fully unseen. The
2025-26 trade statistics count closed trades only; the yearly return includes positions still open.

## Paper trading the monthly 10-share method (`shares.py`), started 23 Dec 2026

```
python3 -m paper_trader.shares    # processes every trading day since the last run; writes paper_data/shares/
```

Separate INR 1,00,000 simulated account, chosen by the owner over the stop-loss method. It replaces the one-position rule for
this account only. Stop-loss (owner's choice): a close 20% below the buying price is sold at the next close. Whole shares only, so a share costing over a tenth of the account is skipped. Orders
decided at one close fill at the next trading day's official NSE close, 0.1% worse, with Upstox delivery brokerage, taxes and
depository fees. Idle cash earns nothing. A late run gives the same result as daily runs. No code here can place an order.

Data: prices for the whole market come from NSE's daily end-of-day files, which hold every share in one download. NSE's official
MCP service (`nse_mcp.py`, https://www.nseindia.in/nse-mcp, host `mcp.nseindia.in`, no key) supplies its list of bonuses and
splits and a second check on the closes used. A one-day 20% crash looks like a 1:4 bonus in the price files, which would hide it
from the ranking and the stop, so such days are checked against that list. If the service cannot be reached the run stops and
changes nothing. Only shares held or with over INR 20 crore of turnover that day are checked.

Winners are not trimmed, so one share can grow well past a tenth of the account (up to 32% in the replays). Orders under a
quarter of a normal position are skipped because fixed charges would consume them.

Replay of this engine from INR 1,00,000, average of 7 start days, with and without a stop (`tools/share_stops.py`). A stop is
checked at the close and sold at the next close.

| Stop | 2011-2024 per year / drawdown | 2025 to 22 Dec 2026 per year / drawdown |
|---|---|---|
| None | 26.8% / 45% | 21.9% / 22% (range 12.9% to 36.1%) |
| 10% below buying price | 21.2% / 41% | 20.7% / 22% |
| 20% below buying price (in use) | 24.7% / 41% | 20.5% / 22% (range 12.0% to 32.8%) |
| 15% below highest close | 18.1% / 38% | 18.5% / 19% |
| 20% below highest close | 21.9% / 38% | 19.3% / 22% |

No stop tested raised the 2011-2024 return. The worst trade in every 2011-2024 variant was -94%: selling was impossible while the share fell.

`paper_data/` holds `account.json` (balance and trades), `journal.jsonl` (every entry, exit and filtered signal),
`state.json` (dashboard) and `reports/`. Delete the folder to reset the account.
