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

`doctor` prints the exact URLs it used. Open them in a browser and compare the
NIFTY close yourself.

This repository is public. `data/` and `.env` are git-ignored; keep it that way.
