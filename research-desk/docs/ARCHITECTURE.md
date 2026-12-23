# Architecture

## Data flow

```
 NSE archive   Upstox (read-only)   Google News   CCXT (crypto context)
      └───────────────┴──────┬───────────┴──────────────┘
                 core/http: GET-only allowlist*
                             │
              raw files, kept byte-for-byte + sha256
                             │
              DuckDB: every row has available_at
                             │
                  AsOfView (point-in-time reads)
          ┌──────────────────┼───────────────────┐
       anomaly             news                  │
          └────────┬─────────┘                   │
               strategy ── proposals ──► risk (veto, sizing)
                                           │
                          backtest / paper trading ◄── costs
                                           │
                              experiment ledger + trade log
                                           │
                        validation (recomputes from trade log)
                                           │
                             daily report ──► Telegram
```

\* CCXT has its own network layer. It will be confined to one file, created
without API keys, and limited to public funding-rate calls.

## Components

| # | Component | Package | Status |
|---|---|---|---|
| 0 | Architecture, safety, storage, experiment ledger | `core` | **Built** |
| 1 | Historical and real-time data | `data` | **Built** |
| 2 | Funding and volume anomalies | `anomaly` | Next |
| 3 | News and sentiment | `news` | |
| 4 | Strategy generation | `strategy` | |
| 5 | Backtesting and transaction costs | `backtest`, `costs` | |
| 6 | Independent validation | `validation` | |
| 7 | Portfolio risk | `risk` | |
| 8 | Paper trading | `paper` | |
| 9 | Telegram | `notify` | |
| 10 | Daily report | `report` | |

## How each requirement is enforced

| Requirement | Mechanism | Checked by |
|---|---|---|
| Never place orders or touch funded accounts | Only GET, only listed market-data paths; order-method names are banned in source | `test_http`, `test_architecture` |
| Real, verifiable data | Raw bytes, URL, fetch time and sha256 are stored; experiments must cite them | `test_experiments`, `doctor` |
| No look-ahead | Strategies will receive only an `AsOfView`, which hides rows not yet published | `test_point_in_time` |
| Record every experiment | Written before it runs; failures and abandoned runs stay on record; hash-chained | `test_experiments` |
| Independent risk controls | `risk` and `validation` may not import strategy or backtest code | `test_architecture` |
| No invented results | Metrics need an evidence file whose hash is re-checked; NaN is refused | `test_experiments` |

These controls guard against mistakes, not against someone rewriting the code.
A read-only Upstox token gives a second, external barrier.

## Data sources (checked 23 Dec 2026)

| Data | Source | Findings |
|---|---|---|
| Daily option and futures prices, OI | NSE F&O bhavcopy | Loaded from 2019; sampled files exist from 2010. Old format ends 5 Jul 2024, new format starts Jan 2024 |
| Index close, P/E | NSE index file | Published about 23:20 IST |
| FII/DII positioning | NSE participant OI | Published about 19:05 IST |
| NIFTY and India VIX candles | Upstox public history | No token needed. 1-minute bars available |
| Live option chain | Upstox | Needs a read-only Analytics Token |
| News | Google News RSS | Recent items only |
| Yahoo Finance | Not used | Returned 429 |

## Traps found in the real data

1. **Untraded options still show a close.** On 22 Dec 2026, 583 of 1,910 NIFTY
   options had zero volume. A backtest must not fill at those prices.
2. **Mixed units.** In the new files volume is in contracts but open interest is
   in units (contracts x lot size).
3. **Old files have no lot size.** It is derived from turnover, contracts, strike and
   price range. Checked against 2,339 traded expiries whose lot NSE does state: none
   wrong. Lots since 2019 are 75, 50, 25, 75 and 65, and can differ by expiry.
4. **Re-stamped archives.** A Jan 2023 file carries a July 2025 Last-Modified
   date, so that header cannot be trusted alone for old files.
5. **Session hours changed.** Derivatives close at 15:40 from 3 Aug 2026. In the
   sampled session the index was frozen from 15:30 until its final auction print,
   so a naive "last bar" rule would read a stale spot price.
6. **Expiry days have changed** and move around holidays. Read them from the
   contracts; never calculate them from the weekday.

## Component 1: what is stored (loaded 23 Dec 2026)

5,932 of 5,934 daily files for 1,978 trading days from 1 Jan 2019 to 22 Dec 2026.

| Table | Contents |
|---|---|
| `fo_daily` | Every NIFTY future and option, 4.16 million rows |
| `index_daily` | NIFTY 50 and India VIX, with NIFTY P/E, P/B and dividend yield |
| `participant_oi` | Client, DII, FII and proprietary positions |
| `index_bars` | 1-minute NIFTY and VIX bars, collected by `live` from now on |
| `option_chain` | Live bid, ask, OI and Greeks, collected by `live` from now on |

Rules:

- A file that fails a check is rejected whole and listed by `audit`. Nothing is
  filled in or estimated, except the derived lot size, which is flagged.
- A correction is stored as a new version, usable only from when we saw it.
- Availability is the later of a fixed rule and NSE's own timestamp (up to a week).
  Some of those timestamps are re-uploads, so data may appear late, never early.
- An unfinished 1-minute bar is never stored. Closing-auction bars wait until 15:45.

Known gaps and limits:

- **30 Mar 2021 options**: the bhavcopy is gone from NSE's archive. A summary file
  exists but lacks settlement prices and OI changes, so it was not used.
- **8 Jun 2021 participant data**: the title omits the year, so it was rejected.
- NSE's open interest is occasionally restated by small amounts (always under 0.5% of
  the day's total here), for example when lot sizes change.
- The live option chain gives volume in units, unlike NSE's daily file. On 23 Dec 2026
  all 532 options matched NSE's file, and volume agreed exactly on all 451 that traded.
- Upstox still returns quotes after the close. Those snapshots have
  `market_open = false` and must never be used as fills.

## Design decisions

**"Funding" for NIFTY.** NIFTY futures expire, so they have no funding rate. The
equivalent is the annualised futures premium over spot, with roll and open-interest
changes. Component 2 will use that as the main signal.

**CCXT.** CCXT 4.5.98 supports crypto exchanges only, not NSE or Upstox. It will
supply crypto funding rates as an optional global risk-appetite input. It must show
value in validation before any strategy may depend on it.

**Daily data first.** Free historical data for expired options is end-of-day. The
backtester will decide after publication and fill no earlier than the next session.
Intraday option strategies will not be claimed as tested until we have collected or
bought intraday option data.

**News cannot be backtested yet.** RSS gives no reliable history, so sentiment is
collected from now on and evaluated only on data gathered live.

**Costs are dated.** Rates will be stored with effective dates, so a 2023 trade pays
2023 rates. For example, STT on option sales rose from 0.10% to 0.15% of premium on
1 Apr 2026. Brokerage, exchange fees, SEBI fee, stamp duty, GST, spread and slippage
will be included, each checked against its circular in component 5.

**AI proposes, rules decide.** Generated strategies are data in a restricted format,
never executable code. AI does not set risk limits, approve trades or report metrics.

**Defined risk only.** Strategies with unlimited loss, such as naked short options,
are out of scope unless you change this.
