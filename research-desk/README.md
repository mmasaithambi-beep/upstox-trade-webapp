# NIFTY 50 options research desk

Research and paper trading only. It has no code path that can place an order or
read a funded account. It is separate from the trade-trigger web app in the
parent folder and shares nothing with it.

Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## Set up

```bash
cd research-desk
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Verify

```bash
.venv/bin/python -m pytest          # offline, no network
.venv/bin/python -m niftydesk doctor  # live: fetches real NSE and Upstox data
```

## Load and check market data

```bash
.venv/bin/python -m niftydesk ingest            # history since 2019; about 15 min, 1.8 GB
.venv/bin/python -m niftydesk audit             # gaps and disagreements in what is stored
.venv/bin/python -m niftydesk show 2020-03-23   # one day, with its source links
.venv/bin/python -m niftydesk live              # current NIFTY, VIX and option chain
.venv/bin/python -m niftydesk rebuild           # recreate tables from archived files
```

Run `ingest` daily after 21:00 IST for the option files; the index file for a day is
accepted from midnight. Re-running only fetches what is missing, plus the last 5 days
to catch corrections. `audit` exits with an error while known gaps remain.

## Anomalies

```bash
.venv/bin/python -m niftydesk anomalies                    # latest day
.venv/bin/python -m niftydesk anomalies --day 2020-03-12   # any past day
.venv/bin/python -m niftydesk study                        # do they predict anything?
```

## News

```bash
.venv/bin/python -m niftydesk news               # collect now, then show the last 24 hours
.venv/bin/python -m niftydesk news --no-update   # only show what is stored
```

## Strategies

```bash
.venv/bin/python -m niftydesk generate                 # propose and screen strategies
.venv/bin/python -m niftydesk ideas                    # what each would do next
.venv/bin/python -m niftydesk ideas --day 2024-06-03   # or on a past morning
```

Then replay the usable ones on data before 2025, with charges and slippage:

```bash
.venv/bin/python -m niftydesk backtest                 # results for every strategy
.venv/bin/python -m niftydesk trades 8081b2acb3        # each trade behind one result
```

Finally, ask the independent judge. It re-checks every trade and allows for how many
strategies were tried:

```bash
.venv/bin/python -m niftydesk validate
```

Do not trade on a strategy that has not passed. So far none has.

## Risk

```bash
.venv/bin/python -m niftydesk risk                     # limits, and whether trading is halted
.venv/bin/python -m niftydesk risk --drill             # test the limits on past trades
.venv/bin/python -m niftydesk risk --halt "on holiday" # stop all new paper trades
.venv/bin/python -m niftydesk risk --resume "back, checked open trades"
```

## Paper trading

Runs by itself inside `collect`, once `generate` has been run. To see what it did:

```bash
.venv/bin/python -m niftydesk paper
```

It uses pretend money and live quotes. No order is ever sent.

## Daily report

Written each morning before the open, into `data/reports/`. By hand:

```bash
.venv/bin/python -m niftydesk report --open              # newest complete session
.venv/bin/python -m niftydesk report --day 2026-12-22    # another session
```

## Telegram

Create a bot with @BotFather in Telegram, then on Windows run `windows\telegram.ps1`, or put the
key in `.env` and run:

```bash
.venv/bin/python -m niftydesk telegram --setup         # connect your chat
.venv/bin/python -m niftydesk telegram                 # send a test message
.venv/bin/python -m niftydesk fingerprint <text>       # check a daily fingerprint
```

## Collect live data on Windows

1. Install [Python](https://www.python.org/downloads/) 3.11 or newer.
2. Download this repository (Code > Download ZIP) and extract it, for example to
   `C:\niftydesk`.
3. Open PowerShell in the `research-desk` folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File windows\setup.ps1
```

It installs the desk, opens Notepad for your Upstox **Analytics Token**, and schedules
quote collection (weekdays 09:10), the daily download (21:15) and headlines (hourly).
They run without a window; logs are in `data\logs`. To get newer code later, run
`windows\update.ps1` the same way. It keeps your token and data. On Windows, use `.venv\Scripts\python` instead of `.venv/bin/python` in
the commands above. To stop, delete the "NiftyDesk" tasks in Task Scheduler.

`doctor` prints the exact URLs it used. Open them in a browser and compare the
NIFTY close yourself.

This repository is public. `data/` and `.env` are git-ignored; keep it that way.
