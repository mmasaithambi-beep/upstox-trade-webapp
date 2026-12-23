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

\* CCXT builds its request, but its network call is replaced with ours, so it obeys the
same allowlist. It has no API key and can reach only Binance's public funding history.

## Components

| # | Component | Package | Status |
|---|---|---|---|
| 0 | Architecture, safety, storage, experiment ledger | `core` | **Built** |
| 1 | Historical and real-time data | `data` | **Built** |
| 2 | Funding and volume anomalies | `anomaly` | **Built** |
| 3 | News and sentiment | `news` | **Built** |
| 4 | Strategy generation | `strategy` | **Built** |
| 5 | Backtesting and transaction costs | `backtest`, `costs` | **Built** |
| 6 | Independent validation | `validation` | **Built** |
| 7 | Portfolio risk | `risk` | **Built** |
| 8 | Paper trading | `paper` | **Built** |
| 9 | Telegram | `notify` | **Built** |
| 10 | Daily report | `report` | **Built** |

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

## Component 2: anomalies

Nine daily measures (`anomaly/features.py`) cover the futures premium and roll, volume,
open interest, FII positioning, VIX and BTC funding. Each is scored against the median of
the previous 60 days; 3.5 or more robust deviations is flagged.

- A day is never part of the history that judges it.
- Volume on expiry days is compared only with other expiry days, because option volume
  is 2 to 6 times higher then.
- The premium uses the first future with at least 8 days left. Closer to expiry it ranges
  from -32% to +55% a year, which is mostly noise.
- Sessions of an hour or two (Diwali, disaster-recovery drills) are left out of volume.

**Holdout.** Outcomes from 1 Jan 2025 on are not studied until component 6. Using them
earlier would leave nothing unseen to test strategies on.

**First finding (2019 to 2024).** Of 16 tests, one passed after adjusting for multiple
tests: a low futures premium was followed by larger moves. 9 of its 21 events were in the
2020 crash and it is not significant without them, so no measure is treated as a
predictor. They describe conditions; they are not signals.

**BTC funding is not loaded yet.** Binance refuses requests from the cloud server's
location. The code is tested only against simulated replies. `ingest` tries it on each run
and continues without it.

## Component 3: news

Seven Google News searches run hourly. A headline counts from when we first saw it. The
feed's own date is stored but not trusted: on the first day a story from years ago
("Nifty trades above 15,700") was served as new.

Each headline is a **driver** (oil, RBI, Fed, FII flows, rupee...), a **recap** of what the
Indian market already did, or **other** (single stocks, gold, tips), which is ignored.
Only driver tone is meant as an input. Recap tone is price in another form.

Direction is read with its subject: crude falling is +1, the rupee falling is -1.

**Measured accuracy.** The rules were written from 110 headlines of 23 Dec 2026, frozen,
then checked on 125 unseen ones that had been labelled first.

| 66 relevant headlines | Correct | Opposite | Missed a tone |
|---|---|---|---|
| These rules (`words-1`) | 82% | 0 | 10 |
| Plain up/down word count | 62% | 6 | 17 |
| These rules, drivers only (26) | 77% | 0 | 6 |

Limits: all from one day, and labelled by the AI that wrote the rules, not by independent
people. `words-2` then fixed gaps seen in that test, so it has no unbiased figure yet.
Whether tone predicts NIFTY is unknown and cannot be tested until months are collected.

## Component 4: strategies

A strategy is a record of eight fields (`strategy/spec.py`): a template, days to expiry,
strike distance, width, target, stop, early exit and at most one market condition. Unknown
fields and out-of-range values are refused, so an AI may propose strategies as JSON later
without being able to run code.

- **Six templates, all with a capped loss**: put and call credit spreads, call and put debit
  spreads, iron condor and long strangle. `payoff.py` finds the worst case at expiry exactly,
  and an uncapped position raises an error.
- **Strikes** are set in expected moves (from India VIX and time left) around the
  futures-implied level. Every leg must have traded at least 100 contracts the day before.
- **Nine ideas, each with a written reason**, share 45 strategies evenly. The number is kept
  small because the best of many random tries always looks good.
- **Screening ignores profit.** It asks only whether at least 30 trades were possible before
  2025 and whether one lot fits the risk limit (2% of Rs 5,00,000). First run: 33 usable,
  12 set aside; all 45 are stored.
- "Funding stress" was suggested by component 2's one significant result, which did not hold
  without the 2020 crash. It uses the same data, so it needs the holdout to be believed.

The previous day's closing prices choose strikes and estimate risk. They are not fills.

## Component 5: backtesting

`backtest/engine.py` replays one strategy with one lot and one position at a time: decide in
the evening, enter at the next session's close, and exit at the close after the one where a
target or stop was seen. A leg must have traded at least 100 contracts on the day of any fill.

- **Why closing prices.** NSE's option close averages the last half hour. For one expiry,
  closes agree with each other within about 3 points; opening prices disagree by 15 to 20,
  more than most of these spreads earn.
- **Charges** (`costs/charges.py`) follow the date of each trade. STT and exchange rates come
  from NSE circulars named in the file. SEBI, stamp duty, GST and Upstox's Rs 20 per order
  do not come from primary documents.
- **Slippage is an assumption**: 1% of the price or half a point per leg, whichever is larger.
  Results at double that are shown too. Replace it once the collector has live quotes.
- **Late files.** A file stamped after the next open cannot be decided from, but its prices
  can fill, mark or close a trade, because they were on screen during the session.
- **Settlement** uses NSE's final settlement level, or the NIFTY close where NSE's column does
  not hold it (2019, 5 days in 2020).
- Data from 2025 on is never read. Every strategy is its own ledger entry.

Result: 9 of 33 made money after costs, the best with t = 0.61. With 33 attempts and no real
edge, the best t would typically be near 2, so **none shows evidence of an edge**. Over all
33, trades made Rs 1.70 lakh before costs and lost Rs 6.28 lakh after them.

The backtest was run three times on the same 33 strategies: the second run changed only how
`t` is measured, and the third added fills from late files. All 99 entries stay in the ledger;
component 6 should count distinct strategies.

Known limits: an early exit can cost more than the stated risk, because that is worked out at
expiry (89 trades did, 2 lost over Rs 10,000). Margin is not modelled.

## Component 6: independent validation

`validation` may not import strategy or backtest code (a test enforces it). It reads the
experiment record and the market data, and reaches its own verdict. Only `costs` is shared.

**Stage 1, data before 2025.** All must hold:

1. The trade log survives an audit: dates, lot size, prices, contracts traded, settlement,
   risk and net result are recomputed for every trade.
2. At least 30 trades.
3. Profitable after costs, also with double slippage.
4. Profitable without its best year.
5. At most a 5% chance that the best of all strategies ever tried looks this good by luck
   (`luck.py`, a bootstrap reality check on monthly results).

**Stage 2, data from 2025.** Only after a stage 1 pass, and once per strategy ever. The attempt
is recorded before the data is read. Later attempts face a stricter limit.

First verdict: 3,155 trades audited with 0 problems, 0 of 33 strategies passed, and the
holdout has not been opened.

How good is the judge? Measured on this desk's own monthly results:

- Worthless sets of 33 had a false pass in 3% and 6% of trials (two runs of 300 and 250).
- With 33 strategies, a real edge of 10 points a trade is accepted about 9 times in 10 when
  there are 200 to 300 trades, but one of 20 points only about 1 time in 7 with 51 trades.
  **Few ideas that trade often can be judged; many that trade rarely cannot.**
- Stage 2 alone is not strict: two years passes about 12% of worthless strategies (up to 32%
  for the most lopsided). Together with stage 1 the rate is around 1% or less.

It does not re-check that a strategy's own entry condition, target or stop was followed. It
cannot foresee a kind of loss that never happened in the data. The ledger can only count
attempts made on the same computer.

## Component 7: risk management

`risk/desk.py` must allow every new paper position. It imports only `core`, works out risk and
equity itself, and refuses whenever something is unknown. Closing a position never needs
permission.

| Limit | Rupees | Effect |
|---|---|---|
| Risk per trade | 10,000 | refuse the trade |
| Total open risk | 30,000 | refuse the trade |
| Loss in a day, open positions included | 10,000 | no new trades that day |
| Fall from the peak | 50,000 | halt until a person writes what they reviewed |

They are shares of capital in `core/config.py`. After a review the peak restarts from the
current equity.

- **Safety margin.** Risk is the worst case at expiry x 1.15 + Rs 200, because early exits and
  charges can cost more. Of 3,155 backtested trades, 12 lost more than that. Among trades
  within the per-trade limit the largest loss was Rs 8,793, against Rs 11,192 without it.
- **Fresh prices only.** No new trade if an open position lacks a price, or if the account was
  last valued more than 15 minutes ago.
- **Everything is recorded** in `risk_events`; halts survive a restart.

- **Similar bets.** At most two open positions may need the same thing from NIFTY: up, down,
  calm, or a big move. This was added with component 8.

`risk --drill` sends every trade of all 33 strategies through the desk at once. The limits
held: open risk stayed below Rs 30,000 and the first halt came on 3 August 2020. With that halt
left in force the lowest equity was Rs 4.52 lakh; with every halt lifted the next morning it
fell to Rs 1.09 lakh. The similar-bets limit cut the worst day from Rs 29,588 to Rs 15,865.

What the limits cannot do:

- **A daily limit stops new trades, not losses on open ones.** That is why the worst day in the
  drill exceeds Rs 10,000.
- Broker margin is not modelled.
- The backtest applies Rs 10,000 without the safety margin, so the desk refuses 362 of its
  3,155 trades. The next set of strategies should be backtested with the desk's rule.

## Component 8: paper trading

`paper/desk.py` runs inside the live collector, after each saved set of quotes. It follows
the backtest's timeline: decide from the previous session's files, trade in the last half
hour, judge target and stop once a day, act on them the next session, settle at expiry.

- **Real quotes.** It buys at the ask and sells at the bid. Quotes must be under 4 minutes old,
  come from an open market and offer enough quantity; otherwise it waits, then skips the day.
- **What it follows.** Validated strategies, of which there are none, and two practice ones
  agreed with the owner: `8081b2acb3` and `24af657e96`. Both failed validation and are
  labelled UNPROVEN. Practice does not open the 2025-26 holdout and approves nothing.
- **Permission.** Every new position needs the risk desk's yes.
- **Record.** Events go into the hash-chained experiment record, and the state is rebuilt from
  it at every start. A step is saved whole or not at all.
- **Calendar.** Session hours and holidays come from Upstox's public calendar.

Checked by replaying 2019 to 2024 through the paper trader with quotes made from past closes
plus the assumed slippage. For `24af657e96` all 66 closed trades matched the backtest exactly.
For `8081b2acb3`, 44 matched; the other differences come from the risk desk's safety margin,
which refuses 7 of the 51. **Under those rules it made Rs 8,126, not Rs 21,195.**

Known limits: it has not yet run in a live session. It assumes one lot does not move the
price and that all legs fill at once. If the computer is off in the closing half hour, that
day's entry or exit is missed.

## Component 9: Telegram notifications

`notify` turns the record into short messages: a paper trade opened or closed, a risk halt, and
one check every evening after the 21:15 download. It imports only `core`.

- **Send only.** `TelegramSender` in `core/http.py` is the one place that may post anything, to
  one fixed host. A test bans sending anywhere else. Incoming messages are read only during
  setup, to find the chat in which the owner typed a one-time code.
- **The bot key** lives in `.env`. Telegram puts it in every address, so errors from the network
  library are replaced by plain ones that cannot contain it.
- **Outbox.** Messages are queued in the database and marked sent only after Telegram accepts
  them. Failures are retried by the next collect, ingest or hourly news run.
- **Silence is a signal.** No evening check by 21:45 means the computer was off or the desk has
  a problem. The check also lists missing quotes, missing NSE files and record damage.
- **Fingerprint.** The evening check carries the start of the newest record hash. The database's
  owner could rebuild the whole record or cut off its end unnoticed; a copy on the phone shows
  it. Check one with `fingerprint <text>`.

Known limits: not yet tested against Telegram itself, only a stand-in, because the build machine
cannot reach it. A crash between sending and saving can repeat a message. Bot chats are not
end-to-end encrypted.

## Component 10: daily report

`report` reads what the other components stored and writes one web page per session to
`data/reports/`. It imports only `core`, decides nothing and computes no trading result.

- **When.** The scheduled collector first downloads recent NSE files, then writes the report
  on the last session, sends its three-line version to Telegram, and starts collecting.
- **Why the morning.** NSE's index file appears at about 23:20, after the evening download, and
  paper trading needs the previous session's. Upstox's daily candle can also be missing until
  after midnight, so the days to download now come from the exchange calendar too. Before both
  fixes paper trading would have skipped every day for missing files.
- **Order.** Problems come first: missing files or quotes, no paper decision, stopped trading,
  a damaged record.
- **Bid-ask gaps.** The page sets the real half gap beside what the backtest assumes.
- **Safe to open.** One file that loads nothing from the internet; headlines are escaped.

Known limits: Friday's report comes on Monday. If the computer is off in the morning, there is
no report until the collector or `report` runs. A report written later for an old day uses
today's paper account, limits and verdicts, and corrected NSE figures. Headlines cover the 24
hours before the report, and only hours when the computer was on.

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
